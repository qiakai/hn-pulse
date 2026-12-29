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
        "min_snapshot_interval_sec", "max_comments_per_story", "max_comment_depth",
    ]
    for key in required:
        if key not in cfg:
            raise ValueError(f"collector.json missing required key: {key}")
    if cfg["max_workers"] < 1 or cfg["request_timeout_sec"] <= 0:
        raise ValueError("invalid worker or timeout configuration")
    return cfg


def load_category_config() -> dict:
    cfg = load_json_file(CONFIG_DIR / "categories.json")
    if "categories" not in cfg or "other" not in cfg:
        raise ValueError("categories.json missing categories or other")
    ids = [c["id"] for c in cfg["categories"]]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate category id in categories.json")
    return cfg
