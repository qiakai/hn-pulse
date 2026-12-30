import logging
import time
from pathlib import Path

from .config import load_data_policy
from .data_repo import DataRepoStore
from .storage import read_json, shift_date_str, utc_date_str

logger = logging.getLogger(__name__)


def build_cleanup_plan(data_store: DataRepoStore, ref_ts: int | None = None, main_data_dir: Path | None = None) -> dict:
    policy = data_store.policy
    now = int(ref_ts if ref_ts is not None else time.time())

    comment_keep_days = policy["comments"]["retention_days"]
    snap_keep_days = policy["snapshots"]["retention_days"]
    rank_keep_days = policy["rankings"]["daily_data_repo_retention_days"]

    comment_cutoff_date = shift_date_str(utc_date_str(now), -comment_keep_days)
    snap_cutoff_date = shift_date_str(utc_date_str(now), -snap_keep_days)
    rank_cutoff_date = shift_date_str(utc_date_str(now), -rank_keep_days)
    snap_min_ts = now - snap_keep_days * 86400

    to_delete: list[dict] = []

    def _consider(rel: str, rule: str, cutoff_date: str):
        p = data_store._abs(rel)
        if not p.exists():
            return
        # Shard layout is comments/YYYY/MM/DD.json (or snapshots, rankings/daily/YYYY/MM/DD.json)
        # Reconstruct full YYYY-MM-DD from parent directories, never just p.stem (which is 'DD')
        raw_parts = rel.split("/")
        year_idx = next((i for i, seg in enumerate(raw_parts) if seg.isdigit() and len(seg) == 4), None)
        if year_idx is None or year_idx + 2 >= len(raw_parts):
            return
        date_parts = raw_parts[year_idx:year_idx + 3]
        stem_date = f"{date_parts[0]}-{date_parts[1]}-{date_parts[2].split('.')[0]}"
        if len(stem_date) == 10 and stem_date < cutoff_date:
            doc = read_json(p, {}) or {}
            recs = data_store._count_records_in_file(rel, doc)
            to_delete.append({
                "path": rel,
                "bytes": p.stat().st_size,
                "records": recs,
                "date": stem_date,
                "rule": rule,
                "cutoff_date_inclusive": cutoff_date,
            })

    # 1. Raw comment shards older than retention (strictly older than cutoff date: date < cutoff)
    c_base = data_store._abs("comments")
    if c_base.exists():
        for p in sorted(c_base.rglob("*.json")):
            _consider(data_store._rel(p), f"comments_older_than_{comment_keep_days}d", comment_cutoff_date)

    # 2. Snapshot daily shards older than retention
    s_base = data_store._abs("snapshots")
    if s_base.exists():
        for p in sorted(s_base.rglob("*.json")):
            _consider(data_store._rel(p), f"snapshots_older_than_{snap_keep_days}d", snap_cutoff_date)

    # 3. Daily rankings older than retention
    r_base = data_store._abs("rankings/daily")
    if r_base.exists():
        for p in sorted(r_base.rglob("*.json")):
            _consider(data_store._rel(p), f"daily_rankings_older_than_{rank_keep_days}d", rank_cutoff_date)

    # Protected types explicitly never deleted: daily/, articles/, comment-stats/
    protected_present = {
        "daily_files_protected": len(list(data_store._abs("daily").rglob("*.json"))) if data_store._abs("daily").exists() else 0,
        "articles_files_protected": len(list(data_store._abs("articles").rglob("*.json"))) if data_store._abs("articles").exists() else 0,
        "comment_stats_files_protected": len(list(data_store._abs("comment-stats").rglob("*.json"))) if data_store._abs("comment-stats").exists() else 0,
    }

    # Main repo recent temporary files retention (default 7 days)
    main_to_delete = []
    main_recent_days = policy["snapshots"]["main_repo_recent_days"]
    main_cutoff = shift_date_str(utc_date_str(now), -main_recent_days)
    if main_data_dir is not None and Path(main_data_dir).exists():
        recent_root = Path(main_data_dir) / "recent"
        if recent_root.exists():
            for p in sorted(recent_root.rglob("*.json")):
                if p.stem < main_cutoff:
                    main_to_delete.append({
                        "path": str(p.relative_to(Path(main_data_dir))),
                        "bytes": p.stat().st_size,
                        "date": p.stem,
                        "rule": f"main_recent_older_than_{main_recent_days}d",
                    })

    return {
        "generated_at": now,
        "dry_run": True,
        "rules": {
            "comments_raw_retention_days": comment_keep_days,
            "snapshots_retention_days": snap_keep_days,
            "daily_rankings_retention_days": rank_keep_days,
            "main_recent_retention_days": main_recent_days,
            "daily_stats_retention": "long_term (never deleted)",
            "articles_index_retention": "long_term (never deleted)",
        },
        "cutoffs_exclusive_start_date": {
            "comments_date_ge_keep": comment_cutoff_date,
            "snapshots_date_ge_keep": snap_cutoff_date,
            "rankings_date_ge_keep": rank_cutoff_date,
            "main_recent_date_ge_keep": main_cutoff,
        },
        "to_delete_files_count": len(to_delete),
        "to_delete_bytes": sum(x["bytes"] for x in to_delete),
        "to_delete_records": sum(x["records"] for x in to_delete),
        "files": to_delete,
        "main_recent_to_delete_files_count": len(main_to_delete),
        "main_recent_to_delete_bytes": sum(x["bytes"] for x in main_to_delete),
        "main_recent_files": main_to_delete,
        "protected_present": protected_present,
        "_snap_min_ts": int(snap_min_ts),
    }


def execute_cleanup(data_store: DataRepoStore, ref_ts: int | None = None, main_data_dir: Path | None = None, dry_run: bool = False) -> dict:
    plan = build_cleanup_plan(data_store, ref_ts=ref_ts, main_data_dir=main_data_dir)
    public_plan = {k: v for k, v in plan.items() if not k.startswith("_")}

    if dry_run:
        logger.info("cleanup dry-run plan: %d files, %d bytes", plan["to_delete_files_count"], plan["to_delete_bytes"])
        return {"plan": public_plan, "executed": False, "post": None}

    deleted_paths = []
    for item in plan["files"]:
        p = data_store._abs(item["path"])
        if p.exists():
            p.unlink()
            deleted_paths.append(item["path"])
    # Clean empty parent date directories (leaf YYYY and MM dirs only if empty)
    for sub in ("comments", "snapshots", "rankings/daily"):
        base = data_store._abs(sub)
        if base.exists():
            for p in sorted(base.rglob("*"), reverse=True):
                if p.is_dir() and p != base and not any(p.iterdir()):
                    p.rmdir()

    if main_data_dir is not None:
        for item in plan["main_recent_files"]:
            p = Path(main_data_dir) / item["path"]
            if p.exists():
                p.unlink()

    prune_res = data_store.prune_article_history_series_before(plan["_snap_min_ts"])
    # Remove article-history rollups that have zero points and are NOT kept for metadata? Keep rollup for article metadata/history index continuity.

    # Update article-index comment_dates implicitly via manifest rebuild (it scans existing comment shards)
    data_store.update_manifest(updated_by="cleanup")
    verify = data_store.verify_manifest()

    # Post verification: protected file counts unchanged
    protected_after = {
        "daily_files_protected": len(list(data_store._abs("daily").rglob("*.json"))) if data_store._abs("daily").exists() else 0,
        "articles_files_protected": len(list(data_store._abs("articles").rglob("*.json"))) if data_store._abs("articles").exists() else 0,
        "comment_stats_files_protected": len(list(data_store._abs("comment-stats").rglob("*.json"))) if data_store._abs("comment-stats").exists() else 0,
    }
    protected_ok = protected_after == plan["protected_present"]
    if not protected_ok:
        raise RuntimeError(f"Protected files changed during cleanup! before={plan['protected_present']} after={protected_after}")

    post = {
        "deleted_files_count": len(deleted_paths),
        "deleted_bytes": plan["to_delete_bytes"],
        "main_recent_deleted_files_count": plan["main_recent_to_delete_files_count"],
        "article_history_series_trimmed_points": prune_res["points_removed"],
        "remaining_data_files_count": verify["actual_files"],
        "remaining_indexed_files_count": verify["indexed_files"],
        "manifest_ok": verify["ok"],
        "manifest_issues": verify["issues"],
        "protected_files_intact": protected_ok,
    }

    if not verify["ok"]:
        raise RuntimeError(f"Manifest verification failed after cleanup: {verify['issues']}")

    # Persist plan + post report (without internal helper fields)
    report_doc = {"schema_version": 1, "plan": public_plan, "executed": True, "post": post}
    data_store._put("reports/cleanup-latest.json", report_doc)
    data_store.update_manifest(updated_by="cleanup_report")
    return {"plan": public_plan, "executed": True, "post": post}
