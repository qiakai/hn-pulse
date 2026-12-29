import datetime as dt
import json
import logging
import os
from pathlib import Path

from .config import ROOT

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


def utc_date_str(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def shift_date_str(date_str: str, days: int) -> str:
    d = dt.date.fromisoformat(date_str) + dt.timedelta(days=days)
    return d.isoformat()


def atomic_write_json(path: Path, data, pretty: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as f:
        if pretty:
            json.dump(data, f, ensure_ascii=False, indent=2)
        else:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


class Store:
    def __init__(self, data_dir: Path | None = None):
        self.data_dir = Path(data_dir) if data_dir else ROOT / "data"
        self.stories_dir = self.data_dir / "stories"
        self.snapshots_dir = self.data_dir / "snapshots"
        self.comments_dir = self.data_dir / "comments"
        self.analytics_dir = self.data_dir / "analytics"
        self.daily_dir = self.analytics_dir / "daily"
        self.meta_dir = self.data_dir / "meta"

    def _shard_path(self, subdir: Path, date_str: str) -> Path:
        return subdir / f"{date_str}.json"

    def load_all_stories(self) -> dict[str, dict]:
        result: dict[str, dict] = {}
        if not self.stories_dir.exists():
            return result
        for path in sorted(self.stories_dir.glob("*.json")):
            doc = read_json(path, {})
            for sid, st in (doc.get("stories") or {}).items():
                key = str(sid)
                if key not in result:
                    result[key] = dict(st)
                else:
                    old = result[key]
                    first_seen = min(old.get("first_seen_at", st.get("first_seen_at", 0)), st.get("first_seen_at", 0))
                    merged = {**old, **st}
                    if first_seen:
                        merged["first_seen_at"] = first_seen
                    merged["feeds"] = sorted(set(old.get("feeds", [])) | set(st.get("feeds", [])))
                    result[key] = merged
        return result

    def load_stories_for_dates(self, dates: list[str]) -> dict[str, dict]:
        result: dict[str, dict] = {}
        for d in dates:
            doc = read_json(self._shard_path(self.stories_dir, d), {}) or {}
            for sid, st in (doc.get("stories") or {}).items():
                result[str(sid)] = dict(st)
        return result

    def save_stories_batch(self, items: dict[str, dict]) -> None:
        by_date: dict[str, dict[str, dict]] = {}
        for st in items.values():
            anchor = st.get("story_created_at") or st.get("time") or st.get("last_seen_at")
            d = utc_date_str(anchor)
            by_date.setdefault(d, {})[str(st["id"])] = st
        for d, group in by_date.items():
            path = self._shard_path(self.stories_dir, d)
            doc = read_json(path, None)
            if doc is None:
                doc = {"schema_version": SCHEMA_VERSION, "date": d, "stories": {}}
            doc["stories"].update(group)
            atomic_write_json(path, doc)

    def load_snapshots_for_range(self, start_ts: float, end_ts: float) -> dict[str, list[list[int]]]:
        d0 = utc_date_str(start_ts)
        d1 = utc_date_str(end_ts)
        dates = []
        cur = d0
        while cur <= d1:
            dates.append(cur)
            cur = shift_date_str(cur, 1)
        merged: dict[str, list[list[int]]] = {}
        for d in dates:
            doc = read_json(self._shard_path(self.snapshots_dir, d), {}) or {}
            for sid, pts in (doc.get("series") or {}).items():
                merged.setdefault(str(sid), []).extend(pts)
        for sid, pts in merged.items():
            dedup = {}
            for p in pts:
                dedup[int(p[0])] = p
            merged[sid] = [dedup[k] for k in sorted(dedup)]
        return merged

    def append_snapshots(
        self,
        t_now: int,
        values: dict[str, tuple[int, int, int]],
        min_interval_sec: int = 900,
    ) -> dict:
        today = utc_date_str(t_now)
        yesterday = shift_date_str(today, -1)
        today_path = self._shard_path(self.snapshots_dir, today)
        yday_path = self._shard_path(self.snapshots_dir, yesterday)
        today_doc = read_json(today_path, None) or {
            "schema_version": SCHEMA_VERSION,
            "date": today,
            "fields": ["collected_at", "score", "descendants", "kids_count"],
            "series": {},
        }
        yday_doc = read_json(yday_path, {}) or {}
        y_series = yday_doc.get("series") or {}
        t_series = today_doc["series"]

        added = 0
        skipped_interval = 0
        updated_same_ts = 0
        for sid, (score, desc, kids_count) in values.items():
            key = str(sid)
            existing_y = y_series.get(key, [])
            existing_t = t_series.get(key, [])
            all_prev = sorted(existing_y + existing_t, key=lambda p: p[0])
            last_t = int(all_prev[-1][0]) if all_prev else None
            pt = [int(t_now), int(score), int(desc), int(kids_count)]
            if last_t == int(t_now):
                t_series[key] = [p for p in existing_t if int(p[0]) != int(t_now)] + [pt]
                t_series[key].sort(key=lambda p: p[0])
                updated_same_ts += 1
            elif last_t is not None and int(t_now) - last_t < min_interval_sec:
                skipped_interval += 1
            else:
                t_series[key] = existing_t + [pt]
                added += 1
        atomic_write_json(today_path, today_doc)
        return {"added": added, "skipped_interval": skipped_interval, "updated_same_ts": updated_same_ts}

    def load_comments_for_story(self, story_id: str, story_created_at: int) -> dict | None:
        path = self._shard_path(self.comments_dir, utc_date_str(story_created_at))
        doc = read_json(path, None)
        if not doc:
            return None
        return (doc.get("stories") or {}).get(str(story_id))

    def save_comment_bundles(self, bundles: dict[str, tuple[int, dict]]) -> None:
        by_date: dict[str, dict[str, dict]] = {}
        for sid, (created_at, bundle) in bundles.items():
            d = utc_date_str(created_at)
            by_date.setdefault(d, {})[str(sid)] = bundle
        for d, group in by_date.items():
            path = self._shard_path(self.comments_dir, d)
            doc = read_json(path, None) or {"schema_version": SCHEMA_VERSION, "date": d, "stories": {}}
            doc["stories"].update(group)
            atomic_write_json(path, doc)

    def cleanup_old_snapshots(self, retention_days: int, ref_ts: int) -> list[str]:
        if not self.snapshots_dir.exists() or retention_days <= 0:
            return []
        cutoff = utc_date_str(ref_ts - retention_days * 86400)
        removed = []
        for path in sorted(self.snapshots_dir.glob("*.json")):
            if path.stem < cutoff:
                path.unlink()
                removed.append(path.name)
        return removed

    def load_state(self) -> dict:
        return read_json(self.meta_dir / "state.json", {}) or {}

    def save_state(self, state: dict) -> None:
        atomic_write_json(self.meta_dir / "state.json", state, pretty=True)

    def load_daily_analytics(self, date_str: str) -> dict | None:
        return read_json(self.daily_dir / f"{date_str}.json", None)

    def save_daily_analytics(self, date_str: str, doc: dict) -> None:
        atomic_write_json(self.daily_dir / f"{date_str}.json", doc)

    def list_daily_analytics(self) -> dict[str, dict]:
        out = {}
        if not self.daily_dir.exists():
            return out
        for p in sorted(self.daily_dir.glob("*.json")):
            doc = read_json(p, None)
            if doc:
                out[p.stem] = doc
        return out
