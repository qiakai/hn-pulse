import datetime as dt
import logging
import math
import shutil
import time
import urllib.parse
from pathlib import Path

from .algolia import RelatedHistoryClient, STOPWORDS
from .categories import CategoryMatcher
from .config import ROOT, load_category_config, load_collector_config
from .draw_charts import generate_draw_charts
from .metrics import compute_story_metrics, is_high_discussion
from .storage import Store, atomic_write_json, read_json, shift_date_str, utc_date_str

logger = logging.getLogger(__name__)

PUBLIC_DATA_DIR = ROOT / "public" / "data"


def _domain_of(url: str | None, sid: int) -> str:
    if not url:
        return "news.ycombinator.com"
    try:
        p = urllib.parse.urlparse(url if "://" in url else f"https://{url}")
        host = (p.netloc or p.path.split("/")[0]).lower()
        if host.startswith("www."):
            host = host[4:]
        return host or f"news.ycombinator.com"
    except Exception:
        return "news.ycombinator.com"


def _title_tokens(title: str) -> set[str]:
    import re
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{3,}", title or ""):
        wl = w.lower().strip(".-")
        if wl and wl not in STOPWORDS and len(wl) >= 4:
            out.add(wl)
    return out


def _make_entry(st: dict, m: dict | None, top_rank_map: dict[int, int], matcher: CategoryMatcher) -> dict:
    sid = int(st["id"])
    cats = st.get("categories") or ["other"]
    points = m["points"] if m else int(st.get("score") or 0)
    comments = m["comments"] if m else int(st.get("descendants") or 0)
    kids_count = m["top_level_count"] if m else int(st.get("kids_count") or 0)
    url = st.get("url") or f"https://news.ycombinator.com/item?id={sid}"

    entry = {
        "id": sid,
        "title": st.get("title") or "(untitled)",
        "url": url,
        "domain": _domain_of(st.get("url"), sid),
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
        "has_comments_data": False,
    }
    if m:
        entry["windows"] = m["comment_growth"]
        entry["points_windows"] = m["points_growth"]
        entry["observed_hours"] = m["comment_growth"]["24h"].get("observed_hours", 0)
    else:
        entry["observed_hours"] = 0
    return entry


def compute_daily_doc_for_date(date_str: str, store: Store, all_stories: dict[str, dict], matcher: CategoryMatcher, computed_at: int) -> dict:
    day_start = int(dt.datetime.fromisoformat(date_str).replace(tzinfo=dt.timezone.utc).timestamp())
    day_end = day_start + 86399
    snap_map = store.load_snapshots_for_range(day_start, day_end)

    observed = 0
    points_sum = 0
    comments_sum = 0
    points_delta_sum = 0
    comments_delta_sum = 0
    delta_covered = 0
    cat_acc: dict[str, dict] = {}

    def _cat_slot(cid: str):
        return cat_acc.setdefault(cid, {"story_count": 0, "points_sum": 0, "comments_sum": 0, "comments_delta_sum": 0})

    for sid_s, pts in snap_map.items():
        pts_today = [p for p in pts if day_start <= int(p[0]) <= day_end]
        if not pts_today:
            continue
        observed += 1
        last = pts_today[-1]
        first = pts_today[0]
        points_sum += int(last[1])
        comments_sum += int(last[2])
        has_delta = len(pts_today) >= 2
        if has_delta:
            delta_covered += 1
            points_delta_sum += int(last[1] - first[1])
            comments_delta_sum += int(last[2] - first[2])

        st = all_stories.get(sid_s, {})
        cats = st.get("categories") or ["other"]
        for cid in cats:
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
            "story_count": n,
            "points_sum": slot["points_sum"],
            "comments_sum": slot["comments_sum"],
            "avg_points": round(slot["points_sum"] / n, 2) if n else 0,
            "avg_comments": round(slot["comments_sum"] / n, 2) if n else 0,
            "comments_delta_sum": slot["comments_delta_sum"],
        }

    return {
        "schema_version": 1,
        "date": date_str,
        "computed_at": computed_at,
        "source": f"data/snapshots/{date_str}.json",
        "story_count": observed,
        "new_story_count": new_story_count,
        "points_sum": points_sum,
        "comments_sum": comments_sum,
        "points_delta_sum": points_delta_sum,
        "comments_delta_sum": comments_delta_sum,
        "delta_covered_stories": delta_covered,
        "categories": cat_out,
    }


def _related_local(target: dict, candidates: list[dict], limit: int = 6) -> list[dict]:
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
    out = []
    for score, _, c, reason in scored[:limit]:
        out.append({
            "id": c["id"],
            "title": c["title"],
            "url": c["url"],
            "hn_url": c["hn_url"],
            "points": c["points"],
            "comments": c["comments"],
            "created_at": c["created_at"],
            "source": "local",
            "reason": reason,
        })
    return out


def run_analytics(
    store: Store | None = None,
    cfg: dict | None = None,
    matcher: CategoryMatcher | None = None,
    online_algolia: bool = False,
    write_draw: bool = False,
) -> dict:
    store = store or Store()
    cfg = cfg or load_collector_config()
    matcher = matcher or CategoryMatcher()

    state = store.load_state()
    all_stories = store.load_all_stories()
    now_wall = int(time.time())
    ref_ts = int(state.get("last_success_at") or max((s.get("last_seen_at") or 0) for s in all_stories.values()) or now_wall)

    top_ids = [int(x) for x in (state.get("topstories_ids") or [])]
    top_rank_map = {sid: idx + 1 for idx, sid in enumerate(top_ids)}

    active_ids_raw = state.get("last_run_story_ids") or []
    active_id_set = {str(x) for x in active_ids_raw if str(x) in all_stories}
    if not active_id_set:
        cutoff = ref_ts - 6 * 3600
        active_id_set = {sid for sid, s in all_stories.items() if (s.get("last_seen_at") or 0) >= cutoff}

    series_map = store.load_snapshots_for_range(ref_ts - 36 * 3600, ref_ts + 3600)
    active_entries = []
    all_entries = []
    for sid_s, st in all_stories.items():
        in_active = sid_s in active_id_set
        series = series_map.get(sid_s, []) if in_active else []
        m = compute_story_metrics(st, series, cfg) if in_active else None
        entry = _make_entry(st, m, top_rank_map, matcher)
        all_entries.append(entry)
        if in_active:
            active_entries.append(entry)

    entries_by_id = {e["id"]: e for e in all_entries}
    comments_dir_root = store.comments_dir
    has_comments_ids = set()
    for p in comments_dir_root.glob("*.json") if comments_dir_root.exists() else []:
        doc = read_json(p, {}) or {}
        has_comments_ids.update(int(k) for k in (doc.get("stories") or {}).keys())
    for e in active_entries + all_entries:
        e["has_comments_data"] = e["id"] in has_comments_ids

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
            -e["points"],
            -e["comments"],
        ),
    )[:50]
    boards["most_commented"] = sorted(active_entries, key=lambda e: (e["comments"], e["points"]), reverse=True)[:50]

    comment_growth_boards = {}
    points_growth_boards = {}
    growth_coverage = {}
    for w in (1, 6, 24):
        c_ranked = sorted(active_entries, key=_sort_key_growth("comment_growth", w), reverse=True)
        c_valid = [e for e in c_ranked if e[f"comment_growth_{w}h"] is not None]
        p_ranked = sorted(active_entries, key=_sort_key_growth("points_growth", w), reverse=True)
        p_valid = [e for e in p_ranked if e[f"points_growth_{w}h"] is not None]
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
            "id": cid,
            "name": matcher.names.get(cid, cid),
            "description": matcher.descriptions.get(cid, ""),
            "story_count": n,
            "points_sum": p_sum,
            "comments_sum": c_sum,
            "avg_points": round(p_sum / n, 2) if n else 0,
            "avg_comments": round(c_sum / n, 2) if n else 0,
            "comment_growth_6h_sum": sum(g6_vals) if g6_vals else None,
            "comment_growth_6h_coverage": len(g6_vals),
            "comment_growth_24h_sum": sum(g24_vals) if g24_vals else None,
            "comment_growth_24h_coverage": len(g24_vals),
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
    }

    recent_dates = []
    cur_d = today_str
    for _ in range(7):
        recent_dates.append(cur_d)
        cur_d = shift_date_str(cur_d, -1)
    recent_dates.sort()

    daily_docs = {}
    for d in recent_dates:
        doc = compute_daily_doc_for_date(d, store, all_stories, matcher, now_wall)
        if doc["story_count"] > 0:
            store.save_daily_analytics(d, doc)
            daily_docs[d] = doc

    trend_dates = list(daily_docs.keys())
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
            "max_comment_depth": cfg["max_comment_depth"],
            "max_comments_per_story": cfg["max_comments_per_story"],
        },
        "sustained_max_windows_observed": max_win_obs,
        "categories_catalog": [{"id": c["id"], "name": matcher.names[c["id"]], "description": matcher.descriptions[c["id"]]} for c in matcher.categories] + [{"id": matcher.other_id, "name": matcher.names[matcher.other_id], "description": matcher.descriptions[matcher.other_id]}],
    }

    algolia_client = RelatedHistoryClient(store, cfg, online=online_algolia)
    top_story_curves = []
    for e in boards["most_commented"][:2]:
        ser = series_map.get(str(e["id"]), [])
        if len(ser) >= 2:
            top_story_curves.append(({"id": e["id"], "title": e["title"]}, ser))

    draw_manifest = []
    stored_draw_dir = store.analytics_dir / "draw"
    draw_manifest_path = store.analytics_dir / "draw_manifest.json"
    if write_draw:
        try:
            draw_manifest = generate_draw_charts(
                stored_draw_dir, trends_7d, cat_stats, boards["high_discussion"], active_entries,
                top_story_curves, now_wall,
            )
            atomic_write_json(draw_manifest_path, draw_manifest)
        except Exception as e:
            logger.warning("draw chart generation failed, continuing without Draw SVG: %s", e)
            draw_manifest = read_json(draw_manifest_path, []) or []
    else:
        draw_manifest = read_json(draw_manifest_path, []) or []

    if draw_manifest:
        public_draw = PUBLIC_DATA_DIR / "draw"
        public_draw.mkdir(parents=True, exist_ok=True)
        for svg_path in stored_draw_dir.glob("*.svg") if stored_draw_dir.exists() else []:
            shutil.copy2(svg_path, public_draw / svg_path.name)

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

    store.analytics_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(store.analytics_dir / "latest.json", {**dashboard, "all_active_entries": active_entries})

    PUBLIC_DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(PUBLIC_DATA_DIR / "dashboard.json", dashboard)
    atomic_write_json(PUBLIC_DATA_DIR / "stories-index.json", {
        "schema_version": 1,
        "generated_at": now_wall,
        "categories": meta_block["categories_catalog"],
        "stories": active_entries,
    })

    _write_story_bundles(
        store, cfg, boards, active_entries, all_entries, series_map,
        algolia_client, online_algolia, draw_manifest,
    )
    algolia_client.flush()
    logger.info("analytics complete: active=%d, draw=%d, categories=%d", len(active_entries), len(draw_manifest), len(cat_stats))
    return dashboard


def _write_story_bundles(store, cfg, boards, active_entries, all_entries, series_map, algolia_client, online_algolia, draw_manifest) -> None:
    stories_out = PUBLIC_DATA_DIR / "stories"
    stories_out.mkdir(parents=True, exist_ok=True)
    for old in stories_out.glob("*.json"):
        old.unlink()

    priority_ids: list[int] = []
    seen = set()

    def _add_ids(entries):
        for e in entries:
            if e["id"] not in seen:
                seen.add(e["id"])
                priority_ids.append(e["id"])

    _add_ids(boards["composite"])
    _add_ids(boards["most_commented"])
    for w in ("1h", "6h", "24h"):
        _add_ids(boards["comment_growth"][w])
        _add_ids(boards["points_growth"][w])
    _add_ids(boards["high_discussion"])
    _add_ids(boards["sustained"])
    _add_ids(sorted(active_entries, key=lambda e: (e["created_at"] or 0), reverse=True))

    max_n = cfg.get("detail_bundle_top_n", 400)
    target_ids = priority_ids[:max_n]
    draw_by_story = {}
    for dm in draw_manifest:
        if dm["id"].startswith("story-") and dm["id"].endswith("-curve"):
            try:
                sid_part = int(dm["id"][len("story-"):-len("-curve")])
                draw_by_story[sid_part] = dm
            except ValueError:
                pass

    algolia_budget = cfg.get("algolia_related_max_stories", 60)
    written = 0
    for sid in target_ids:
        st_entry = next((e for e in all_entries if e["id"] == sid), None)
        if not st_entry:
            continue
        ser = series_map.get(str(sid), [])
        points_series = [[p[0], p[1], p[2]] for p in ser[-400:]]
        comments_bundle = None
        if st_entry.get("created_at"):
            comments_bundle = store.load_comments_for_story(str(sid), int(st_entry["created_at"]))

        related_local = _related_local(st_entry, all_entries, limit=6)
        related_external = []
        if online_algolia and algolia_budget > 0 and written < algolia_budget:
            related_external = algolia_client.get(sid, st_entry["title"], limit=5)
        elif not online_algolia:
            related_external = algolia_client.get(sid, st_entry["title"], limit=5)

        bundle = {
            "schema_version": 1,
            "story": st_entry,
            "series": points_series,
            "comments_bundle": comments_bundle,
            "related_local": related_local,
            "related_external": related_external,
            "draw_chart": draw_by_story.get(sid),
            "generated_at": int(time.time()),
        }
        atomic_write_json(stories_out / f"{sid}.json", bundle)
        written += 1
    logger.info("story detail bundles written: %d", written)
