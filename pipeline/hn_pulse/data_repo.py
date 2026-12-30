import hashlib
import logging
import re
from pathlib import Path

from .config import load_data_policy
from .storage import atomic_write_json, read_json, shift_date_str, utc_date_str

logger = logging.getLogger(__name__)

DATA_SCHEMA_VERSION = 2
DATE_PATH_RE = re.compile(r"^([a-z-]+)/(\d{4})/(\d{2})/(\d{2})\.json$")
MONTH_PATH_RE = re.compile(r"^([a-z-]+)/(\d{4})/(\d{2})\.json$")

DATA_SUBDIRS = ("articles", "snapshots", "article-history", "comments", "comment-stats", "daily", "rankings")


def descendants_zero_guard(res: dict) -> bool:
    return int(res.get("story_descendants") or 0) == 0


def _shard_file_type(rel_path: str) -> str:
    if rel_path.startswith("articles/"):
        return "articles"
    if rel_path.startswith("snapshots/"):
        return "snapshots"
    if rel_path.startswith("article-history/"):
        return "article_history_rollup"
    if rel_path.startswith("comments/"):
        return "comments_raw"
    if rel_path.startswith("comment-stats/"):
        return "comment_stats_summary"
    if rel_path.startswith("daily/"):
        return "daily_stats"
    if rel_path.startswith("rankings/daily/"):
        return "daily_rankings"
    return "other"


def _write_if_changed(path: Path, data) -> bool:
    import json
    new_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if path.exists() and path.read_bytes() == new_bytes:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_bytes(new_bytes)
    import os
    os.replace(tmp, path)
    return True


class DataRepoStore:
    """Schema v2 storage engine for the standalone hn-pulse-data repository."""

    def __init__(self, root: Path | str, policy: dict | None = None):
        self.root = Path(root)
        self.policy = policy or load_data_policy()
        self.root.mkdir(parents=True, exist_ok=True)
        self._changed_paths: set[str] = set()

    def _abs(self, rel: str) -> Path:
        return self.root / rel

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _put(self, rel: str, doc: dict) -> bool:
        changed = _write_if_changed(self._abs(rel), doc)
        if changed:
            self._changed_paths.add(rel)
        return changed

    def changed_paths(self) -> list[str]:
        return sorted(self._changed_paths)

    def reset_changed(self) -> None:
        self._changed_paths.clear()

    @staticmethod
    def _date_parts(date_str: str) -> tuple[str, str, str]:
        y, m, d = date_str.split("-")
        return y, m, d

    # ---------------- Articles (long-term, sharded by story creation YYYY/MM) ----------------

    def _article_rel(self, created_ts: int, fallback_ts: int) -> str:
        ts = created_ts or fallback_ts
        dt_s = utc_date_str(ts)
        y, m, _ = self._date_parts(dt_s)
        return f"articles/{y}/{m}.json"

    def save_articles(self, articles: dict[str, dict], t_now: int) -> int:
        groups: dict[str, dict[str, dict]] = {}
        for sid_s, rec in articles.items():
            rel = self._article_rel(rec.get("story_created_at") or rec.get("time") or 0, t_now)
            groups.setdefault(rel, {})[str(sid_s)] = dict(rec)
        changed_count = 0
        for rel, group in groups.items():
            doc = read_json(self._abs(rel), None) or {
                "schema_version": DATA_SCHEMA_VERSION,
                "date_shard": rel[len("articles/"):-len(".json")].replace("/", "-"),
                "stories": {},
            }
            doc["stories"].update(group)
            doc["schema_version"] = DATA_SCHEMA_VERSION
            if self._put(rel, doc):
                changed_count += 1
        return changed_count

    def load_articles_range(self, start_month: str | None = None, end_month: str | None = None) -> dict[str, dict]:
        result: dict[str, dict] = {}
        base = self._abs("articles")
        if not base.exists():
            return result
        for p in sorted(base.glob("*/*.json")):
            month_key = f"{p.parent.name}-{p.stem}"
            if start_month and month_key < start_month:
                continue
            if end_month and month_key > end_month:
                continue
            doc = read_json(p, {}) or {}
            for sid, st in (doc.get("stories") or {}).items():
                result[str(sid)] = dict(st)
        return result

    def load_all_articles(self) -> dict[str, dict]:
        return self.load_articles_range()

    def mark_pool_membership(self, active_ids: set[str], exited_reasons: dict[str, str], t_now: int) -> None:
        # Update in_tracking_pool flags only on touched shards, avoiding full rewrite of untouched articles
        existing = self.load_all_articles()
        touched: dict[str, dict] = {}
        for sid_s, rec in existing.items():
            in_pool = sid_s in active_ids
            reason = exited_reasons.get(sid_s)
            if rec.get("in_tracking_pool") != in_pool or rec.get("tracking_exit_reason") != reason:
                nr = dict(rec)
                nr["in_tracking_pool"] = in_pool
                nr["tracking_exit_reason"] = reason
                nr["pool_updated_at"] = t_now
                touched[sid_s] = nr
        if touched:
            self.save_articles(touched, t_now)

    # ---------------- Snapshots (180d, daily shards by collected_at date) ----------------

    def append_snapshots(
        self,
        t_now: int,
        values: dict[str, tuple[int, int, int]],
        min_interval_sec: int | None = None,
        allowed_ids: set[str] | None = None,
    ) -> dict:
        min_int = min_interval_sec if min_interval_sec is not None else self.policy["snapshots"]["min_interval_sec"]
        today = utc_date_str(t_now)
        yesterday = shift_date_str(today, -1)

        def _snap_rel(d: str) -> str:
            y, m, dd = self._date_parts(d)
            return f"snapshots/{y}/{m}/{dd}.json"

        t_rel = _snap_rel(today)
        y_rel = _snap_rel(yesterday)
        t_doc = read_json(self._abs(t_rel), None) or {
            "schema_version": DATA_SCHEMA_VERSION,
            "date": today,
            "fields": ["collected_at", "score", "descendants", "kids_count"],
            "series": {},
        }
        y_series = (read_json(self._abs(y_rel), {}) or {}).get("series", {}) if (self._abs(y_rel)).exists() else {}
        t_series = t_doc["series"]
        # Also read last point from any recent days back up to 3 days if story wasn't seen yesterday
        for back in (2, 3):
            d_b = shift_date_str(today, -back)
            p_b = self._abs(_snap_rel(d_b))
            if p_b.exists():
                extra_series = (read_json(p_b, {}) or {}).get("series", {})
                for k, v in extra_series.items():
                    y_series.setdefault(k, []).extend(v)

        added = skipped = updated = rejected_outside = 0
        touched_ids: set[str] = set()
        for sid_s, (score, desc, kc) in values.items():
            if allowed_ids is not None and sid_s not in allowed_ids:
                rejected_outside += 1
                continue
            prev_y = y_series.get(sid_s, [])
            prev_t = t_series.get(sid_s, [])
            all_prev = sorted(prev_y + prev_t, key=lambda p: int(p[0]))
            last_t = int(all_prev[-1][0]) if all_prev else None
            pt = [int(t_now), int(score), int(desc), int(kc)]
            if last_t == int(t_now):
                arr = [p for p in prev_t if int(p[0]) != int(t_now)] + [pt]
                t_series[sid_s] = sorted(arr, key=lambda p: int(p[0]))
                updated += 1
                touched_ids.add(sid_s)
            elif last_t is not None and int(t_now) - last_t < min_int:
                skipped += 1
            else:
                arr = prev_t + [pt]
                t_series[sid_s] = sorted(arr, key=lambda p: int(p[0]))
                added += 1
                touched_ids.add(sid_s)
        if touched_ids or t_doc.get("_new"):
            self._put(t_rel, t_doc)
        return {"added": added, "skipped_interval": skipped, "updated_same_ts": updated, "skipped_not_in_pool": rejected_outside, "touched_ids": sorted(touched_ids)}

    def load_snapshots_for_range(self, start_ts: float, end_ts: float) -> dict[str, list[list[int]]]:
        d0 = utc_date_str(start_ts)
        d1 = utc_date_str(end_ts)
        merged: dict[str, list[list[int]]] = {}
        cur = d0
        while cur <= d1:
            y, m, dd = self._date_parts(cur)
            rel = f"snapshots/{y}/{m}/{dd}.json"
            p = self._abs(rel)
            if p.exists():
                doc = read_json(p, {}) or {}
                for sid, pts in (doc.get("series") or {}).items():
                    merged.setdefault(str(sid), []).extend(pts)
            cur = shift_date_str(cur, 1)
        for sid, pts in merged.items():
            dedup = {}
            for pt in pts:
                dedup[int(pt[0])] = [int(pt[0]), int(pt[1]), int(pt[2]), int(pt[3])]
            merged[sid] = [dedup[k] for k in sorted(dedup)]
        return merged

    def load_all_snapshot_series(self) -> dict[str, list[list[int]]]:
        result: dict[str, list[list[int]]] = {}
        base = self._abs("snapshots")
        if not base.exists():
            return result
        for p in sorted(base.glob("*/*/*.json")):
            doc = read_json(p, {}) or {}
            for sid, pts in (doc.get("series") or {}).items():
                result.setdefault(str(sid), []).extend(pts)
        for sid, pts in result.items():
            dedup = {int(pt[0]): pt for pt in pts}
            result[sid] = [dedup[k] for k in sorted(dedup)]
        return result

    # ---------------- Article history rollup (bucketed monthly for fast 1-file frontend curves without tiny-file explosion) ----------------

    def _history_bucket_rel(self, created_ts: int, sid_s: str) -> str:
        ts = created_ts or 0
        dt_s = utc_date_str(ts) if ts else "1970-01-01"
        y, m = dt_s[:7].split("-")
        bucket = int(sid_s) % 64
        return f"article-history/{y}/{m}/bucket-{bucket:02d}.json"

    def upsert_article_histories(
        self,
        story_ids: list[str] | None,
        t_now: int,
        metrics_by_id: dict[str, dict] | None = None,
        related_external_map: dict[int, list] | None = None,
        comment_summary_map: dict[str, dict] | None = None,
        full_rebuild: bool = False,
    ) -> int:
        retention_sec = self.policy["snapshots"]["retention_days"] * 86400
        min_ts = int(t_now) - retention_sec
        articles = self.load_all_articles()

        if story_ids is None:
            target_sids = list(articles.keys())
        else:
            target_sids = [str(s) for s in story_ids]
        if not target_sids:
            return 0

        series_map = self.load_all_snapshot_series() if full_rebuild else self.load_snapshots_for_range(t_now - retention_sec, t_now + 86400)

        buckets_needed: dict[str, list[str]] = {}
        for sid_s in target_sids:
            st = articles.get(sid_s)
            if not st:
                continue
            created_ts = st.get("story_created_at") or st.get("time") or st.get("last_seen_at") or t_now
            rel = self._history_bucket_rel(created_ts, sid_s)
            buckets_needed.setdefault(rel, []).append(sid_s)

        changed = 0
        for rel, sids in buckets_needed.items():
            bdoc = read_json(self._abs(rel), None) or {
                "schema_version": DATA_SCHEMA_VERSION,
                "bucket": int(Path(rel).stem.split("-")[1]),
                "stories": {},
            }
            bdoc["schema_version"] = DATA_SCHEMA_VERSION
            b_stories = bdoc["stories"]
            bucket_dirty = False
            for sid_s in sids:
                st = articles.get(sid_s)
                if not st:
                    continue
                prev_entry = b_stories.get(sid_s) or {}
                merged_pts = {int(p[0]): list(p[:3]) for p in (prev_entry.get("series") or [])}
                for pt in series_map.get(sid_s, []):
                    merged_pts[int(pt[0])] = [int(pt[0]), int(pt[1]), int(pt[2])]
                clean_pts = [merged_pts[k] for k in sorted(merged_pts) if k >= min_ts]

                cs = (comment_summary_map or {}).get(sid_s) or prev_entry.get("comment_summary")
                entry = {
                    "story_meta": {k: v for k, v in st.items() if k != "kids"},
                    "story": (metrics_by_id or {}).get(sid_s) or prev_entry.get("story") or st,
                    "series": clean_pts,
                    "snapshot_count": len(clean_pts),
                    "comment_summary": cs,
                    "related_external": (related_external_map or {}).get(int(st["id"]), prev_entry.get("related_external", [])),
                    "updated_at": int(t_now),
                }
                cmp_old = dict(prev_entry)
                cmp_new = dict(entry)
                cmp_old.pop("updated_at", None)
                cmp_new.pop("updated_at", None)
                if cmp_old != cmp_new or sid_s not in b_stories:
                    b_stories[sid_s] = entry
                    bucket_dirty = True
            if bucket_dirty and self._put(rel, bdoc):
                changed += 1
        return changed

    def get_article_history_local(self, story_id: int) -> dict | None:
        sid_s = str(story_id)
        articles = self.load_all_articles()
        st = articles.get(sid_s)
        if st:
            created_ts = st.get("story_created_at") or st.get("time") or st.get("last_seen_at") or 0
            rel = self._history_bucket_rel(created_ts, sid_s)
            bdoc = read_json(self._abs(rel), None)
            if bdoc and sid_s in (bdoc.get("stories") or {}):
                out = dict(bdoc["stories"][sid_s])
                out["story_id"] = int(story_id)
                return out
        for p in self._abs("article-history").glob("*/*/bucket-*.json") if self._abs("article-history").exists() else []:
            bdoc = read_json(p, None) or {}
            if sid_s in (bdoc.get("stories") or {}):
                out = dict(bdoc["stories"][sid_s])
                out["story_id"] = int(story_id)
                return out
        # Fallback to canonical snapshot shards when rollup not materialized yet
        if st:
            series = self.load_all_snapshot_series().get(sid_s, [])
            if series:
                return {"story_meta": st, "story": st, "series": [[p[0], p[1], p[2]] for p in series], "snapshot_count": len(series), "comment_summary": None, "related_external": [], "updated_at": int(series[-1][0])}
        return None

    def prune_article_history_series_before(self, min_ts: int) -> dict:
        changed = 0
        removed_points = 0
        base = self._abs("article-history")
        if not base.exists():
            return {"files_changed": 0, "points_removed": 0}
        for p in sorted(base.glob("*/*/bucket-*.json")):
            doc = read_json(p, None)
            if not doc:
                continue
            dirty = False
            for sid_s, entry in (doc.get("stories") or {}).items():
                series = entry.get("series") or []
                keep = [pt for pt in series if int(pt[0]) >= min_ts]
                if len(keep) != len(series):
                    removed_points += len(series) - len(keep)
                    entry["series"] = keep
                    entry["snapshot_count"] = len(keep)
                    entry["updated_at"] = int(min_ts)
                    dirty = True
            if dirty and self._put(self._rel(p), doc):
                changed += 1
        return {"files_changed": changed, "points_removed": removed_points}

    # ---------------- Comments (incremental, global dedup by comment ID, 30d raw retention) ----------------

    def _all_comment_files(self) -> list[Path]:
        base = self._abs("comments")
        return sorted(base.glob("*/*/*.json")) if base.exists() else []

    def load_comment_index_state(self) -> dict:
        """Scan retained comment shards (at most ~30 days of files) to build global dedup and membership indexes."""
        seen_ids: set[int] = set()
        story_members: dict[str, set[int]] = {}
        for p in self._all_comment_files():
            doc = read_json(p, {}) or {}
            for cid_s, rec in (doc.get("comments") or {}).items():
                cid = int(cid_s)
                seen_ids.add(cid)
                sids = rec.get("story_ids") or ([rec["story_id"]] if rec.get("story_id") is not None else [])
                for sid in sids:
                    story_members.setdefault(str(sid), set()).add(cid)
        return {"seen_ids": seen_ids, "story_members": story_members}

    def record_comment_fetches(self, t_now: int, results: list[dict]) -> dict:
        today = utc_date_str(t_now)
        y, m, d = self._date_parts(today)
        rel = f"comments/{y}/{m}/{d}.json"

        # Load each shard into memory ONCE so metadata mutations and today's appends share a single in-memory object graph
        loaded_shards: dict[str, dict] = {}
        for p in self._all_comment_files():
            r_key = self._rel(p)
            loaded_shards[r_key] = read_json(p, {}) or {}

        if rel not in loaded_shards:
            loaded_shards[rel] = {
                "schema_version": DATA_SCHEMA_VERSION, "date": today, "fetches": {}, "comments": {}
            }
        doc = loaded_shards[rel]

        seen_ids: set[int] = set()
        story_members: dict[str, set[int]] = {}
        canonical: dict[int, tuple[str, dict]] = {}
        for r_key, sh_doc in loaded_shards.items():
            for cid_s, rec in (sh_doc.get("comments") or {}).items():
                cid = int(cid_s)
                seen_ids.add(cid)
                canonical[cid] = (r_key, rec)
                sids = rec.get("story_ids") or ([rec["story_id"]] if rec.get("story_id") is not None else [])
                for sid in sids:
                    story_members.setdefault(str(sid), set()).add(cid)

        new_count = 0
        dup_skipped = 0
        meta_updated = 0
        touched_existing_paths: set[str] = set()

        comment_summary_updates: dict[str, dict] = {}

        for res in results:
            sid = int(res["story_id"])
            sid_s = str(sid)
            new_items = res.get("comments", [])
            stored_this_batch_new = 0
            failed_count = int(res.get("failed_count", 0))
            truncated = bool(res.get("truncated", False))

            status = res.get("status")
            if not status:
                if res.get("story_missing"):
                    status = "story_missing"
                elif not res.get("top_kids") and descendants_zero_guard(res) and not new_items and failed_count == 0:
                    status = "no_comments"
                elif failed_count > 0 and not new_items:
                    status = "fetch_failed"
                elif failed_count > 0:
                    status = "partial_failed"
                else:
                    status = "ok"

            for c in new_items:
                cid = int(c["id"])
                text = c.get("text", "")
                rec_base = {
                    "id": cid,
                    "story_id": sid,
                    "parent": int(c["parent"]) if c.get("parent") is not None else sid,
                    "author": c.get("author", ""),
                    "text": text,
                    "text_truncated": bool(c.get("text_truncated", False)),
                    "time": c.get("time"),
                    "depth": int(c.get("depth", 0)),
                    "kids": c.get("kids", []),
                    "deleted": bool(c.get("deleted", False)),
                    "dead": bool(c.get("dead", False)),
                    "story_ids": [sid],
                    "first_fetched_at": int(t_now),
                    "last_fetched_at": int(t_now),
                }
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    doc["comments"][str(cid)] = rec_base
                    new_count += 1
                    stored_this_batch_new += 1
                    story_members.setdefault(sid_s, set()).add(cid)
                else:
                    dup_skipped += 1
                    story_members.setdefault(sid_s, set()).add(cid)
                    prev_rel_key, prev_rec = canonical.get(cid, (None, None))
                    if prev_rec is not None:
                        sids_list = list(prev_rec.get("story_ids") or ([prev_rec["story_id"]] if prev_rec.get("story_id") is not None else []))
                        if sid not in sids_list:
                            sids_list.append(sid)
                            prev_rec["story_ids"] = sorted(sids_list)
                        # Update non-text structural pointers (parent can change on HN merges) while keeping single text copy
                        if prev_rec.get("parent") != rec_base["parent"] or prev_rec.get("depth") != rec_base["depth"]:
                            prev_rec["parent"] = rec_base["parent"]
                            prev_rec["depth"] = rec_base["depth"]
                        prev_rec["last_fetched_at"] = int(t_now)
                        prev_rec["deleted"] = bool(rec_base["deleted"])
                        prev_rec["dead"] = bool(rec_base["dead"])
                        # Refresh kids list if changed
                        if set(prev_rec.get("kids", [])) != set(rec_base["kids"]):
                            prev_rec["kids"] = rec_base["kids"]
                        if prev_rel_key is not None:
                            touched_existing_paths.add(prev_rel_key)
                            meta_updated += 1

            story_members_set = story_members.get(sid_s, set())
            stored_for_story = len(story_members_set)
            descendants = int(res.get("story_descendants") or 0)
            if status == "no_comments":
                ratio = 1.0
            elif descendants > 0 and status in ("ok", "partial_failed"):
                ratio = round(min(stored_for_story / descendants, 1.0), 4)
            else:
                ratio = None
            fetch_rec = {
                "fetched_at": int(t_now),
                "status": status,
                "story_descendants": descendants,
                "top_kids": [int(k) for k in (res.get("top_kids") or [])][:500],
                "new_stored_this_fetch": stored_this_batch_new,
                "stored_for_story_total": stored_for_story,
                "coverage_ratio": ratio,
                "truncated": truncated,
                "budget_exhausted": bool(res.get("budget_exhausted", False)),
                "failed_count": failed_count,
                "priority_reason": res.get("priority_reason", ""),
            }
            arr = [f for f in doc["fetches"].get(sid_s, []) if f.get("fetched_at") != int(t_now)]
            arr.append(fetch_rec)
            arr.sort(key=lambda x: x["fetched_at"])
            doc["fetches"][sid_s] = arr[-10:]

            comment_summary_updates[sid_s] = {
                "latest_fetched_at": int(t_now),
                "status": status,
                "story_descendants": descendants,
                "stored_total": stored_for_story,
                "coverage_ratio": ratio,
                "truncated": truncated,
                "top_kids": fetch_rec["top_kids"],
            }

        # Persist today's shard (contains all today's new comments and fetch updates)
        if new_count > 0 or doc["fetches"] or rel not in loaded_shards:
            self._put(rel, doc)
        # Persist any other shards whose canonical metadata was updated (each is a distinct shard from today or idempotent)
        for r_key in sorted(touched_existing_paths):
            if r_key != rel:
                self._put(r_key, loaded_shards[r_key])

        # Persist long-term daily comment-stats summaries (no comment text, survives 30d raw cleanup)
        cs_rel = f"comment-stats/{y}/{m}/{d}.json"
        cs_doc = read_json(self._abs(cs_rel), None) or {
            "schema_version": DATA_SCHEMA_VERSION, "date": today, "stories": {}
        }
        for sid_s, summary in comment_summary_updates.items():
            prev_list = cs_doc["stories"].get(sid_s, {})
            fetch_history = prev_list.get("recent_fetches", [])
            fetch_history = [f for f in fetch_history if f.get("fetched_at") != int(t_now)] + [{"fetched_at": int(t_now), "status": summary["status"], "stored_total": summary["stored_total"], "coverage_ratio": summary["coverage_ratio"]}]
            fetch_history = sorted(fetch_history, key=lambda x: x["fetched_at"])[-30:]
            summary["recent_fetches"] = fetch_history
            cs_doc["stories"][sid_s] = summary
        self._put(cs_rel, cs_doc)

        return {
            "new_comments_stored": new_count,
            "duplicate_comment_ids_skipped": dup_skipped,
            "existing_metadata_updates": meta_updated,
            "stories_recorded": len(results),
            "comment_summary_updates": comment_summary_updates,
        }

    def assemble_story_comments(self, story_id: int) -> dict | None:
        sid_s = str(story_id)
        all_members: dict[int, dict] = {}
        fetch_recs: list[dict] = []
        comment_dates: list[str] = []
        for p in self._all_comment_files():
            doc = read_json(p, {}) or {}
            has_story = False
            for f_rec in (doc.get("fetches") or {}).get(sid_s, []):
                fetch_recs.append(f_rec)
                has_story = True
            for cid_s, rec in (doc.get("comments") or {}).items():
                sids = rec.get("story_ids") or [rec.get("story_id")]
                if story_id in [int(x) for x in sids if x is not None]:
                    all_members[int(cid_s)] = dict(rec)
                    has_story = True
            if has_story:
                comment_dates.append(doc["date"])

        if not comment_dates:
            return None
        latest_fetch = max(fetch_recs, key=lambda f: f["fetched_at"]) if fetch_recs else None
        ordered = sorted(all_members.values(), key=lambda c: (int(c.get("first_fetched_at") or 0), c["id"]))
        return {
            "comment_dates": sorted(set(comment_dates)),
            "latest_fetch": latest_fetch,
            "stored_comment_count": len(ordered),
            "comments": ordered,
        }

    # ---------------- Daily stats & daily rankings ----------------

    def save_daily_stats(self, daily_docs: dict[str, dict]) -> int:
        groups: dict[str, dict[str, dict]] = {}
        for date_str, doc in daily_docs.items():
            y, m, _ = self._date_parts(date_str)
            rel = f"daily/{y}/{m}.json"
            doc2 = dict(doc)
            doc2["schema_version"] = DATA_SCHEMA_VERSION
            groups.setdefault(rel, {})[date_str] = doc2
        changed = 0
        for rel, mapping in groups.items():
            month_str = rel[len("daily/"):-len(".json")].replace("/", "-")
            doc = read_json(self._abs(rel), None) or {
                "schema_version": DATA_SCHEMA_VERSION, "month": month_str, "days": {}
            }
            doc["days"].update(mapping)
            if self._put(rel, doc):
                changed += 1
        return changed

    def load_daily_stats(self, start_date: str | None = None, end_date: str | None = None) -> dict[str, dict]:
        out: dict[str, dict] = {}
        base = self._abs("daily")
        if not base.exists():
            return out
        for p in sorted(base.glob("*/*.json")):
            doc = read_json(p, {}) or {}
            for d_str, day_doc in (doc.get("days") or {}).items():
                if start_date and d_str < start_date:
                    continue
                if end_date and d_str > end_date:
                    continue
                out[d_str] = day_doc
        return dict(sorted(out.items()))

    def save_daily_ranking(self, date_str: str, boards: dict, generated_at: int, policy_note: str | None = None) -> bool:
        y, m, d = self._date_parts(date_str)
        rel = f"rankings/daily/{y}/{m}/{d}.json"
        doc = {
            "schema_version": DATA_SCHEMA_VERSION,
            "date": date_str,
            "generated_at": int(generated_at),
            "boards": boards,
        }
        return self._put(rel, doc)

    def load_daily_ranking(self, date_str: str) -> dict | None:
        y, m, d = self._date_parts(date_str)
        return read_json(self._abs(f"rankings/daily/{y}/{m}/{d}.json"), None)

    # ---------------- Manifest & article indexes ----------------

    def _count_records_in_file(self, rel: str, doc: dict) -> int:
        if rel.startswith("articles/"):
            return len(doc.get("stories") or {})
        if rel.startswith("snapshots/"):
            return sum(len(v) for v in (doc.get("series") or {}).values())
        if rel.startswith("article-history/"):
            return len(doc.get("stories") or {})
        if rel.startswith("comments/"):
            return len(doc.get("comments") or {})
        if rel.startswith("comment-stats/"):
            return len(doc.get("stories") or {})
        if rel.startswith("daily/"):
            return len(doc.get("days") or {})
        if rel.startswith("rankings/daily/"):
            return sum(len(v) for v in (doc.get("boards") or {}).values() if isinstance(v, list))
        return 0

    def _file_date_bounds(self, rel: str) -> tuple[str | None, str | None]:
        m = re.search(r"(\d{4})/(\d{2})/(\d{2})\.json$", rel)
        if m and rel.startswith(("snapshots/", "comments/", "rankings/daily/")):
            ds = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            return ds, ds
        mm = MONTH_PATH_RE.match(rel)
        if mm:
            return f"{mm.group(2)}-{mm.group(3)}-01", None
        if rel.startswith("article-history/"):
            parts = rel.split("/")
            ym = f"{parts[1]}-{parts[2]}"
            return f"{ym}-01", None
        if rel.startswith("daily/"):
            month_str = rel[len("daily/"):-len(".json")].replace("/", "-")
            return f"{month_str}-01", None
        return None, None

    def _date_ranges_from_index(self, entries: list[dict]) -> dict:
        def _range_for(prefix_type: str) -> dict:
            starts = [e["start_date"] for e in entries if e["type"] == prefix_type and e.get("start_date")]
            ends = [e.get("end_date") for e in entries if e["type"] == prefix_type and e.get("end_date")]
            if prefix_type == "daily_stats" and ends == []:
                doc_dates = []
                for e in entries:
                    if e["type"] != "daily_stats":
                        continue
                    doc = read_json(self._abs(e["path"]), {}) or {}
                    doc_dates.extend((doc.get("days") or {}).keys())
                ends = sorted(doc_dates)[-1:] if doc_dates else []
                starts = sorted(doc_dates)[:1] if doc_dates else []
            return {"start_date": min(starts) if starts else None, "end_date": (max(ends) if ends else None)}

        return {
            "snapshots": _range_for("snapshots"),
            "comments": _range_for("comments_raw"),
            "daily_stats": _range_for("daily_stats"),
            "daily_rankings": _range_for("daily_rankings"),
        }

    def update_manifest(self, updated_by: str = "pipeline", extra: dict | None = None) -> dict:
        base = self._abs("manifest")
        base.mkdir(parents=True, exist_ok=True)
        files_root = self._abs("manifest/files")
        for old in files_root.glob("*.json") if files_root.exists() else []:
            old.unlink()
        art_idx_root = self._abs("manifest/articles")
        for old in art_idx_root.glob("*.json") if art_idx_root.exists() else []:
            old.unlink()

        # Remove legacy flat monthly manifest layout paths from earlier draft if any
        entries: list[dict] = []
        for sub in DATA_SUBDIRS:
            subdir = self._abs(sub)
            if not subdir.exists():
                continue
            for p in sorted(subdir.rglob("*.json")):
                if p.name.endswith(".tmp"):
                    continue
                rel = self._rel(p)
                doc = read_json(p, {}) or {}
                raw = p.read_bytes()
                sd, ed = self._file_date_bounds(rel)
                ftype = _shard_file_type(rel)
                # Daily stats shard range computed from actual keys
                if ftype == "daily_stats":
                    keys = sorted((doc.get("days") or {}).keys())
                    sd = keys[0] if keys else sd
                    ed = keys[-1] if keys else ed
                entry = {
                    "path": rel,
                    "type": ftype,
                    "start_date": sd,
                    "end_date": ed,
                    "records": self._count_records_in_file(rel, doc),
                    "bytes": len(raw),
                    "schema_version": doc.get("schema_version", DATA_SCHEMA_VERSION),
                    "updated_at": int(p.stat().st_mtime),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
                entries.append(entry)

        files_by_month: dict[str, list[dict]] = {}
        for e in entries:
            segs = e["path"].split("/")
            y_idx = next((i for i, s in enumerate(segs) if s.isdigit() and len(s) == 4), None)
            if y_idx is not None and y_idx + 1 < len(segs) and segs[y_idx + 1].split(".")[0].isdigit():
                mkey = f"{segs[y_idx]}-{segs[y_idx + 1].split('.')[0]}"
            else:
                mkey = "other"
            files_by_month.setdefault(mkey, []).append(e)

        files_month_index: dict[str, str] = {}
        for mkey, group in sorted(files_by_month.items()):
            rel_m = f"manifest/files/files-{mkey}.json"
            self._put(rel_m, {"schema_version": DATA_SCHEMA_VERSION, "month": mkey, "files": group})
            files_month_index[mkey] = rel_m

        # Article index sharded by article creation month
        articles = self.load_all_articles()
        cs_all: dict[str, dict] = {}
        cs_base = self._abs("comment-stats")
        if cs_base.exists():
            for p in sorted(cs_base.rglob("*.json")):
                doc = read_json(p, {}) or {}
                for sid_s, summ in (doc.get("stories") or {}).items():
                    if int(summ.get("latest_fetched_at", 0)) >= int((cs_all.get(sid_s) or {}).get("latest_fetched_at", 0)):
                        cs_all[sid_s] = summ

        comment_dates_by_story: dict[str, set[str]] = {}
        for p in self._all_comment_files():
            d2 = read_json(p, {}) or {}
            d_str = d2.get("date")
            for sid_s in (d2.get("fetches") or {}).keys():
                comment_dates_by_story.setdefault(str(sid_s), set()).add(d_str)

        art_groups: dict[str, dict[str, dict]] = {}
        for sid_s, st in articles.items():
            created_ts = st.get("story_created_at") or st.get("time") or st.get("last_seen_at") or 0
            m_key = utc_date_str(created_ts)[:7] if created_ts else "unknown"
            hist_rel = self._history_bucket_rel(created_ts, sid_s)
            art_groups.setdefault(m_key, {})[str(int(st["id"]))] = {
                "article_shard": self._article_rel(created_ts, int(st.get("last_seen_at") or 0)),
                "history_path": hist_rel,
                "created_at": created_ts or None,
                "comment_dates": sorted(comment_dates_by_story.get(sid_s, set())),
                "comment_summary": cs_all.get(sid_s),
            }

        article_index_by_month: dict[str, dict] = {}
        for m_key, mapping in sorted(art_groups.items()):
            rel_ai = f"manifest/articles/{m_key}.json"
            ids = [int(k) for k in mapping.keys()]
            ai_doc = {
                "schema_version": DATA_SCHEMA_VERSION,
                "month": m_key,
                "min_id": min(ids) if ids else None,
                "max_id": max(ids) if ids else None,
                "count": len(mapping),
                "articles": mapping,
            }
            self._put(rel_ai, ai_doc)
            article_index_by_month[m_key] = {
                "path": rel_ai,
                "min_id": min(ids) if ids else None,
                "max_id": max(ids) if ids else None,
                "count": len(mapping),
            }

        max_updated = max((e["updated_at"] for e in entries), default=0)
        bytes_by_type: dict[str, int] = {}
        for e in entries:
            bytes_by_type[e["type"]] = bytes_by_type.get(e["type"], 0) + e["bytes"]

        ranges = self._date_ranges_from_index(entries)
        root_doc = {
            "schema_version": DATA_SCHEMA_VERSION,
            "updated_at": max_updated,
            "repo": f"{self.policy['data_repo']['owner']}/{self.policy['data_repo']['name']}",
            "branch": self.policy["data_repo"]["branch"],
            "retention_policy": {
                "comments_days": self.policy["comments"]["retention_days"],
                "snapshots_days": self.policy["snapshots"]["retention_days"],
                "daily_rankings_days": self.policy["rankings"]["daily_data_repo_retention_days"],
                "daily_stats_days": self.policy["long_term_retention"]["daily_stats"],
                "articles_days": self.policy["long_term_retention"]["articles_basic_info"],
            },
            "date_ranges": ranges,
            "counts": {
                "article_indexed_stories": len(articles),
                "snapshot_points": sum(self._count_records_in_file(e["path"], read_json(self._abs(e["path"]), {}) or {}) for e in entries if e["type"] == "snapshots"),
                "unique_comment_records": sum(e["records"] for e in entries if e["type"] == "comments_raw"),
                "daily_stat_days": sum(e["records"] for e in entries if e["type"] == "daily_stats"),
                "indexed_files": len(entries),
            },
            "bytes_by_type": bytes_by_type,
            "files_by_month_index": files_month_index,
            "article_index_by_month": article_index_by_month,
            "updated_by": updated_by,
        }
        if extra:
            root_doc.update(extra)
        self._put("manifest/index.json", root_doc)
        return root_doc


    def verify_manifest(self) -> dict:
        issues: list[str] = []
        root_doc = read_json(self._abs("manifest/index.json"), None)
        if not root_doc:
            return {"ok": False, "issues": ["manifest/index.json missing"], "indexed_files": 0}
        indexed: dict[str, dict] = {}
        for mkey, rel_idx in (root_doc.get("files_by_month_index") or {}).items():
            mdoc = read_json(self._abs(rel_idx), None)
            if not mdoc:
                issues.append(f"missing month file index {rel_idx}")
                continue
            for e in mdoc.get("files", []):
                if e["path"] in indexed:
                    issues.append(f"duplicate manifest entry {e['path']}")
                indexed[e["path"]] = e

        actual_files = []
        for sub in DATA_SUBDIRS:
            subdir = self._abs(sub)
            if subdir.exists():
                actual_files.extend(p for p in subdir.rglob("*.json") if not p.name.endswith(".tmp"))
        actual_rels = {self._rel(p) for p in actual_files}

        if set(indexed.keys()) != actual_rels:
            missing_in_manifest = sorted(actual_rels - set(indexed.keys()))
            missing_on_disk = sorted(set(indexed.keys()) - actual_rels)
            if missing_in_manifest:
                issues.append(f"files on disk not in manifest ({len(missing_in_manifest)}): {missing_in_manifest[:5]}")
            if missing_on_disk:
                issues.append(f"manifest files missing on disk ({len(missing_on_disk)}): {missing_on_disk[:5]}")

        for rel in sorted(set(indexed.keys()) & actual_rels):
            e = indexed[rel]
            p = self._abs(rel)
            raw = p.read_bytes()
            doc = read_json(p, {}) or {}
            if e["bytes"] != len(raw):
                issues.append(f"bytes mismatch for {rel}: manifest {e['bytes']} != disk {len(raw)}")
            if e["sha256"] != hashlib.sha256(raw).hexdigest():
                issues.append(f"sha256 mismatch for {rel}")
            recs = self._count_records_in_file(rel, doc)
            if e["records"] != recs:
                issues.append(f"record count mismatch for {rel}: manifest {e['records']} != actual {recs}")
            if e["schema_version"] != DATA_SCHEMA_VERSION or doc.get("schema_version") != DATA_SCHEMA_VERSION:
                issues.append(f"schema_version mismatch for {rel}")

        # Global duplicate comment ID invariant
        seen_cids: dict[int, int] = {}
        for p in self._all_comment_files():
            d2 = read_json(p, {}) or {}
            for cid_s in (d2.get("comments") or {}).keys():
                cid_i = int(cid_s)
                seen_cids[cid_i] = seen_cids.get(cid_i, 0) + 1
        dup_cids = [cid for cid, n in seen_cids.items() if n > 1]
        if dup_cids:
            issues.append(f"duplicate comment IDs across shards: {len(dup_cids)}")

        snap_dup_pairs = 0
        all_ts_per_story: dict[str, set[int]] = {}
        for p in self._abs("snapshots").rglob("*.json") if self._abs("snapshots").exists() else []:
            d3 = read_json(p, {}) or {}
            for sid_s, pts in (d3.get("series") or {}).items():
                for pt in pts:
                    t_val = int(pt[0])
                    if t_val in all_ts_per_story.setdefault(sid_s, set()):
                        snap_dup_pairs += 1
                    all_ts_per_story[sid_s].add(t_val)
        if snap_dup_pairs:
            issues.append(f"duplicate (story_id, timestamp) snapshots: {snap_dup_pairs}")

        if root_doc.get("counts", {}).get("indexed_files") != len(indexed):
            issues.append("root manifest counts.indexed_files mismatch")

        return {
            "ok": len(issues) == 0,
            "issues": issues[:30],
            "indexed_files": len(indexed),
            "actual_files": len(actual_rels),
            "unique_comment_ids": len(seen_cids),
            "snapshot_points": sum(len(v) for v in all_ts_per_story.values()),
        }
