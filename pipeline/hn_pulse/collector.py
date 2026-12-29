import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .categories import CategoryMatcher
from .comments import fetch_comment_tree, html_to_plain_text, merge_comment_bundle
from .config import load_collector_config
from .http_client import HttpClient, HttpFetchError
from .metrics import compute_story_metrics, is_high_discussion
from .storage import Store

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


def collect_stories(
    mode: str = "hourly",
    store: Store | None = None,
    client: HttpClient | None = None,
    matcher: CategoryMatcher | None = None,
    min_snapshot_interval_sec: int | None = None,
    t_now: int | None = None,
    enable_comments: bool = True,
) -> dict:
    cfg = load_collector_config()
    store = store or Store()
    client = client or HttpClient(
        user_agent=cfg["user_agent"],
        timeout_sec=cfg["request_timeout_sec"],
        max_retries=cfg["max_retries"],
        retry_backoff_sec=cfg["retry_backoff_sec"],
    )
    matcher = matcher or CategoryMatcher()

    t_start = t_now if t_now is not None else int(time.time())
    min_interval = cfg["min_snapshot_interval_sec"] if min_snapshot_interval_sec is None else min_snapshot_interval_sec
    api_base = cfg["api_base"].rstrip("/")

    prev_state = store.load_state()
    try:
        result = _run_collection(mode, store, client, matcher, cfg, t_start, min_interval, api_base, prev_state, enable_comments)
        return result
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


def _run_collection(mode, store, client, matcher, cfg, t_start, min_interval, api_base, prev_state, enable_comments) -> dict:
    t0 = time.monotonic()
    limits = cfg["daily_limits"] if mode == "daily" else cfg["hourly_limits"]
    max_tracked = cfg["daily_max_tracked_per_run"] if mode == "daily" else cfg["max_tracked_per_run"]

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

    existing_stories = store.load_all_stories()
    ordered_candidates: list[int] = []
    id_feeds: dict[int, list[str]] = {}
    seen = set()
    for feed in FEEDS:
        for sid in feed_ids[feed][: limits.get(feed, 0)]:
            if sid not in seen:
                seen.add(sid)
                ordered_candidates.append(sid)
            id_feeds.setdefault(sid, []).append(feed)

    active_horizon = t_start - cfg.get("track_active_age_hours", 48) * 3600
    extra_tracked = [
        int(k) for k, v in existing_stories.items()
        if int(k) not in seen
        and (v.get("story_created_at") or 0) >= active_horizon
        and int(v.get("score") or 0) >= 15
    ]
    extra_tracked.sort(key=lambda sid: int(existing_stories[str(sid)].get("last_seen_at") or 0), reverse=True)
    candidate_ids = ordered_candidates + extra_tracked
    candidate_ids = candidate_ids[:max_tracked]

    fetched_items: dict[int, dict] = {}
    story_failures = 0
    error_samples: list[str] = []

    def _fetch_story(sid: int):
        try:
            return sid, client.get_json(f"{api_base}/item/{sid}.json"), None
        except Exception as e:
            return sid, None, str(e)

    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool:
        for idx, (sid, raw, err) in enumerate(pool.map(_fetch_story, candidate_ids)):
            if err is not None or not isinstance(raw, dict) or not isinstance(raw.get("id"), int):
                story_failures += 1
                if err and len(error_samples) < 5:
                    error_samples.append(f"{sid}: {err[:120]}")
                continue
            fetched_items[int(raw["id"])] = normalize_story_item(raw)
            if (idx + 1) % 150 == 0:
                logger.info("fetched %d/%d story items", idx + 1, len(candidate_ids))

    success_ratio = len(fetched_items) / max(len(candidate_ids), 1)
    if len(fetched_items) < 20 or success_ratio < 0.3:
        raise CollectionFatalError(
            f"too few story items fetched successfully ({len(fetched_items)}/{len(candidate_ids)})"
        )

    snapshot_values = {
        str(sid): (st["score"], st["descendants"], st["kids_count"])
        for sid, st in fetched_items.items()
    }
    snap_result = store.append_snapshots(t_start, snapshot_values, min_interval_sec=min_interval)

    updates = {}
    for sid, st in fetched_items.items():
        sid_s = str(sid)
        old = existing_stories.get(sid_s, {})
        first_seen = old.get("first_seen_at") or t_start
        created_at = st["story_created_at"] or old.get("story_created_at") or t_start
        cat_ids, cat_kw = matcher.classify(st["title"], st["text_excerpt"])
        feeds_union = sorted(set(old.get("feeds", [])) | set(id_feeds.get(sid, [])))
        rec = dict(st)
        rec["story_created_at"] = created_at
        rec["first_seen_at"] = first_seen
        rec["last_seen_at"] = t_start
        rec["feeds"] = feeds_union
        rec["categories"] = cat_ids
        rec["matched_keywords"] = cat_kw
        updates[sid_s] = rec
    store.save_stories_batch(updates)

    comment_summary = {"selected": 0, "fetched_stories": 0, "comments_stored": 0, "truncated_stories": 0}
    if enable_comments:
        comment_summary = _update_comments(
            store, client, cfg, api_base, t_start, updates, list(feed_ids["topstories"]), mode
        )

    removed_shards = store.cleanup_old_snapshots(cfg.get("snapshot_retention_days", 120), t_start)

    all_stories_now = store.load_all_stories()
    tracked_sorted = sorted(
        all_stories_now.values(), key=lambda s: s.get("last_seen_at") or 0, reverse=True
    )
    tracked_ids = [int(s["id"]) for s in tracked_sorted[:8000]]

    duration = round(time.monotonic() - t0, 2)
    summary = {
        "mode": mode,
        "t_now": t_start,
        "duration_sec": duration,
        "feed_counts": {k: len(v) for k, v in feed_ids.items()},
        "feeds_failed": feeds_failed,
        "candidates_requested": len(candidate_ids),
        "stories_fetched": len(fetched_items),
        "story_fetch_failures": story_failures,
        "story_error_samples": error_samples,
        "snapshot_result": snap_result,
        "comments": comment_summary,
        "snapshot_shards_pruned": removed_shards,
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
        "last_run_story_ids": [int(sid) for sid in updates.keys()],
        "tracked_ids": tracked_ids,
        "consecutive_failures": 0,
        "last_error": None if not feeds_failed else f"partial feed failures: {feeds_failed}",
        "last_collect_summary": summary,
    })
    store.save_state(state)
    logger.info("collection done in %.1fs: %d stories, summary=%s", duration, len(fetched_items), summary)
    return summary


def _update_comments(store, client, cfg, api_base, t_start, updates, top_ids_order, mode="hourly") -> dict:
    now_series_map = store.load_snapshots_for_range(t_start - 40 * 3600, t_start + 3600)
    metric_items = []
    for sid_s, st in updates.items():
        series = now_series_map.get(sid_s, [])
        m = compute_story_metrics(st, series, cfg)
        metric_items.append((sid_s, st, m))

    chosen: dict[str, tuple[int, dict]] = {}
    limit = cfg["max_comment_stories_daily"] if mode == "daily" else cfg["max_comment_stories_hourly"]

    def _add_group(pairs, quota):
        added_here = 0
        for sid_s, st in pairs:
            if len(chosen) >= limit or added_here >= quota:
                break
            if sid_s not in chosen:
                chosen[sid_s] = (st["story_created_at"], st)
                added_here += 1

    top_rank_map = {sid: idx for idx, sid in enumerate(top_ids_order)}
    in_top = sorted(metric_items, key=lambda x: top_rank_map.get(x[1]["id"], 10**9))
    _add_group([(x[0], x[1]) for x in in_top], 15)

    def _g_val(m, w):
        v = m["comment_growth"][f"{w}h"]["value"]
        return v if v is not None else -10**9

    for w in (1, 6):
        ranked = sorted(metric_items, key=lambda x: _g_val(x[2], w), reverse=True)
        _add_group([(x[0], x[1]) for x in ranked if _g_val(x[2], w) > 0], 10)

    hd = [x for x in metric_items if is_high_discussion(x[2], cfg)]
    hd.sort(key=lambda x: (x[2]["comments_per_point"], x[2]["comments"]), reverse=True)
    _add_group([(x[0], x[1]) for x in hd], 10)

    by_comments = sorted(metric_items, key=lambda x: x[2]["comments"], reverse=True)
    _add_group([(x[0], x[1]) for x in by_comments if x[2]["comments"] >= 20], limit - len(chosen))

    semaphore = threading.BoundedSemaphore(cfg["max_workers"])
    bundles_to_save: dict[str, tuple[int, dict]] = {}
    stats = {"selected": len(chosen), "fetched_stories": 0, "comments_stored": 0, "truncated_stories": 0}
    lock = threading.Lock()

    def _process_story(entry):
        sid_s, (created_at, st) = entry
        story_id = int(sid_s)
        res = fetch_comment_tree(
            story_id=story_id,
            story_kids=st.get("kids") or [],
            client=client,
            api_base=api_base,
            max_comments=cfg["max_comments_per_story"],
            max_depth=cfg["max_comment_depth"],
            time_budget_sec=cfg["comment_story_time_budget_sec"],
            workers=8,
            semaphore=semaphore,
        )
        existing = store.load_comments_for_story(sid_s, created_at)
        bundle = merge_comment_bundle(
            existing=existing,
            story_id=story_id,
            story_kids=st.get("kids") or [],
            story_created_at=created_at,
            updated_at=t_start,
            story_descendants=st["descendants"],
            fetch_result=res,
        )
        with lock:
            bundles_to_save[sid_s] = (created_at, bundle)
            stats["fetched_stories"] += 1
            stats["comments_stored"] += bundle["fetched_count"]
            if bundle["truncated"]:
                stats["truncated_stories"] += 1
            if stats["fetched_stories"] % 10 == 0:
                logger.info("comment trees completed: %d/%d", stats["fetched_stories"], len(chosen))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_process_story, chosen.items()))

    store.save_comment_bundles(bundles_to_save)
    logger.info("comment update summary: %s", stats)
    return stats
