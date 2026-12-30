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

    # Measure per-day incremental storage (daily files written per date)
    for sub in ("snapshots", "comments", "daily", "rankings"):
        subdir = root / sub
        if not subdir.exists():
            continue
        for p in subdir.rglob("*.json"):
            date_bytes[p.stem] = date_bytes.get(p.stem, 0) + p.stat().st_size
            date_counts[p.stem] = date_counts.get(p.stem, 0) + 1

    daily_new_bytes_samples = []
    for d_str in sorted(date_bytes.keys()):
        if len(d_str) == 10 and d_str.count("-") == 2:
            daily_new_bytes_samples.append((d_str, date_bytes[d_str], date_counts[d_str]))
    # Exclude today if today is partial? Keep all observed days and report sample dates explicitly for honesty.
    avg_daily_bytes = sum(x[1] for x in daily_new_bytes_samples) / len(daily_new_bytes_samples) if daily_new_bytes_samples else 0
    avg_daily_files = sum(x[2] for x in daily_new_bytes_samples) / len(daily_new_bytes_samples) if daily_new_bytes_samples else 0

    # Raw comment / snapshot daily ingest rate (more accurate for git cumulative object growth than total folder size)
    raw_daily_ingest_bytes = 0
    raw_days = set()
    for sub in ("snapshots", "comments"):
        subdir = root / sub
        if subdir.exists():
            for p in subdir.rglob("*.json"):
                raw_days.add(p.stem)
                raw_daily_ingest_bytes += p.stat().st_size
    avg_raw_ingest_bytes_per_day = raw_daily_ingest_bytes / max(len(raw_days), 1)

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
        horizons[f"{months}m"] = {
            "days": days,
            "data_working_files_bytes_est": int(data_files_bytes + avg_daily_bytes * days * 0.5),
            "note": "工作区受 30 天评论与 180 天快照滚动上限约束，长期趋于稳态而非线性无限增长",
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
            "sample_days": [x[0] for x in daily_new_bytes_samples],
            "daily_bytes_per_day_sample": [{"date": d, "bytes": b, "files": c} for d, b, c in daily_new_bytes_samples],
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
