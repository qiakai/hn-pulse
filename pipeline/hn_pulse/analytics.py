import datetime as dt
import logging
import shutil
import time
import urllib.parse
from pathlib import Path

from .algolia import RelatedHistoryClient
from .categories import CategoryMatcher
from .config import ROOT, load_collector_config, load_data_policy
from .data_repo import DataRepoStore
from .draw_charts import generate_draw_charts
from .metrics import compute_story_metrics, is_high_discussion
from .storage import Store, atomic_write_json, read_json, shift_date_str, utc_date_str

logger = logging.getLogger(__name__)

PUBLIC_DATA_DIR = ROOT / "public" / "data"
MAIN_LATEST_DIR = ROOT / "data" / "latest"


def _domain_of(url: str | None) -> str:
    if not url:
        return "news.ycombinator.com"
    try:
        p = urllib.parse.urlparse(url if "://" in url else f"https://{url}")
        host = (p.netloc or p.path.split("/")[0]).lower()
        if host.startswith("www."):
            host = host[4:]
        return host or "news.ycombinator.com"
    except Exception:
        return "news.ycombinator.com"


def _title_tokens(title: str) -> set[str]:
    import re
    from .algolia import STOPWORDS
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{3,}", title or ""):
        wl = w.lower().strip(".-")
        if wl and wl not in STOPWORDS and len(wl) >= 4:
            out.add(wl)
    return out


def _make_entry(st: dict, m: dict | None, top_rank_map: dict[int, int], matcher: CategoryMatcher) -> dict:
    sid = int(st["id"])
    cats = st.get("categories") or ["other"]
    points = m["points"] if m else int(st.get("latest_score", st.get("score", 0)) or 0)
    comments = m["comments"] if m else int(st.get("latest_descendants", st.get("descendants", 0)) or 0)
    kids_count = m["top_level_count"] if m else int(st.get("latest_top_kids_count", st.get("kids_count", 0)) or 0)
    url = st.get("url") or f"https://news.ycombinator.com/item?id={sid}"

    entry = {
        "id": sid,
        "title": st.get("title") or "(untitled)",
        "url": url,
        "domain": _domain_of(st.get("url")),
        "hn_url": f"https://news.ycombinator.com/item?id={sid}",
        "by": st.get("by") or "",
        "type": st.get("type") or "story",
        "created_at": st.get("story_created_at") or st.get("time"),
        "first_seen_at": st.get("first_seen_at"),
        "last_seen_at": st.get("last_seen_at"),
        "points": points,
        "comments": comments,
        "top_level_count": kids_count,
        "comments_per_point": round(comments / max(points, 1), 4),
        "age_hours": m["age_hours"] if m else None,
        "categories": cats,
        "category_names": [matcher.names.get(c, c) for c in cats],
        "matched_keywords": st.get("matched_keywords", {}),
        "comment_growth_1h": m["comment_growth"]["1h"]["value"] if m else None,
        "comment_growth_6h": m["comment_growth"]["6h"]["value"] if m else None,
        "comment_growth_24h": m["comment_growth"]["24h"]["value"] if m else None,
        "points_growth_1h": m["points_growth"]["1h"]["value"] if m else None,
        "points_growth_6h": m["points_growth"]["6h"]["value"] if m else None,
        "points_growth_24h": m["points_growth"]["24h"]["value"] if m else None,
        "points_per_hour": m["points_per_hour"] if m else None,
        "comments_per_hour": m["comments_per_hour"] if m else None,
        "rate_window": m["rate_window"] if m else None,
        "rate_span_hours": m["rate_span_hours"] if m else None,
        "sustained_windows_observed": m["sustained"]["windows_observed"] if m else 0,
        "sustained_active_windows": m["sustained"]["active_windows"] if m else 0,
        "sustained_qualifies": m["sustained"]["qualifies"] if m else False,
        "topstories_rank": top_rank_map.get(sid),
        "deleted": bool(st.get("deleted", False)),
        "dead": bool(st.get("dead", False)),
        "in_tracking_pool": bool(st.get("in_tracking_pool", False)),
        "tracking_exit_reason": st.get("tracking_exit_reason"),
        "has_comments_data": False,
    }
    if m:
        entry["windows"] = m["comment_growth"]
        entry["points_windows"] = m["points_growth"]
        entry["observed_hours"] = m["comment_growth"]["24h"].get("observed_hours", 0)
    else:
        entry["observed_hours"] = 0
    return entry


def _compact_entry_for_index(e: dict) -> dict:
    """Lighter index entry: keeps flat fields used for sorting/filtering, omits nested windows duplicates."""
    return {k: v for k, v in e.items() if k not in ("windows", "points_windows")}


def compute_daily_doc_for_date(date_str: str, data_store: DataRepoStore, all_stories: dict[str, dict], matcher: CategoryMatcher, computed_at: int) -> dict:
    day_start = int(dt.datetime.fromisoformat(date_str).replace(tzinfo=dt.timezone.utc).timestamp())
    day_end = day_start + 86399
    snap_map = data_store.load_snapshots_for_range(day_start, day_end)

    observed = 0
    points_sum = comments_sum = points_delta_sum = comments_delta_sum = delta_covered = 0
    cat_acc: dict[str, dict] = {}

    def _cat_slot(cid: str):
        return cat_acc.setdefault(cid, {"story_count": 0, "points_sum": 0, "comments_sum": 0, "comments_delta_sum": 0})

    for sid_s, pts in snap_map.items():
        pts_today = [p for p in pts if day_start <= int(p[0]) <= day_end]
        if not pts_today:
            continue
        observed += 1
        last, first = pts_today[-1], pts_today[0]
        points_sum += int(last[1])
        comments_sum += int(last[2])
        has_delta = len(pts_today) >= 2
        if has_delta:
            delta_covered += 1
            points_delta_sum += int(last[1] - first[1])
            comments_delta_sum += int(last[2] - first[2])

        st = all_stories.get(sid_s, {})
        for cid in (st.get("categories") or ["other"]):
            slot = _cat_slot(cid)
            slot["story_count"] += 1
            slot["points_sum"] += int(last[1])
            slot["comments_sum"] += int(last[2])
            if has_delta:
                slot["comments_delta_sum"] += int(last[2] - first[2])

    new_story_count = sum(
        1 for st in all_stories.values()
        if st.get("story_created_at") and day_start <= int(st["story_created_at"]) <= day_end
    )

    cat_out = {}
    for cid, slot in cat_acc.items():
        n = slot["story_count"]
        cat_out[cid] = {
            "story_count": n, "points_sum": slot["points_sum"], "comments_sum": slot["comments_sum"],
            "avg_points": round(slot["points_sum"] / n, 2) if n else 0,
            "avg_comments": round(slot["comments_sum"] / n, 2) if n else 0,
            "comments_delta_sum": slot["comments_delta_sum"],
        }

    return {
        "schema_version": 2,
        "date": date_str,
        "computed_at": computed_at,
        "source": f"hn-pulse-data/snapshots/{date_str}",
        "story_count": observed,
        "new_story_count": new_story_count,
        "points_sum": points_sum,
        "comments_sum": comments_sum,
        "points_delta_sum": points_delta_sum,
        "comments_delta_sum": comments_delta_sum,
        "delta_covered_stories": delta_covered,
        "categories": cat_out,
    }


def compute_related_local_entry(target: dict, candidates: list[dict], limit: int = 6) -> list[dict]:
    t_cats = {c for c in target["categories"] if c != "other"}
    t_words = _title_tokens(target["title"])
    scored = []
    for c in candidates:
        if c["id"] == target["id"] or c.get("deleted") or c.get("dead"):
            continue
        shared_cats = t_cats.intersection({x for x in c["categories"] if x != "other"})
        shared_words = t_words.intersection(_title_tokens(c["title"]))
        score = 2 * len(shared_cats) + len(shared_words)
        if score >= 2:
            reasons = []
            if shared_cats:
                reasons.append(f"共同分类 {len(shared_cats)} 个")
            if shared_words:
                reasons.append("共同关键词: " + ", ".join(sorted(shared_words)[:3]))
            scored.append((score, c["points"], c, "；".join(reasons)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [{
        "id": c["id"], "title": c["title"], "url": c["url"], "hn_url": c["hn_url"],
        "points": c["points"], "comments": c["comments"], "created_at": c["created_at"],
        "source": "local", "reason": reason,
    } for _, _, c, reason in scored[:limit]]


def _compact_board_snapshot(boards: dict, top_n: int) -> dict:
    def _slim(e: dict) -> dict:
        return {
            "id": e["id"], "title": e["title"], "points": e["points"], "comments": e["comments"],
            "comment_growth_1h": e.get("comment_growth_1h"), "comment_growth_6h": e.get("comment_growth_6h"),
            "comment_growth_24h": e.get("comment_growth_24h"), "points_growth_6h": e.get("points_growth_6h"),
            "comments_per_point": e.get("comments_per_point"), "created_at": e.get("created_at"),
            "categories": e.get("categories", []), "hn_url": e.get("hn_url"), "url": e.get("url"),
        }

    out = {}
    for k, v in boards.items():
        if isinstance(v, list):
            out[k] = [_slim(x) for x in v[:top_n]]
        elif isinstance(v, dict):
            out[k] = {kk: [_slim(x) for x in vv[:top_n]] for kk, vv in v.items()}
    return out


def run_analytics(
    store: Store | None = None,
    cfg: dict | None = None,
    matcher: CategoryMatcher | None = None,
    online_algolia: bool = False,
    write_draw: bool = False,
    data_store: DataRepoStore | None = None,
    main_latest_dir: Path | None = None,
    policy: dict | None = None,
    mode: str | None = None,
    write_to_public: bool = True,
) -> dict:
    policy = policy or load_data_policy()
    store = store or Store()
    data_store = data_store or DataRepoStore(Path(store.data_dir) / "_local_data_repo", policy)
    cfg = cfg or load_collector_config()
    matcher = matcher or CategoryMatcher()

    latest_dir = Path(main_latest_dir) if main_latest_dir else (store.data_dir.parent / "data" / "latest" if (store.data_dir.name == "data") else store.data_dir / "latest")
    latest_dir.mkdir(parents=True, exist_ok=True)

    state = store.load_state()
    all_stories = data_store.load_all_articles()
    now_wall = int(time.time())
    ref_ts = int(state.get("last_success_at") or max((s.get("last_seen_at") or 0) for s in all_stories.values()) or now_wall)

    top_ids = [int(x) for x in (state.get("topstories_ids") or [])]
    top_rank_map = {sid: idx + 1 for idx, sid in enumerate(top_ids)}

    pool_path = store.meta_dir / "tracking-pool.json"
    pool_doc = read_json(pool_path, {}) or {}
    pool_members = pool_doc.get("members") or {}
    active_id_set = {str(k) for k in pool_members.keys() if str(k) in all_stories}
    if not active_id_set:
        active_id_set = {str(x) for x in (state.get("last_run_story_ids") or []) if str(x) in all_stories}

    lookback_h = policy["snapshots"]["window_lookback_hours"]
    series_map = data_store.load_snapshots_for_range(ref_ts - lookback_h * 3600, ref_ts + 3600)

    cov_cache = read_json(store.meta_dir / "comment-coverage.json", {}) or {}
    active_entries = []
    for sid_s in sorted(active_id_set, key=int):
        st = all_stories[sid_s]
        m = compute_story_metrics(st, series_map.get(sid_s, []), cfg)
        e = _make_entry(st, m, top_rank_map, matcher)
        e["has_comments_data"] = sid_s in cov_cache
        active_entries.append(e)

    active_id_int_set = {e["id"] for e in active_entries}
    active_entries.sort(key=lambda e: (e["topstories_rank"] if e["topstories_rank"] is not None else 10**9))

    def _sort_key_growth(key, w):
        def f(e):
            v = e[f"{key}_{w}h"]
            return (v is not None, v if v is not None else 0, e["comments"])
        return f

    boards = {}
    boards["composite"] = sorted(
        active_entries,
        key=lambda e: (
            0 if e["topstories_rank"] is not None else 1,
            e["topstories_rank"] if e["topstories_rank"] is not None else 10**9,
            -e["points"], -e["comments"],
        ),
    )[:50]
    boards["most_commented"] = sorted(active_entries, key=lambda e: (e["comments"], e["points"]), reverse=True)[:50]

    comment_growth_boards = {}
    points_growth_boards = {}
    growth_coverage = {}
    for w in (1, 6, 24):
        c_valid = [e for e in sorted(active_entries, key=_sort_key_growth("comment_growth", w), reverse=True) if e[f"comment_growth_{w}h"] is not None]
        p_valid = [e for e in sorted(active_entries, key=_sort_key_growth("points_growth", w), reverse=True) if e[f"points_growth_{w}h"] is not None]
        comment_growth_boards[f"{w}h"] = c_valid[:30]
        points_growth_boards[f"{w}h"] = p_valid[:30]
        growth_coverage[f"{w}h"] = {"eligible": len(c_valid), "insufficient": len(active_entries) - len(c_valid), "total": len(active_entries)}
    boards["comment_growth"] = comment_growth_boards
    boards["points_growth"] = points_growth_boards

    hd_entries = [e for e in active_entries if is_high_discussion(e, cfg)]
    hd_entries.sort(key=lambda e: (e["comments_per_point"], e["comments"], e["points"]), reverse=True)
    boards["high_discussion"] = hd_entries[:30]

    min_act = cfg.get("sustained_min_active_windows", 2)
    sus_qual = [e for e in active_entries if e["sustained_qualifies"] and e["sustained_active_windows"] >= min_act]
    sus_qual.sort(key=lambda e: (e["sustained_active_windows"], e["sustained_windows_observed"], e["comments"]), reverse=True)
    max_win_obs = max((e["sustained_windows_observed"] for e in active_entries), default=0)
    boards["sustained"] = sus_qual[:30]

    cat_stats = []
    for cat in matcher.categories + [matcher.config["other"]]:
        cid = cat["id"]
        sub = [e for e in active_entries if cid in e["categories"]]
        n = len(sub)
        p_sum = sum(e["points"] for e in sub)
        c_sum = sum(e["comments"] for e in sub)
        g24_vals = [e["comment_growth_24h"] for e in sub if e["comment_growth_24h"] is not None]
        g6_vals = [e["comment_growth_6h"] for e in sub if e["comment_growth_6h"] is not None]
        heating_n = sum(1 for e in sub if e["comment_growth_6h"] is not None and e["comment_growth_6h"] >= cfg.get("heating_comment_delta_6h", 20))
        cat_stats.append({
            "id": cid, "name": matcher.names.get(cid, cid), "description": matcher.descriptions.get(cid, ""),
            "story_count": n, "points_sum": p_sum, "comments_sum": c_sum,
            "avg_points": round(p_sum / n, 2) if n else 0, "avg_comments": round(c_sum / n, 2) if n else 0,
            "comment_growth_6h_sum": sum(g6_vals) if g6_vals else None, "comment_growth_6h_coverage": len(g6_vals),
            "comment_growth_24h_sum": sum(g24_vals) if g24_vals else None, "comment_growth_24h_coverage": len(g24_vals),
            "heating_stories_count": heating_n if g6_vals else None,
        })

    non_other_cats = [c for c in cat_stats if c["id"] != "other"]
    active_cat_count = sum(1 for c in non_other_cats if c["story_count"] > 0)
    six_h_ready = growth_coverage["6h"]["eligible"] > 0
    heating_cat_count = sum(1 for c in non_other_cats if (c["heating_stories_count"] or 0) > 0) if six_h_ready else None

    today_str = utc_date_str(ref_ts)
    today_pool = [e for e in active_entries if e.get("last_seen_at") and utc_date_str(e["last_seen_at"]) == today_str]
    overview = {
        "date_utc": today_str,
        "story_count": len(active_entries),
        "today_observed_count": len(today_pool),
        "comments_sum": sum(e["comments"] for e in active_entries),
        "points_sum": sum(e["points"] for e in active_entries),
        "active_category_count": active_cat_count,
        "heating_category_count": heating_cat_count,
        "heating_threshold_6h": cfg.get("heating_comment_delta_6h", 20),
        "six_h_window_ready": six_h_ready,
        "tracking_pool_cap": policy["tracking_pool"]["max_size"],
    }

    # Daily stats -> data repo daily/YYYY/MM.json (long-term)
    recent_dates = []
    cur_d = today_str
    for _ in range(7):
        recent_dates.append(cur_d)
        cur_d = shift_date_str(cur_d, -1)
    recent_dates.sort()

    computed_daily = {}
    for d in recent_dates:
        doc = compute_daily_doc_for_date(d, data_store, all_stories, matcher, now_wall)
        if doc["story_count"] > 0:
            computed_daily[d] = doc
    if computed_daily:
        data_store.save_daily_stats(computed_daily)

    # Merge with any historical daily stats already archived in data repo (e.g. migrated days)
    archived = data_store.load_daily_stats(recent_dates[0], recent_dates[-1])
    daily_docs = {d: v for d, v in archived.items() if v.get("story_count", 0) > 0}
    for d, v in computed_daily.items():
        daily_docs[d] = v

    trend_dates = sorted(daily_docs.keys())[-7:]
    trends_7d = {
        "dates": trend_dates,
        "target_days": 7,
        "available_days": len(trend_dates),
        "story_count": [daily_docs[d]["story_count"] for d in trend_dates],
        "new_story_count": [daily_docs[d]["new_story_count"] for d in trend_dates],
        "points_sum": [daily_docs[d]["points_sum"] for d in trend_dates],
        "comments_sum": [daily_docs[d]["comments_sum"] for d in trend_dates],
        "comments_delta_sum": [daily_docs[d]["comments_delta_sum"] for d in trend_dates],
        "by_category": {},
    }
    for c in non_other_cats + [x for x in cat_stats if x["id"] == "other"]:
        cid = c["id"]
        trends_7d["by_category"][cid] = {
            "name": c["name"],
            "story_count": [daily_docs[d]["categories"].get(cid, {}).get("story_count", 0) for d in trend_dates],
            "points_sum": [daily_docs[d]["categories"].get(cid, {}).get("points_sum", 0) for d in trend_dates],
            "comments_sum": [daily_docs[d]["categories"].get(cid, {}).get("comments_sum", 0) for d in trend_dates],
            "avg_points": [daily_docs[d]["categories"].get(cid, {}).get("avg_points", 0) for d in trend_dates],
            "avg_comments": [daily_docs[d]["categories"].get(cid, {}).get("avg_comments", 0) for d in trend_dates],
        }

    max_observed_span_h = max((e.get("observed_hours") or 0 for e in active_entries), default=0)
    meta_block = {
        "generated_at": now_wall,
        "last_collect_at": state.get("last_success_at"),
        "last_run_status": state.get("last_run_status", "unknown"),
        "last_error": state.get("last_error"),
        "consecutive_failures": state.get("consecutive_failures", 0),
        "last_mode": state.get("last_mode"),
        "collect_summary": state.get("last_collect_summary"),
        "active_pool_size": len(active_entries),
        "tracking_pool_max": policy["tracking_pool"]["max_size"],
        "max_observed_span_hours": round(max_observed_span_h, 2),
        "growth_coverage": growth_coverage,
        "rules": {
            "high_discussion_min_comments": cfg["high_discussion_min_comments"],
            "high_discussion_max_age_hours": cfg["high_discussion_max_age_hours"],
            "sustained_window_hours": cfg["sustained_window_hours"],
            "sustained_min_windows_observed": cfg["sustained_min_windows_observed"],
            "sustained_min_active_windows": min_act,
            "sustained_min_comment_delta": cfg["sustained_min_comment_delta"],
            "sustained_min_points_delta": cfg["sustained_min_points_delta"],
            "heating_comment_delta_6h": cfg.get("heating_comment_delta_6h", 20),
            "max_comment_depth": policy["comments"]["max_depth"],
            "max_comments_per_story": policy["comments"]["max_per_story"],
        },
        "sustained_max_windows_observed": max_win_obs,
        "categories_catalog": [{"id": c["id"], "name": matcher.names[c["id"]], "description": matcher.descriptions[c["id"]]} for c in matcher.categories] + [{"id": matcher.other_id, "name": matcher.names[matcher.other_id], "description": matcher.descriptions[matcher.other_id]}],
    }

    # Draw SVGs stored in main repo latest display dir (served by GitHub Pages)
    stored_draw_dir = latest_dir / "draw"
    draw_manifest_path = latest_dir / "draw_manifest.json"
    top_story_curves = []
    for e in boards["most_commented"][:2]:
        ser = series_map.get(str(e["id"]), [])
        if len(ser) >= 2:
            top_story_curves.append(({"id": e["id"], "title": e["title"]}, ser))
    if write_draw:
        try:
            draw_manifest = generate_draw_charts(
                stored_draw_dir, trends_7d, cat_stats, boards["high_discussion"], active_entries,
                top_story_curves, now_wall,
            )
            atomic_write_json(draw_manifest_path, draw_manifest)
        except Exception as e:
            logger.warning("draw chart generation failed: %s", e)
            draw_manifest = read_json(draw_manifest_path, []) or []
    else:
        draw_manifest = read_json(draw_manifest_path, []) or []

    scatter_points = [{"id": e["id"], "points": e["points"], "comments": e["comments"]} for e in active_entries]
    dashboard = {
        "schema_version": 1,
        "overview": overview,
        "boards": boards,
        "growth_coverage": growth_coverage,
        "sustained_max_windows_observed": max_win_obs,
        "category_stats": cat_stats,
        "trends_7d": trends_7d,
        "scatter_points": scatter_points,
        "meta": meta_block,
        "draw_manifest": draw_manifest,
        "rules_text": {
            "composite": "综合热度榜默认按 HN 官方 Top Stories 当前顺序排列（未在当前 Top 列表中的文章排在其后按 Points 降序），支持切换 Points、Comments、增长量、发布时间等排序。",
            "most_commented": "评论最多榜：按当前活跃追踪池内文章的 HN descendants（评论总数）降序排列。descendants 是评论树总条数，不等于评论人数。",
            "comment_growth": "评论增长榜：仅纳入具有满足窗口条件的历史快照的文章，按 (当前 Comments − 基准快照 Comments) 降序；基准须位于窗口起点之前且偏差在容差内（1h 容差 0.5h，6h 容差 2h，24h 容差 3h），不做插值估算。",
            "points_growth": "Points 增长榜：与评论增长榜相同的历史快照口径，按 Points 真实增量排序。",
            "high_discussion": f"高讨论候选：Comments ≥ {cfg['high_discussion_min_comments']}、发布时长 ≤ {cfg['high_discussion_max_age_hours']} 小时的文章，按 Comments / max(Points, 1) 比值降序。评论占比高可能源于话题适合讨论，不代表争议结论。",
            "sustained": f"持续热门榜：以 {cfg['sustained_window_hours']} 小时为窗口（需覆盖窗口时长 ≥66% 且首尾偏差 ≤1h），窗口内新增评论 ≥ {cfg['sustained_min_comment_delta']} 或新增 Points ≥ {cfg['sustained_min_points_delta']} 记为活跃窗口；要求完整窗口 ≥ {cfg['sustained_min_windows_observed']} 且活跃窗口 ≥ {min_act}。",
        },
    }

    # Write lightweight main repo latest display data (committed)
    atomic_write_json(latest_dir / "dashboard.json", dashboard)
    atomic_write_json(latest_dir / "stories-index.json", {
        "schema_version": 1,
        "generated_at": now_wall,
        "categories": meta_block["categories_catalog"],
        "stories": [_compact_entry_for_index(e) for e in active_entries],
    })
    history_config = {
        "schema_version": 1,
        "base_url": policy["data_repo"]["raw_base_url"],
        "repo": f"{policy['data_repo']['owner']}/{policy['data_repo']['name']}",
        "branch": policy["data_repo"]["branch"],
        "manifest_path": "manifest/index.json",
        "retention_days": {
            "comments": policy["comments"]["retention_days"],
            "snapshots": policy["snapshots"]["retention_days"],
            "daily_rankings": policy["rankings"]["daily_data_repo_retention_days"],
        },
        "generated_at": now_wall,
    }
    atomic_write_json(latest_dir / "history-config.json", history_config)

    # Data repo index/meta info in main repo data/meta/data-repo.json
    root_manifest = read_json(data_store._abs("manifest/index.json"), {}) or {}
    data_repo_meta = {
        "schema_version": 1,
        "repo": history_config["repo"],
        "branch": history_config["branch"],
        "raw_base_url": history_config["base_url"],
        "manifest_path": "manifest/index.json",
        "updated_at": now_wall,
        "date_ranges": root_manifest.get("date_ranges"),
        "counts": root_manifest.get("counts"),
        "data_repo_commit_sha": state.get("data_repo_commit_sha"),
    }
    atomic_write_json(store.meta_dir / "data-repo.json", data_repo_meta)

    # Hourly rankings in main repo data/recent/hourly-rankings (7 days retention)
    recent_rank_dir = store.data_dir / "recent" / "hourly-rankings"
    recent_rank_dir.mkdir(parents=True, exist_ok=True)
    for p_old in recent_rank_dir.glob("*.json"):
        if p_old.stem < shift_date_str(today_str, -policy["rankings"]["hourly_main_repo_retention_days"]):
            p_old.unlink()
    hr_file = recent_rank_dir / f"{today_str}.json"
    hr_doc = read_json(hr_file, None) or {"schema_version": 1, "date": today_str, "snapshots": []}
    hour_ts = (now_wall // 3600) * 3600
    hr_doc["snapshots"] = [s for s in hr_doc.get("snapshots", []) if int(s.get("ts", 0)) != hour_ts]
    hr_doc["snapshots"].append({
        "ts": now_wall,
        "boards": _compact_board_snapshot(boards, policy["rankings"]["hourly_archive_top_n"]),
    })
    hr_doc["snapshots"].sort(key=lambda x: x["ts"])
    atomic_write_json(hr_file, hr_doc)

    # Daily rankings archive in data repo (180 days retention)
    if mode == "daily" or data_store.load_daily_ranking(today_str) is None:
        data_store.save_daily_ranking(
            today_str, _compact_board_snapshot(boards, policy["rankings"]["daily_archive_top_n"]), now_wall
        )

    # Update article-history rollups with full entries + Algolia related_external cache (data repo)
    algolia_client = RelatedHistoryClient(store, cfg, online=online_algolia)
    algolia_budget = cfg.get("algolia_related_max_stories", 60)
    related_external_map: dict[int, list] = {}
    for idx, e in enumerate(boards["composite"][:max(algolia_budget, 120)]):
        if idx < algolia_budget or not online_algolia:
            rel = algolia_client.get(e["id"], e["title"], limit=5)
            if rel:
                related_external_map[e["id"]] = rel
    algolia_client.flush()

    cs_map = {}
    for sid_s in active_id_set:
        cc = cov_cache.get(sid_s)
        if cc:
            cs_map[sid_s] = {
                "latest_fetched_at": cc.get("latest_fetched_at"), "status": cc.get("status"),
                "story_descendants": cc.get("story_descendants"), "stored_total": cc.get("stored_total"),
                "coverage_ratio": cc.get("coverage_ratio"), "truncated": cc.get("truncated"), "top_kids": cc.get("top_kids") or [],
            }
    metrics_by_id = {str(e["id"]): e for e in active_entries}
    data_store.upsert_article_histories(
        sorted(active_id_set, key=int), now_wall,
        metrics_by_id=metrics_by_id, related_external_map=related_external_map, comment_summary_map=cs_map or None,
    )
    data_store.update_manifest(updated_by="analytics")

    if write_to_public:
        export_public_data(store=store, latest_dir=latest_dir)

    logger.info("analytics complete: active=%d, draw=%d, pool_cap=%d", len(active_entries), len(draw_manifest), policy["tracking_pool"]["max_size"])
    return dashboard


def export_public_data(store: Store | None = None, latest_dir: Path | None = None) -> dict:
    """Pure offline build export from main repo committed data/latest/ to public/data/."""
    store = store or Store()
    latest_dir = Path(latest_dir) if latest_dir else MAIN_LATEST_DIR
    dash_path = latest_dir / "dashboard.json"
    idx_path = latest_dir / "stories-index.json"
    if not dash_path.exists() or not idx_path.exists():
        raise FileNotFoundError(f"main repo lightweight latest data missing in {latest_dir}; run collect/daily first")

    PUBLIC_DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Clear stale heavy prebuilt story bundles from previous architecture
    old_stories = PUBLIC_DATA_DIR / "stories"
    if old_stories.exists():
        shutil.rmtree(old_stories)

    for fname in ("dashboard.json", "stories-index.json", "history-config.json"):
        src = latest_dir / fname
        if src.exists():
            shutil.copy2(src, PUBLIC_DATA_DIR / fname)

    draw_src = latest_dir / "draw"
    draw_dst = PUBLIC_DATA_DIR / "draw"
    if draw_dst.exists():
        shutil.rmtree(draw_dst)
    if draw_src.exists():
        shutil.copytree(draw_src, draw_dst)

    res_report = store.meta_dir / "resource-report.json"
    if res_report.exists():
        shutil.copy2(res_report, PUBLIC_DATA_DIR / "resource-report.json")

    dash = read_json(dash_path, {}) or {}
    idx = read_json(idx_path, {}) or {}
    return {
        "dashboard_bytes": (PUBLIC_DATA_DIR / "dashboard.json").stat().st_size,
        "stories_index_bytes": (PUBLIC_DATA_DIR / "stories-index.json").stat().st_size,
        "stories_count": len(idx.get("stories") or []),
        "draw_svgs": len(list(draw_dst.glob("*.svg"))) if draw_dst.exists() else 0,
        "draw_manifest_entries": len(dash.get("draw_manifest") or []),
    }
