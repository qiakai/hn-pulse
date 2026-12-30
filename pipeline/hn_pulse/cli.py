import argparse
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

from .analytics import export_public_data, run_analytics
from .categories import CategoryMatcher
from .cleanup import execute_cleanup
from .collector import collect_stories
from .config import ROOT, load_collector_config, load_data_policy, require_data_repo_token, resolve_data_repo_dir
from .data_repo import DataRepoStore
from .migrate import run_migration, verify_migration
from .resources import write_resource_reports
from .storage import Store, atomic_write_json, read_json

logger = logging.getLogger(__name__)


def _date_str_to_ts(date_str: str) -> int:
    from datetime import datetime, timezone
    return int(datetime.fromisoformat(date_str + "T12:00:00").replace(tzinfo=timezone.utc).timestamp())


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="hn-pulse", description="HN Pulse data pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="hourly snapshot + bounded incremental comments into data repo")
    p_collect.add_argument("--data-repo-dir", default=None)
    p_collect.add_argument("--min-snapshot-interval", type=int, default=None)
    p_collect.add_argument("--skip-comments", action="store_true")
    p_collect.add_argument("--online-algolia", action="store_true")

    p_daily = sub.add_parser("daily", help="daily stats + daily rankings + Draw + Algolia into data repo")
    p_daily.add_argument("--data-repo-dir", default=None)
    p_daily.add_argument("--min-snapshot-interval", type=int, default=None)

    sub.add_parser("export-only", help="offline copy committed main data/latest into public/data (no network)")
    p_analyze = sub.add_parser("analyze", help="offline recompute analytics from data repo into main data/latest")
    p_analyze.add_argument("--data-repo-dir", default=None)

    p_draw = sub.add_parser("draw", help="offline analytics + regenerate Draw SVG charts into data/latest/draw")
    p_draw.add_argument("--data-repo-dir", default=None)

    p_mig = sub.add_parser("migrate", help="migrate legacy main repo data/ into data repo layout and verify")
    p_mig.add_argument("--legacy-data-dir", default=str(ROOT / "data"))
    p_mig.add_argument("--data-repo-dir", default=None)

    p_clean = sub.add_parser("cleanup", help="lifecycle cleanup with pre-plan and post verification")
    p_clean.add_argument("--data-repo-dir", default=None)
    p_clean.add_argument("--dry-run", action="store_true")
    p_clean.add_argument("--ref-date", default=None, help="YYYY-MM-DD override reference date (for dry-run plan testing)")

    p_res = sub.add_parser("resources", help="compute and write resource size & git history report")
    p_res.add_argument("--data-repo-dir", default=None)

    p_head = sub.add_parser("record-data-repo-head", help="record data repo HEAD commit sha into main repo data/meta/data-repo.json")
    p_head.add_argument("--data-repo-dir", default=None)

    sub.add_parser("check-auth", help="verify required data repo token environment variable is present")

    args = parser.parse_args(argv)
    cfg = load_collector_config()
    policy = load_data_policy()
    matcher = CategoryMatcher()
    main_store = Store()

    if args.command == "check-auth":
        require_data_repo_token(required=True)
        print(f"{policy['data_repo']['env_token_name']} is present (value not printed).")
        return 0

    if args.command == "export-only":
        res = export_public_data(main_store)
        print(json.dumps(res, ensure_ascii=False))
        return 0

    if args.command in ("collect", "daily", "analyze", "draw", "migrate", "cleanup", "resources", "record-data-repo-head"):
        data_dir = resolve_data_repo_dir(getattr(args, "data_repo_dir", None))
        data_store = DataRepoStore(data_dir, policy)

    if args.command == "collect":
        collect_stories(
            mode="hourly", store=main_store, data_store=data_store, policy=policy,
            min_snapshot_interval_sec=args.min_snapshot_interval, enable_comments=not args.skip_comments,
        )
        run_analytics(main_store, cfg, matcher, online_algolia=args.online_algolia, write_draw=False, data_store=data_store, policy=policy, mode="hourly")
    elif args.command == "daily":
        collect_stories(
            mode="daily", store=main_store, data_store=data_store, policy=policy,
            min_snapshot_interval_sec=args.min_snapshot_interval, enable_comments=True,
        )
        run_analytics(main_store, cfg, matcher, online_algolia=True, write_draw=True, data_store=data_store, policy=policy, mode="daily")
        write_resource_reports(data_store, ROOT)
    elif args.command == "analyze":
        run_analytics(main_store, cfg, matcher, online_algolia=False, write_draw=False, data_store=data_store, policy=policy, mode="analyze")
    elif args.command == "draw":
        run_analytics(main_store, cfg, matcher, online_algolia=False, write_draw=True, data_store=data_store, policy=policy, mode="draw")
    elif args.command == "migrate":
        run_migration(Path(args.legacy_data_dir), data_store, int(time.time()))
        res = verify_migration(Path(args.legacy_data_dir), data_store)
        print(json.dumps({k: v for k, v in res.items() if k != "checks"}, ensure_ascii=False, indent=2))
        print("checks:", json.dumps(res["checks"], indent=2))
        if not res["all_passed"]:
            return 2
    elif args.command == "cleanup":
        ref_ts = _date_str_to_ts(args.ref_date) if args.ref_date else None
        res = execute_cleanup(data_store, ref_ts=ref_ts, main_data_dir=main_store.data_dir, dry_run=args.dry_run)
        print(json.dumps({"dry_run": args.dry_run, "executed": res["executed"], "plan_summary": {
            "files_to_delete": res["plan"]["to_delete_files_count"],
            "bytes_to_delete": res["plan"]["to_delete_bytes"],
            "main_recent_files_to_delete": res["plan"]["main_recent_to_delete_files_count"],
            "rules": res["plan"]["rules"],
        }, "post": res["post"]}, ensure_ascii=False, indent=2))
        if not args.dry_run:
            atomic_write_json(main_store.meta_dir / "cleanup-latest.json", res, pretty=False)
            write_resource_reports(data_store, ROOT)
            data_store.update_manifest(updated_by="cleanup")
    elif args.command == "resources":
        rep = write_resource_reports(data_store, ROOT)
        print(json.dumps({"main_mb": rep["main_repo"]["working_tree_mb"], "data_files_mb": rep["data_repo"]["data_files_mb"], "warnings": rep["warnings"]}, ensure_ascii=False))
    elif args.command == "record-data-repo-head":
        proc = subprocess.run(["git", "-C", str(data_dir), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        sha = proc.stdout.strip()
        meta_p = main_store.meta_dir / "data-repo.json"
        meta_doc = read_json(meta_p, {}) or {}
        meta_doc["data_repo_commit_sha"] = sha
        meta_doc["data_repo_commit_recorded_at"] = int(time.time())
        meta_doc["date_ranges"] = (read_json(data_store._abs("manifest/index.json"), {}) or {}).get("date_ranges") or meta_doc.get("date_ranges")
        atomic_write_json(meta_p, meta_doc)
        print(f"recorded data repo head {sha}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
