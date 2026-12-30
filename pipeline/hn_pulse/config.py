import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"


def load_json_file(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_collector_config() -> dict:
    cfg = load_json_file(CONFIG_DIR / "collector.json")
    required = [
        "api_base", "user_agent", "request_timeout_sec", "max_retries",
        "max_workers", "hourly_limits", "daily_limits",
    ]
    for key in required:
        if key not in cfg:
            raise ValueError(f"collector.json missing required key: {key}")
    if cfg["max_workers"] < 1 or cfg["request_timeout_sec"] <= 0:
        raise ValueError("invalid worker or timeout configuration")
    return cfg


def load_data_policy() -> dict:
    p = load_json_file(CONFIG_DIR / "data-policy.json")
    if p.get("schema_version") != 1:
        raise ValueError("data-policy.json unsupported schema_version")
    pool_max = p["tracking_pool"]["max_size"]
    if pool_max < 1:
        raise ValueError("tracking_pool.max_size must be >= 1")
    for key in ("retention_days", "min_interval_sec", "main_repo_recent_days"):
        if key not in p["snapshots"]:
            raise ValueError(f"snapshots.{key} missing in data-policy.json")
    for key in ("retention_days", "max_per_story", "max_depth", "story_time_budget_sec", "max_stories_hourly", "max_stories_daily"):
        if key not in p["comments"]:
            raise ValueError(f"comments.{key} missing in data-policy.json")
    return p


def resolve_data_repo_dir(explicit: str | None = None) -> Path:
    import os
    val = explicit or os.environ.get("HN_DATA_REPO_DIR")
    if val:
        return Path(val).resolve()
    default = ROOT / ".data-repo"
    if default.exists():
        return default.resolve()
    raise ValueError("Data repository directory not specified. Pass --data-repo-dir or set HN_DATA_REPO_DIR (in Actions set secret HN_DATA_REPO_TOKEN).")


def require_data_repo_token(env: dict | None = None, required: bool = True) -> str | None:
    import os
    source = os.environ if env is None else env
    policy = load_data_policy()
    key = policy["data_repo"]["env_token_name"]
    token = source.get(key, "")
    if not token and required:
        raise RuntimeError(
            f"Missing required credential environment variable {key}. "
            f"Configure GitHub Secret '{policy['data_repo']['token_secret_name']}' on the main repository. "
            "For local runs without token, pass a local writable data repo path via --data-repo-dir or HN_DATA_REPO_DIR."
        )
    return token or None


def load_category_config() -> dict:
    cfg = load_json_file(CONFIG_DIR / "categories.json")
    if "categories" not in cfg or "other" not in cfg:
        raise ValueError("categories.json missing categories or other")
    ids = [c["id"] for c in cfg["categories"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate category id in categories.json")
    return cfg
