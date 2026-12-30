import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .categories import CategoryMatcher
from .comments import fetch_comment_tree, html_to_plain_text
from .config import load_collector_config, load_data_policy
from .data_repo import DataRepoStore
from .http_client import HttpClient
from .metrics import compute_story_metrics
from .policy import TrackingPool, compute_cohort_percentiles, select_comment_targets
from .storage import Store, atomic_write_json, read_json, utc_date_str

logger = logging.getLogger(__name__)

FEEDS = ("topstories", "beststories", "newstories", "askstories", "showstories")


class CollectionFatalError(Exception):
    pass


def normalize_story_item(raw: dict) -> dict:
    sid = int(raw["id"])
    kids = [int(k) for k in (raw.get("kids") or []) if isinstance(k, int)]
    created = int(raw["time"]) if isinstance(raw.get("time"), (int, float)) else None
    text_plain, text_trunc = html_to_plain_text(raw.get("text"), max_len=2000)
    return {
        "id": sid,
        "title": raw.get("title") or "",
        "url": raw.get("url") or f"https://news.ycombinator.com/item?id={sid}",
        "by": raw.get("by") or "",
        "time": created,
        "story_created_at": created,
        "type": raw.get("type") or "story",
        "deleted": bool(raw.get("deleted", False)),
        "dead": bool(raw.get("dead", False)),
        "text_excerpt": text_plain,
        "text_excerpt_truncated": bool(text_trunc),
        "kids_count": len(kids),
        "kids": kids,
        "score": int(raw.get("score") or 0),
        "descendants": int(raw.get("descendants") or 0),
    }


def append_main_recent_snapshots(main_data_dir: Path, t_now: int, values: dict[str, tuple[int, int, int]], min_interval_sec: int) -> dict:
    """Mirror recent snapshot values into main repo data/recent/snapshots/YYYY-MM-DD.json (7-day temporary scope)."""
    date_str = utc_date_str(t_now)
    rel_dir = Path(main_data_dir) / "recent" / "snapshots"
    p = rel_dir / f"{date_str}.json"
    from datetime import datetime, timedelta, timezone
    prev_d = (datetime.fromtimestamp(t_now, tz=timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    y_p = rel_dir / f"{prev_d}.json"
    doc = read_json(p, None) or {"schema_version": 1, "date": date_str, "series": {}}
    y_series = (read_json(y_p, {}) or {}).get("series", {}) if y_p.exists() else {}
    added = skipped = updated = 0
    for sid_s, (score, desc, kc) in values.items():
        prev = list(y_series.get(sid_s, [])) + list(doc["series"].get(sid_s, []))
        prev.sort(key=lambda x: int(x[0]))
        last_t = int(prev[-1][0]) if prev else None
        pt = [int(t_now), int(score), int(desc), int(kc)]
        cur = doc["series"].get(sid_s, [])
        if last_t == int(t_now):
            doc["series"][sid_s] = sorted([x for x in cur if int(x[0]) != int(t_now)] + [pt], key=lambda x: int(x[0]))
            updated += 1
        elif last_t is not None and int(t_now) - last_t < min_interval_sec:
            skipped += 1
        else:
            doc["series"][sid_s] = sorted(cur + [pt], key=lambda x: int(x[0]))
            added += 1
    atomic_write_json(p, doc)
    return {"added": added, "skipped_interval": skipped, "updated_same_ts": updated}


def collect_stories(
    mode: str = "hourly",
    store: Store | None = None,
    data_store: DataRepoStore | None = None,
    client: HttpClient | None = None,
    matcher: CategoryMatcher | None = None,
    policy: dict | None = None,
    min_snapshot_interval_sec: int | None = None,
    t_now: int | None = None,
    enable_comments: bool = True,
) -> dict:
    policy = policy or load_data_policy()
    cfg = load_collector_config()
    store = store or Store()
    data_store = data_store or DataRepoStore(Path(store.data_dir) / "_local_data_repo", policy)
    client = client or HttpClient(
        user_agent=cfg["user_agent"],
        timeout_sec=cfg["request_timeout_sec"],
        max_retries=cfg["max_retries"],
        retry_backoff_sec=cfg["retry_backoff_sec"],
    )
    matcher = matcher or CategoryMatcher()

    t_start = t_now if t_now is not None else int(time.time())
    min_interval = min_snapshot_interval_sec if min_snapshot_interval_sec is not None else policy["snapshots"]["min_interval_sec"]
    api_base = cfg["api_base"].rstrip("/")

    prev_state = store.load_state()
    try:
        return _run_collection(mode, store, data_store, client, matcher, cfg, policy, t_start, min_interval, api_base, prev_state, enable_comments)
    except Exception as e:
        logger.error("collection failed: %s", e)
        fail_state = dict(prev_state)
        fail_state.update({
            "schema_version": 1,
            "last_run_status": "failed",
            "last_failed_at": int(time.time()),
            "last_error": str(e)[:500],
            "consecutive_failures": int(prev_state.get("consecutive_failures", 0)) + 1,
        })
        store.save_state(fail_state)
        raise


def _run_collection(mode, store, data_store, client, matcher, cfg, policy, t_start, min_interval, api_base, prev_state, enable_comments) -> dict:
    t0 = time.monotonic()
    limits = cfg["daily_limits"] if mode == "daily" else cfg["hourly_limits"]

    feed_ids: dict[str, list[int]] = {}
    feeds_failed: list[str] = []
    for feed in FEEDS:
        try:
            ids = client.get_json(f"{api_base}/{feed}.json")
            if not isinstance(ids, list):
                raise ValueError(f"{feed} response is not a list")
            feed_ids[feed] = [int(x) for x in ids if isinstance(x, int)]
        except Exception as e:
            logger.error("feed %s failed: %s", feed, e)
            feed_ids[feed] = []
            feeds_failed.append(feed)

    if "topstories" in feeds_failed or sum(1 for f in FEEDS if feed_ids[f]) < 2:
        raise CollectionFatalError(f"critical feed lists unavailable: failed={feeds_failed}")

    pool_path = store.meta_dir / "tracking-pool.json"
    pool = TrackingPool(policy, pool_path)
    prev_pool_ids = pool.ids()

    existing_articles = data_store.load_all_articles()
    # Fetch union of current feed limits and current pool members; deleted/dead already known are NOT fetched again
    ordered_candidates: list[int] = []
    seen = set()
    for feed in FEEDS:
        for sid in feed_ids[feed][: limits.get(feed, 0)]:
            if sid not in seen:
                seen.add(sid)
                ordered_candidates.append(sid)
    for pid_s in prev_pool_ids:
        sid = int(pid_s)
        if sid not in seen:
            seen.add(sid)
            ordered_candidates.append(sid)

    skipped_known_dead_ids = set()
    filtered_candidates = []
    for sid in ordered_candidates:
        prev_art = existing_articles.get(str(sid), {})
        if prev_art.get("deleted") or prev_art.get("dead"):
            skipped_known_dead_ids.add(sid)
            continue
        filtered_candidates.append(sid)

    max_fetch_bound = policy["tracking_pool"]["max_size"] + max(limits.values())
    candidate_ids = filtered_candidates[:max_fetch_bound]

    fetched_items: dict[int, dict] = {}
    story_failures = 0
    error_samples: list[str] = []

    def _fetch_story(sid: int):
        try:
            return sid, client.get_json(f"{api_base}/item/{sid}.json"), None
        except Exception as e:
            return sid, None, str(e)

    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool_exec:
        for idx, (sid, raw, err) in enumerate(pool_exec.map(_fetch_story, candidate_ids)):
            if err is not None or raw is None or not isinstance(raw, dict) or not isinstance(raw.get("id"), int):
                story_failures += 1
                if err and len(error_samples) < 5:
                    error_samples.append(f"{sid}: {str(err)[:120]}")
                continue
            fetched_items[int(raw["id"])] = normalize_story_item(raw)
            if (idx + 1) % 150 == 0:
                logger.info("fetched %d/%d story items", idx + 1, len(candidate_ids))

    success_ratio = len(fetched_items) / max(len(candidate_ids), 1)
    if len(fetched_items) < 10 or success_ratio < 0.3:
        raise CollectionFatalError(f"too few story items fetched successfully ({len(fetched_items)}/{len(candidate_ids)})")

    # Pre-snapshot metrics for pool prioritization
    lookback_h = policy["snapshots"]["window_lookback_hours"]
    prior_series_map = data_store.load_snapshots_for_range(t_start - lookback_h * 3600, t_start + 3600)
    pre_metrics_by_id: dict[str, dict] = {}
    pre_list = []
    for sid, st in fetched_items.items():
        series = list(prior_series_map.get(str(sid), [])) + [[t_start, st["score"], st["descendants"], st["kids_count"]]]
        m = compute_story_metrics(st, series, cfg)
        pre_metrics_by_id[str(sid)] = m
        pre_list.append({
            "id": sid, "points": m["points"], "comments": m["comments"], "age_hours": m["age_hours"],
            "comment_growth_6h": m["comment_growth"]["6h"]["value"],
            "comment_growth_1h": m["comment_growth"]["1h"]["value"],
            "sustained_active_windows": m["sustained"]["active_windows"],
            "deleted": st["deleted"], "dead": st["dead"],
        })
    pcts = compute_cohort_percentiles(pre_list)
    for item in pre_list:
        pp, cp = pcts.get(item["id"], (0.5, 0.5))
        item["_p_pctl"], item["_c_pctl"] = pp, cp

    pool_result = pool.update_from_candidates(pre_list, feed_ids, t_start)
    pool_ids_set = {str(i) for i in pool_result["ids"]}
    pool.save(t_start)

    # Save basic article info long-term in data repo
    article_updates = {}
    updates_for_metrics = {}
    for sid, st in fetched_items.items():
        sid_s = str(sid)
        old = existing_articles.get(sid_s, {})
        created_at = st["story_created_at"] or old.get("story_created_at") or t_start
        cat_ids, cat_kw = matcher.classify(st["title"], st["text_excerpt"])
        feeds_union = sorted(set(old.get("feeds", [])) | {f for f in FEEDS if sid in feed_ids[f]})
        rec = dict(st)
        rec["story_created_at"] = created_at
        rec["first_seen_at"] = old.get("first_seen_at") or t_start
        rec["last_seen_at"] = t_start
        rec["feeds"] = feeds_union
        rec["categories"] = cat_ids
        rec["matched_keywords"] = cat_kw
        rec["latest_score"] = st["score"]
        rec["latest_descendants"] = st["descendants"]
        rec["latest_top_kids_count"] = st["kids_count"]
        rec["in_tracking_pool"] = sid_s in pool_ids_set
        rec["tracking_exit_reason"] = None if sid_s in pool_ids_set else (pool.data.get("evicted_history", {}).get(sid_s, {}) or {}).get("reason")
        article_updates[sid_s] = rec
    data_store.save_articles(article_updates, t_start)

    # Exited members flags update (keeps article basic info, clears in_tracking_pool)
    data_store.mark_pool_membership(pool_ids_set, {}, t_start)

    # Snapshot values: ONLY current tracking pool members produce new snapshots
    snapshot_values = {}
    for sid in fetched_items.keys():
        sid_s = str(sid)
        m = pre_metrics_by_id[sid_s]
        snapshot_values[sid_s] = (m["points"], m["comments"], m["top_level_count"])
    snap_result = data_store.append_snapshots(t_start, snapshot_values, min_interval_sec=min_interval, allowed_ids=pool_ids_set)
    main_recent_snap = append_main_recent_snapshots(store.data_dir, t_start, snapshot_values, min_interval)

    # Latest snapshot series after append for metrics & comment prioritization
    after_series_map = data_store.load_snapshots_for_range(t_start - lookback_h * 3600, t_start + 3600)

    comment_summary = {
        "selected": 0, "new_comments_stored": 0, "duplicate_comment_ids_skipped": 0,
        "status_breakdown": {"ok": 0, "no_comments": 0, "partial_failed": 0, "fetch_failed": 0, "story_missing": 0},
    }
    comment_summary_updates: dict[str, dict] = {}

    if enable_comments:
        metric_items = []
        for sid_s in sorted(pool_ids_set, key=int):
            if sid_s not in article_updates:
                continue
            st = article_updates[sid_s]
            m = compute_story_metrics(st, after_series_map.get(sid_s, []), cfg)
            metric_items.append((sid_s, st, m))
        targets = select_comment_targets(metric_items, policy, mode, feed_ids)
        target_map = dict(targets)
        target_stories = {sid_s: st for sid_s, st, _ in metric_items if sid_s in target_map}

        c_cfg = policy["comments"]
        semaphore = threading.BoundedSemaphore(cfg["max_workers"])
        lock = threading.Lock()
        results_list: list[dict] = []
        done_counter = {"n": 0}

        def _one_comment_story(entry):
            sid_s, st = entry
            res = fetch_comment_tree(
                story_id=int(sid_s),
                story_kids=st.get("kids") or [],
                client=client,
                api_base=api_base,
                max_comments=c_cfg["max_per_story"],
                max_depth=c_cfg["max_depth"],
                time_budget_sec=c_cfg["story_time_budget_sec"],
                workers=c_cfg["priority_weights"].get("story_fetch_workers_per_tree", 8),
                semaphore=semaphore,
            )
            failed_n = int(res.get("failed_count", 0))
            top_kids = st.get("kids") or []
            got = res["ordered_comments"]
            if st["descendants"] == 0 and not top_kids:
                status = "no_comments"
            elif failed_n > 0 and not got:
                status = "fetch_failed"
            elif failed_n > 0:
                status = "partial_failed"
            else:
                status = "ok"
            entry_res = {
                "story_id": int(sid_s),
                "story_descendants": st["descendants"],
                "top_kids": top_kids,
                "comments": got,
                "status": status,
                "truncated": res["truncated"],
                "budget_exhausted": res["budget_exhausted"],
                "failed_count": failed_n,
                "attempted_count": res.get("attempted_count", 0),
                "priority_reason": target_map.get(sid_s, ""),
            }
            with lock:
                results_list.append(entry_res)
                comment_summary["status_breakdown"][status] = comment_summary["status_breakdown"].get(status, 0) + 1
                done_counter["n"] += 1
                if done_counter["n"] % 10 == 0:
                    logger.info("comment trees completed: %d/%d", done_counter["n"], len(target_stories))

        outer_workers = c_cfg.get("comment_fetch_outer_workers", 4)
        with ThreadPoolExecutor(max_workers=outer_workers) as cpool:
            list(cpool.map(_one_comment_story, target_stories.items()))

        rec_res = data_store.record_comment_fetches(t_start, results_list)
        comment_summary["selected"] = len(target_stories)
        comment_summary["new_comments_stored"] = rec_res["new_comments_stored"]
        comment_summary["duplicate_comment_ids_skipped"] = rec_res["duplicate_comment_ids_skipped"]
        comment_summary_updates = rec_res["comment_summary_updates"]

        # Merge coverage summary into main repo lightweight cache (not comment text)
        cov_cache_path = store.meta_dir / "comment-coverage.json"
        cov_cache = read_json(cov_cache_path, {}) or {}
        cov_cache.update(comment_summary_updates)
        if len(cov_cache) > 5000:
            keep = sorted(cov_cache.items(), key=lambda kv: kv[1].get("latest_fetched_at", 0), reverse=True)[:5000]
            cov_cache = dict(keep)
        atomic_write_json(cov_cache_path, cov_cache)

    # Update article-history rollups for pool articles with latest metrics
    metrics_entries_for_history = {}
    for sid_s, st in article_updates.items():
        if sid_s in pool_ids_set:
            m = compute_story_metrics(st, after_series_map.get(sid_s, []), cfg)
            metrics_entries_for_history[sid_s] = {
                "id": int(sid_s), "points": m["points"], "comments": m["comments"],
                "comment_growth_1h": m["comment_growth"]["1h"]["value"],
                "comment_growth_6h": m["comment_growth"]["6h"]["value"],
                "windows": m["comment_growth"], "points_windows": m["points_growth"],
            }

    data_store.upsert_article_histories(
        sorted(pool_ids_set, key=int),
        t_start,
        metrics_by_id=metrics_entries_for_history,
        comment_summary_map=comment_summary_updates or None,
    )
    data_store.update_manifest(updated_by=f"collect_{mode}")

    duration = round(time.monotonic() - t0, 2)
    summary = {
        "mode": mode,
        "t_now": t_start,
        "duration_sec": duration,
        "feed_counts": {k: len(v) for k, v in feed_ids.items()},
        "feeds_failed": feeds_failed,
        "candidates_requested": len(candidate_ids),
        "skipped_known_deleted_or_dead": len(skipped_known_dead_ids),
        "stories_fetched": len(fetched_items),
        "story_fetch_failures": story_failures,
        "story_error_samples": error_samples,
        "tracking_pool": pool_result["stats"],
        "snapshot_result": {k: v for k, v in snap_result.items() if k != "touched_ids"},
        "main_recent_snapshot_mirror": main_recent_snap,
        "comments": comment_summary,
        "data_repo_changed_files_count": len(data_store.changed_paths()),
        "http_stats": client.stats,
    }
    state = dict(prev_state)
    state.update({
        "schema_version": 1,
        "last_run_status": "ok" if not feeds_failed else "partial",
        "last_success_at": t_start,
        "last_run_at": t_start,
        "last_mode": mode,
        "topstories_ids": feed_ids["topstories"][:500],
        "last_run_story_ids": sorted(int(sid) for sid in pool_ids_set),
        "tracking_pool_size": pool_result["stats"]["size"],
        "consecutive_failures": 0,
        "last_error": None if not feeds_failed else f"partial feed failures: {feeds_failed}",
        "last_collect_summary": summary,
    })
    # Remove heavy tracked_ids list from main state (tracking-pool.json owns the pool)
    state.pop("tracked_ids", None)
    store.save_state(state)
    logger.info("collection done in %.1fs: %d fetched, pool=%d, comments=%s", duration, len(fetched_items), len(pool_ids_set), comment_summary)
    return summary
