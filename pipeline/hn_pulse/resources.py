import logging
import subprocess
import time
from pathlib import Path

from .data_repo import DataRepoStore
from .storage import atomic_write_json

logger = logging.getLogger(__name__)

MB = 1024 * 1024


def _dir_bytes(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    total = 0
    count = 0
    for p in path.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
            count += 1
    return total, count


def _git_stats(repo_dir: Path) -> dict:
    repo_dir = Path(repo_dir)
    git_dir = repo_dir / ".git"
    out = {
        "git_dir_bytes": _dir_bytes(git_dir)[0],
        "loose_objects_bytes": 0,
        "pack_objects_bytes": 0,
        "pack_count": 0,
        "in_pack_count": 0,
        "history_objects_bytes_estimate": 0,
    }
    if not git_dir.exists():
        return out
    try:
        proc = subprocess.run(["git", "-C", str(repo_dir), "count-objects", "-v"], capture_output=True, text=True, timeout=20)
        if proc.returncode == 0:
            kv = {}
            for line in proc.stdout.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    kv[k.strip()] = v.strip()
            out["loose_objects_bytes"] = int(kv.get("size", 0) or 0) * 1024
            out["pack_objects_bytes"] = int(kv.get("size-pack", 0) or 0) * 1024
            out["pack_count"] = int(kv.get("packs", 0) or 0)
            out["in_pack_count"] = int(kv.get("in-pack", 0) or 0)
            out["history_objects_bytes_estimate"] = out["loose_objects_bytes"] + out["pack_objects_bytes"]
    except Exception as e:
        logger.warning("git count-objects failed for %s: %s", repo_dir, e)
    return out


def build_resource_report(data_store: DataRepoStore, main_repo_dir: Path, github_repo_sizes_kb: dict | None = None) -> dict:
    policy = data_store.policy
    root = data_store.root
    data_working_bytes = _dir_bytes(root / ".git")[0]
    data_total_git_dir_bytes = data_working_bytes
    data_files_bytes = 0
    type_bytes = {}
    type_files = {}
    date_bytes: dict[str, int] = {}
    date_counts: dict[str, int] = {}

    for sub in ("articles", "snapshots", "article-history", "comments", "comment-stats", "daily", "rankings", "manifest", "reports"):
        subdir = root / sub
        b, n = _dir_bytes(subdir)
        type_bytes[sub] = b
        type_files[sub] = n
        data_files_bytes += b

    # Measure per-day snapshot and comment raw shard sizes keyed by full YYYY-MM-DD derived from YYYY/MM/DD path
    snap_day_bytes: dict[str, int] = {}
    snap_day_counts: dict[str, int] = {}
    comm_day_bytes: dict[str, int] = {}

    def _day_key(p: Path) -> str | None:
        y, m, dd = p.parent.parent.name, p.parent.name, p.stem
        if len(y) == 4 and len(m) == 2 and len(dd) == 2 and y.isdigit() and m.isdigit() and dd.isdigit():
            return f"{y}-{m}-{dd}"
        return None

    for sub in ("snapshots", "comments"):
        subdir = root / sub
        if not subdir.exists():
            continue
        for p in subdir.rglob("*.json"):
            dk = _day_key(p)
            if not dk:
                continue
            if sub == "snapshots":
                snap_day_bytes[dk] = snap_day_bytes.get(dk, 0) + p.stat().st_size
                snap_day_counts[dk] = snap_day_counts.get(dk, 0) + 1
            else:
                comm_day_bytes[dk] = comm_day_bytes.get(dk, 0) + p.stat().st_size

    # Daily ingest rate denominator: actual collection days (days with snapshot shards).
    # Migrated legacy comment shards carry story-creation dates (pre-migration backfill) and are listed separately.
    active_days = sorted(snap_day_bytes.keys())
    legacy_backfill_dates = sorted(d for d in comm_day_bytes.keys() if d not in snap_day_bytes)
    n_days = max(len(active_days), 1)
    avg_snap_bytes_per_day = sum(snap_day_bytes.values()) / n_days
    avg_comm_bytes_per_day = sum(comm_day_bytes.get(d, 0) for d in active_days) / n_days
    avg_raw_ingest_bytes_per_day = avg_snap_bytes_per_day + avg_comm_bytes_per_day

    # Steady-state working tree model: long-term small metadata grows linearly; comments cap at 30d, snapshots at 180d.
    current_long_term_small = type_bytes.get("articles", 0) + type_bytes.get("daily", 0) + type_bytes.get("comment-stats", 0) + type_bytes.get("manifest", 0)
    current_rollup_bytes = type_bytes.get("article-history", 0)
    daily_long_term_est = max(current_long_term_small * 0.2, 20000)  # conservative daily metadata+index growth floor

    # Main repo metrics (exclude .data-repo which is gitignored child checkout)
    main_repo_dir = Path(main_repo_dir)
    main_data_dir = main_repo_dir / "data"
    main_data_bytes, main_data_files = _dir_bytes(main_data_dir)
    main_working_git = _dir_bytes(main_repo_dir / ".git")[0]
    # Approximate main repo tracked working tree size = all files except .git and ignored dirs (.data-repo, node_modules, dist, public/data)
    ignored_names = {".git", "node_modules", "dist", ".data-repo", "__pycache__"}
    main_working_bytes = 0
    for p in main_repo_dir.rglob("*"):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(main_repo_dir).parts
        if rel_parts and rel_parts[0] in ignored_names:
            continue
        main_working_bytes += p.stat().st_size

    git_data = _git_stats(root)
    git_main = _git_stats(main_repo_dir)

    warn = policy["resource_warnings"]
    main_mb = main_working_bytes / MB
    data_mb = data_files_bytes / MB
    data_git_hist_mb = git_data["history_objects_bytes_estimate"] / MB
    data_git_dir_mb = data_total_git_dir_bytes / MB
    warnings = []
    if main_mb > warn["main_repo_warn_mb"]:
        warnings.append(f"主仓库工作区体积 {main_mb:.1f} MB 超过内部预警阈值 {warn['main_repo_warn_mb']} MB")
    if data_mb > warn["data_repo_warn_mb"]:
        warnings.append(f"数据仓库数据文件体积 {data_mb:.1f} MB 超过内部预警阈值 {warn['data_repo_warn_mb']} MB")
    if data_git_hist_mb > warn["data_repo_evaluate_mb"] or data_git_dir_mb > warn["data_repo_evaluate_mb"]:
        warnings.append(f"数据仓库 Git 历史/目录体积超过 {warn['data_repo_evaluate_mb']} MB，需要评估归档方案（不自动重写历史）")

    horizons = {}
    for months in policy["growth_projection"]["horizons_months"]:
        days = months * 30
        steady_working = (
            current_rollup_bytes * (1 + min(days, 180) / 180.0)
            + daily_long_term_est * days
            + avg_comm_bytes_per_day * min(days, int(policy["comments"]["retention_days"]))
            + avg_snap_bytes_per_day * min(days, int(policy["snapshots"]["retention_days"]))
        )
        horizons[f"{months}m"] = {
            "days": days,
            "data_working_steady_state_bytes_est": int(steady_working),
            "data_working_uncleaned_upper_bound_bytes_est": int(data_files_bytes + avg_raw_ingest_bytes_per_day * days),
            "note": "工作区按评论 30 天、快照 180 天滚动上限建模为趋稳态；上限模型为不清理时的线性上界",
            "git_history_objects_bytes_est": int(git_data["history_objects_bytes_estimate"] + avg_raw_ingest_bytes_per_day * days),
        }

    return {
        "schema_version": 1,
        "generated_at": int(time.time()),
        "thresholds_note": "项目内部预警阈值，非 GitHub 官方限制",
        "thresholds": warn,
        "main_repo": {
            "working_tree_bytes_excluding_git_artifacts": main_working_bytes,
            "working_tree_mb": round(main_mb, 2),
            "data_dir_bytes": main_data_bytes,
            "data_dir_files": main_data_files,
            "data_dir_mb": round(main_data_bytes / MB, 2),
            "git_dir_total_bytes": main_working_git,
            "git_objects_bytes_estimate": git_main["history_objects_bytes_estimate"],
            "git_pack_bytes": git_main["pack_objects_bytes"],
            "git_pack_count": git_main["pack_count"],
            "github_reported_size_kb": (github_repo_sizes_kb or {}).get("hn-pulse"),
        },
        "data_repo": {
            "data_files_bytes": data_files_bytes,
            "data_files_mb": round(data_mb, 2),
            "type_bytes": type_bytes,
            "type_files": type_files,
            "comments_raw_mb": round(type_bytes.get("comments", 0) / MB, 3),
            "snapshots_raw_mb": round(type_bytes.get("snapshots", 0) / MB, 3),
            "git_dir_total_bytes": data_total_git_dir_bytes,
            "git_objects_bytes_estimate": git_data["history_objects_bytes_estimate"],
            "git_pack_bytes": git_data["pack_objects_bytes"],
            "git_pack_count": git_data["pack_count"],
            "github_reported_size_kb": (github_repo_sizes_kb or {}).get("hn-pulse-data"),
        },
        "growth_observed": {
            "sample_days": active_days,
            "legacy_backfill_comment_dates_not_used_in_daily_rate": legacy_backfill_dates,
            "sample_note": "日均增量速率只按有快照分片的真实采集日计算；迁移回填的旧日期评论分片不计入每日新增速率",
            "snapshot_daily_bytes": snap_day_bytes,
            "comment_daily_bytes": comm_day_bytes,
            "avg_daily_snapshot_bytes": round(avg_snap_bytes_per_day, 1),
            "avg_daily_comment_bytes": round(avg_comm_bytes_per_day, 1),
            "avg_daily_snapshot_and_comment_ingest_bytes": round(avg_raw_ingest_bytes_per_day, 1),
            "projections": horizons,
        },
        "warnings": warnings,
    }


def write_resource_reports(data_store: DataRepoStore, main_repo_dir: Path, github_repo_sizes_kb: dict | None = None) -> dict:
    report = build_resource_report(data_store, main_repo_dir, github_repo_sizes_kb)
    data_store._put("reports/resource-latest.json", report)
    atomic_write_json(Path(main_repo_dir) / "data" / "meta" / "resource-report.json", report)
    return report
