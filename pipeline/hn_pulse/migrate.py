import logging
from pathlib import Path

from .data_repo import DATA_SCHEMA_VERSION, DataRepoStore
from .storage import Store, read_json, utc_date_str

logger = logging.getLogger(__name__)


def collect_legacy_inventory(legacy_dir: Path) -> dict:
    legacy_dir = Path(legacy_dir)
    store = Store(legacy_dir)
    stories = store.load_all_stories()

    snap_series: dict[str, list[list[int]]] = {}
    snap_files = 0
    snap_raw_entries = 0
    for p in sorted((legacy_dir / "snapshots").glob("*.json")) if (legacy_dir / "snapshots").exists() else []:
        snap_files += 1
        doc = read_json(p, {}) or {}
        for sid_s, pts in (doc.get("series") or {}).items():
            snap_series.setdefault(str(sid_s), []).extend(pts)
            snap_raw_entries += len(pts)

    # Dedup snapshot (story_id, ts) pairs the same way the old reader does
    unique_snap_pairs = 0
    snap_ts_all = []
    for sid_s, pts in snap_series.items():
        by_ts = {int(pt[0]): pt for pt in pts}
        unique_snap_pairs += len(by_ts)
        snap_ts_all.extend(by_ts.keys())

    comment_ids_raw_count = 0
    comment_ids_unique: set[int] = set()
    comment_story_bundles = 0
    comment_ids_seen_for_stories: dict[str, set[int]] = {}
    comment_times = []
    for p in sorted((legacy_dir / "comments").glob("*.json")) if (legacy_dir / "comments").exists() else []:
        doc = read_json(p, {}) or {}
        for sid_s, bundle in (doc.get("stories") or {}).items():
            comment_story_bundles += 1
            b_seen = comment_ids_seen_for_stories.setdefault(sid_s, set())
            for c in bundle.get("comments", []):
                cid = int(c["id"])
                comment_ids_raw_count += 1
                comment_ids_unique.add(cid)
                b_seen.add(cid)
                if c.get("time"):
                    comment_times.append(int(c["time"]))

    def _iso(ts):
        return utc_date_str(ts) if ts else None

    total_bytes = sum(p.stat().st_size for p in legacy_dir.rglob("*.json")) if legacy_dir.exists() else 0
    files_count = sum(1 for _ in legacy_dir.rglob("*.json")) if legacy_dir.exists() else 0

    return {
        "legacy_dir": str(legacy_dir),
        "files_count": files_count,
        "total_json_bytes": total_bytes,
        "unique_article_ids": sorted(int(k) for k in stories.keys()),
        "article_count": len(stories),
        "snapshot_points_unique": unique_snap_pairs,
        "snapshot_points_raw_entries": snap_raw_entries,
        "snapshot_series_story_count": len(snap_series),
        "snapshot_min_date": _iso(min(snap_ts_all)) if snap_ts_all else None,
        "snapshot_max_date": _iso(max(snap_ts_all)) if snap_ts_all else None,
        "comment_entries_raw_in_bundles": comment_ids_raw_count,
        "unique_comment_ids_count": len(comment_ids_unique),
        "cross_shard_duplicate_comment_entries_removed": comment_ids_raw_count - len(comment_ids_unique),
        "unique_comment_ids": comment_ids_unique,
        "comment_story_bundles_count": comment_story_bundles,
        "comment_min_date": _iso(min(comment_times)) if comment_times else None,
        "comment_max_date": _iso(max(comment_times)) if comment_times else None,
        "daily_stat_files": sorted(p.stem for p in (legacy_dir / "analytics" / "daily").glob("*.json")) if (legacy_dir / "analytics" / "daily").exists() else [],
        "_stories": stories,
        "_snap_series": snap_series,
        "_comment_ids_for_story": comment_ids_seen_for_stories,
    }


def run_migration(legacy_dir: Path, data_store: DataRepoStore, t_now: int) -> dict:
    inv = collect_legacy_inventory(legacy_dir)
    stories: dict[str, dict] = inv["_stories"]
    snap_series: dict[str, list[list[int]]] = inv["_snap_series"]
    policy = data_store.policy

    # 1. Articles basic info into articles/YYYY/MM.json
    article_records = {}
    for sid_s, st in stories.items():
        rec = dict(st)
        rec["latest_score"] = st.get("score", 0)
        rec["latest_descendants"] = st.get("descendants", 0)
        rec["latest_top_kids_count"] = st.get("kids_count", 0)
        rec["in_tracking_pool"] = False
        article_records[sid_s] = rec
    data_store.save_articles(article_records, t_now)

    # 2. Snapshot daily shards (group each (story, ts) point into UTC day shard)
    by_date: dict[str, dict[str, list[list[int]]]] = {}
    for sid_s, pts in snap_series.items():
        by_ts = {int(pt[0]): pt for pt in pts}
        for t_val, pt in sorted(by_ts.items()):
            d_str = utc_date_str(t_val)
            by_date.setdefault(d_str, {}).setdefault(sid_s, []).append(
                [int(pt[0]), int(pt[1]), int(pt[2]), int(pt[3] if len(pt) > 3 and pt[3] is not None else 0)]
            )
    for d_str, series in by_date.items():
        y, m, dd = data_store._date_parts(d_str)
        data_store._put(f"snapshots/{y}/{m}/{dd}.json", {
            "schema_version": DATA_SCHEMA_VERSION,
            "date": d_str,
            "fields": ["collected_at", "score", "descendants", "kids_count"],
            "series": series,
        })

    # 3. Comments deduplicated globally by comment ID -> comments/YYYY/MM/DD.json
    # Group canonical first-seen comment records into the legacy shard date they came from (keeping original date path),
    # with deterministic winner = smallest legacy shard date then smallest owning story ID.
    candidates_by_cid: dict[int, tuple[str, str, dict, int]] = {}
    shard_comment_text: dict[str, dict[str, dict]] = {}
    for p in sorted((Path(legacy_dir) / "comments").glob("*.json")) if (Path(legacy_dir) / "comments").exists() else []:
        doc = read_json(p, {}) or {}
        shard_date = doc.get("date") or p.stem
        for sid_s, bundle in (doc.get("stories") or {}).items():
            for c in bundle.get("comments", []):
                cid = int(c["id"])
                cand = (shard_date, sid_s, c, int(bundle.get("updated_at") or t_now))
                prev = candidates_by_cid.get(cid)
                if prev is None or cand[0] < prev[0] or (cand[0] == prev[0] and int(sid_s) < int(prev[1])):
                    candidates_by_cid[cid] = cand

    grouped_comment_day: dict[str, dict] = {}
    story_fetch_summary: dict[str, dict] = {}
    for cid, (shard_date, owner_sid, c, updated_at) in sorted(candidates_by_cid.items()):
        y, m, d = data_store._date_parts(shard_date)
        rel = f"comments/{y}/{m}/{d}.json"
        if rel not in grouped_comment_day:
            grouped_comment_day[rel] = {
                "schema_version": DATA_SCHEMA_VERSION, "date": shard_date, "fetches": {}, "comments": {}
            }
        rec = {
            "id": int(c["id"]),
            "story_id": int(owner_sid),
            "parent": int(c["parent"]) if c.get("parent") is not None else int(owner_sid),
            "author": c.get("author", ""),
            "text": c.get("text", ""),
            "text_truncated": bool(c.get("text_truncated", False)),
            "time": c.get("time"),
            "depth": int(c.get("depth", 0)),
            "kids": c.get("kids", []),
            "deleted": bool(c.get("deleted", False)),
            "dead": bool(c.get("dead", False)),
            "story_ids": [int(owner_sid)],
            "first_fetched_at": int(updated_at),
            "last_fetched_at": int(updated_at),
        }
        grouped_comment_day[rel]["comments"][str(cid)] = rec

        # Reconstruct per-story membership from original bundle memberships (including secondary story associations)
        for p2_sid, member_ids in inv["_comment_ids_for_story"].items():
            if cid in member_ids:
                sid_int = int(p2_sid)
                lst = rec["story_ids"]
                if sid_int not in lst:
                    lst.append(sid_int)
        rec["story_ids"] = sorted(rec["story_ids"])

    # Build fetches entries from legacy bundles into their respective day shards (even days that ended up with 0 new comments after dedup still get fetch logs)
    for p in sorted((Path(legacy_dir) / "comments").glob("*.json")) if (Path(legacy_dir) / "comments").exists() else []:
        doc = read_json(p, {}) or {}
        shard_date = doc.get("date") or p.stem
        y, m, d = data_store._date_parts(shard_date)
        rel = f"comments/{y}/{m}/{d}.json"
        target_doc = grouped_comment_day.setdefault(rel, {
            "schema_version": DATA_SCHEMA_VERSION, "date": shard_date, "fetches": {}, "comments": {}
        })
        for sid_s, bundle in (doc.get("stories") or {}).items():
            updated_at = int(bundle.get("updated_at") or t_now)
            top_kids = bundle.get("top_kids_order") or []
            descendants = int(bundle.get("story_descendants") or 0)
            stored_for_story = len(inv["_comment_ids_for_story"].get(sid_s, set()))
            status = "no_comments" if descendants == 0 and stored_for_story == 0 else "ok"
            ratio = round(stored_for_story / descendants, 4) if descendants > 0 else (0.0 if status == "no_comments" else None)
            fetch_rec = {
                "fetched_at": updated_at,
                "status": status,
                "story_descendants": descendants,
                "top_kids": top_kids,
                "new_stored_this_fetch": sum(1 for cid in inv["_comment_ids_for_story"].get(sid_s, set()) if cid in target_doc["comments"] and target_doc["comments"][cid]["first_fetched_at"] == updated_at),
                "stored_for_story_total": stored_for_story,
                "coverage_ratio": ratio,
                "truncated": bool(bundle.get("truncated", False)),
                "budget_exhausted": bool(bundle.get("budget_exhausted", False)),
                "failed_count": 0,
                "priority_reason": "历史数据迁移",
            }
            arr = target_doc["fetches"].get(sid_s, [])
            arr.append(fetch_rec)
            target_doc["fetches"][sid_s] = arr
            story_fetch_summary[sid_s] = {
                "latest_fetched_at": updated_at,
                "status": status,
                "story_descendants": descendants,
                "stored_total": stored_for_story,
                "coverage_ratio": ratio,
                "truncated": bool(bundle.get("truncated", False)),
                "top_kids": top_kids,
            }

    for rel, cdoc in grouped_comment_day.items():
        # Only write if comments or fetches exist
        if cdoc["comments"] or cdoc["fetches"]:
            data_store._put(rel, cdoc)
            shard_date = cdoc["date"]
            y, m, d = data_store._date_parts(shard_date)
            cs_rel = f"comment-stats/{y}/{m}/{d}.json"
            cs_doc = read_json(data_store._abs(cs_rel), None) or {
                "schema_version": DATA_SCHEMA_VERSION, "date": shard_date, "stories": {}
            }
            for sid_s in cdoc["fetches"].keys():
                latest = cdoc["fetches"][sid_s][-1]
                cs_doc["stories"][sid_s] = {
                    "latest_fetched_at": latest["fetched_at"],
                    "status": latest["status"],
                    "story_descendants": latest["story_descendants"],
                    "stored_total": latest["stored_for_story_total"],
                    "coverage_ratio": latest["coverage_ratio"],
                    "truncated": latest["truncated"],
                    "top_kids": latest["top_kids"],
                }
            data_store._put(cs_rel, cs_doc)

    # 4. Daily stats long-term archive
    daily_docs = {}
    for fname in inv["daily_stat_files"]:
        ddoc = read_json(Path(legacy_dir) / "analytics" / "daily" / f"{fname}.json", None)
        if ddoc:
            daily_docs[ddoc["date"]] = ddoc
    if daily_docs:
        data_store.save_daily_stats(daily_docs)

    # 5. Migrate latest analytics rankings into daily ranking archive + latest article history entries with metrics
    latest_analytics = read_json(Path(legacy_dir) / "analytics" / "latest.json", {}) or {}
    metrics_by_id = {}
    for e in latest_analytics.get("all_active_entries") or []:
        metrics_by_id[str(e["id"])] = e
    date_str = utc_date_str(t_now)
    if latest_analytics.get("boards"):
        data_store.save_daily_ranking(date_str, latest_analytics["boards"], t_now)

    # Also update each article's latest score/descendants from snapshots last point
    all_articles = data_store.load_all_articles()
    last_metrics_update: dict[str, dict] = {}
    for sid_s, pts in snap_series.items():
        if not pts or sid_s not in all_articles:
            continue
        srt = sorted(pts, key=lambda p: int(p[0]))
        last = srt[-1]
        st = all_articles[sid_s]
        st["latest_score"] = int(last[1])
        st["latest_descendants"] = int(last[2])
        st["latest_top_kids_count"] = int(last[3] if len(last) > 3 else 0)
        last_metrics_update[sid_s] = st
    data_store.save_articles(last_metrics_update, t_now)

    data_store.upsert_article_histories(None, t_now, metrics_by_id=metrics_by_id, comment_summary_map=story_fetch_summary, full_rebuild=True)

    manifest = data_store.update_manifest(updated_by="initial_migration", extra={
        "migration": {
            "migrated_at": int(t_now),
            "source": str(legacy_dir),
            "schema_version_from": 1,
            "schema_version_to": DATA_SCHEMA_VERSION,
        }
    })

    public_inv = {k: v for k, v in inv.items() if not k.startswith("_")}
    return {"pre_migration_inventory": public_inv, "manifest_counts": manifest["counts"], "date_ranges": manifest["date_ranges"]}


def verify_migration(legacy_dir: Path, data_store: DataRepoStore) -> dict:
    inv = collect_legacy_inventory(legacy_dir)
    articles_new = data_store.load_all_articles()
    article_ids_new = sorted(int(k) for k in articles_new.keys())
    snap_new = data_store.load_all_snapshot_series()

    # Load all comment IDs from v2 shards
    comments_new_count = 0
    comment_ids_new: set[int] = set()
    for p in data_store._all_comment_files():
        doc = read_json(p, {}) or {}
        for cid_s in (doc.get("comments") or {}).keys():
            comment_ids_new.add(int(cid_s))
            comments_new_count += 1

    ts_new_all = [int(pt[0]) for pts in snap_new.values() for pt in pts]
    utc_day = lambda ts: utc_date_str(ts) if ts else None

    snap_range_new = (utc_day(min(ts_new_all)), utc_day(max(ts_new_all))) if ts_new_all else (None, None)
    manifest_check = data_store.verify_manifest()

    checks = {
        "article_id_sets_equal": article_ids_new == inv["unique_article_ids"],
        "article_count_equal": len(article_ids_new) == inv["article_count"],
        "snapshot_story_id_sets_equal": sorted(int(k) for k in snap_new.keys()) == sorted(int(k) for k in inv["_snap_series"].keys()),
        "snapshot_point_count_equal": sum(len(v) for v in snap_new.values()) == inv["snapshot_points_unique"],
        "snapshot_ranges_equal": snap_range_new == (inv["snapshot_min_date"], inv["snapshot_max_date"]),
        "comment_ids_exact_set_equal": comment_ids_new == inv["unique_comment_ids"],
        "comment_unique_id_count_equal": len(comment_ids_new) == inv["unique_comment_ids_count"],
        "comment_storage_no_duplicate_ids": comments_new_count == len(comment_ids_new),
        "manifest_consistent": manifest_check["ok"],
        "articles_zero_duplicates_in_shards": len(article_ids_new) == len(set(article_ids_new)),
    }
    details = {
        "pre": inv["pre_migration_inventory"] if "pre_migration_inventory" in inv else {
            "article_count": inv["article_count"],
            "snapshot_points_unique": inv["snapshot_points_unique"],
            "comment_entries_raw_in_bundles": inv["comment_entries_raw_in_bundles"],
            "unique_comment_ids_count": inv["unique_comment_ids_count"],
            "cross_shard_duplicate_comment_entries_removed": inv["cross_shard_duplicate_comment_entries_removed"],
            "snapshot_min_date": inv["snapshot_min_date"], "snapshot_max_date": inv["snapshot_max_date"],
            "total_json_bytes": inv["total_json_bytes"], "files_count": inv["files_count"],
        },
        "post": {
            "article_count": len(article_ids_new),
            "snapshot_points_unique": sum(len(v) for v in snap_new.values()),
            "unique_comment_ids_count": len(comment_ids_new),
            "comment_storage_records": comments_new_count,
            "snapshot_min_date": snap_range_new[0], "snapshot_max_date": snap_range_new[1],
        },
        "checks": checks,
        "manifest_check": manifest_check,
    }
    details["all_passed"] = all(checks.values())
    return details
