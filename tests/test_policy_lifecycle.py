import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pipeline.hn_pulse.cleanup import build_cleanup_plan, execute_cleanup
from pipeline.hn_pulse.config import ROOT, load_data_policy, require_data_repo_token, resolve_data_repo_dir
from pipeline.hn_pulse.data_repo import DataRepoStore
from pipeline.hn_pulse.policy import TrackingPool
from pipeline.hn_pulse.storage import utc_date_str


class PolicyTrackingTest(unittest.TestCase):
    def setUp(self):
        self.policy = load_data_policy()

    def test_tracking_pool_cap_and_exit_no_new_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = DataRepoStore(Path(tmp) / "drepo", self.policy)
            pool = TrackingPool(self.policy, Path(tmp) / "pool.json")
            t0 = 1767200000

            cands = []
            for i in range(800):
                sid = 10000 + i
                cands.append({
                    "id": sid, "points": 1000 - i, "comments": 50 + (i % 20), "age_hours": 5.0 + (i % 10),
                    "comment_growth_6h": 20 if i < 50 else 0, "comment_growth_1h": 0,
                    "sustained_active_windows": 0, "deleted": False, "dead": False,
                })
            r1 = pool.update_from_candidates(cands, {"topstories": [10010, 10011]}, t0)
            self.assertLessEqual(r1["stats"]["size"], self.policy["tracking_pool"]["max_size"])
            self.assertEqual(r1["stats"]["size"], 600)

            # Save articles and snapshots for pool
            arts = {str(x["id"]): {**x, "story_created_at": t0 - 3600, "last_seen_at": t0, "categories": ["rust"]} for x in cands if x["id"] in r1["ids"]}
            store.save_articles(arts, t0)
            store.append_snapshots(t0, {k: (a["points"], a["comments"], 5) for k, a in arts.items()}, 1, allowed_ids=pool.ids())

            # Pick an ID currently in pool
            victim = sorted(pool.ids(), key=int)[100]
            victim_s = str(victim)

            # Advance 50 hours (> inactivity_exit_hours=48) with unchanged metrics and not in official top -> evicted by inactivity
            later = t0 + 50 * 3600
            cands_later = []
            for i in range(800):
                # Remove victim from fresh candidates to simulate exit
                if 10000 + i == victim:
                    continue
                x = dict(cands[i])
                cands_later.append(x)
            r2 = pool.update_from_candidates(cands_later, {"topstories": []}, later)
            self.assertLessEqual(r2["stats"]["size"], 600)
            self.assertNotIn(victim_s, pool.ids(), "stale inactive member should exit pool")

            victim_before_series_len = len(store.load_snapshots_for_range(t0 - 10, later + 10)[victim_s])
            # Attempt to write snapshot for victim + a still-pool member with allowed_ids = current pool
            test_vals = {victim_s: (999, 999, 99)}
            active_one = next(iter(pool.ids()))
            test_vals[active_one] = (888, 777, 55)
            sr = store.append_snapshots(later, test_vals, 1, allowed_ids=pool.ids())
            self.assertEqual(sr["skipped_not_in_pool"], 1)
            self.assertNotIn(victim_s, [x for x in []], "noop")
            after_series = store.load_snapshots_for_range(t0 - 10, later + 10)
            self.assertEqual(len(after_series.get(victim_s, [])), victim_before_series_len, "exited article must not get new snapshot")

            # Historical article basic info and history rollup still queryable
            hist = store.get_article_history_local(victim)
            self.assertIsNotNone(hist)
            self.assertIn(victim_s, store.load_all_articles())

            # deleted/dead articles excluded from pool
            for x in cands_later[:10]:
                x["deleted"] = True
            r3 = pool.update_from_candidates(cands_later, {"topstories": []}, later)
            self.assertEqual(r3["stats"]["excluded_deleted_or_dead"], 10)
            for x in cands_later[:10]:
                self.assertNotIn(str(x["id"]), pool.ids())


class CommentDedupAndStatusTest(unittest.TestCase):
    def test_comment_global_dedup_thread_merge_and_status_distinction(self):
        policy = load_data_policy()
        with tempfile.TemporaryDirectory() as tmp:
            store = DataRepoStore(Path(tmp) / "drepo", policy)
            t0 = 1767200000
            c_base = {"author": "u", "text": "hello world", "time": t0 - 10, "depth": 0, "kids": [], "deleted": False, "dead": False}

            # Story A fetch gets comment 501; then HN merge moves comment 501 into Story B -> must NOT duplicate text
            r1 = store.record_comment_fetches(t0, [{
                "story_id": 100, "story_descendants": 10, "top_kids": [501, 502],
                "comments": [{"id": 501, "parent": 100, **c_base}, {"id": 502, "parent": 100, **c_base}],
                "failed_count": 0, "priority_reason": "test",
            }])
            self.assertEqual(r1["new_comments_stored"], 2)

            r2 = store.record_comment_fetches(t0 + 3600, [
                {"story_id": 200, "story_descendants": 5, "top_kids": [501], "comments": [{"id": 501, "parent": 200, **c_base}], "failed_count": 0, "priority_reason": "merge"},
                {"story_id": 201, "story_descendants": 0, "top_kids": [], "comments": [], "failed_count": 0},
                {"story_id": 202, "story_descendants": 50, "top_kids": [888, 889], "comments": [], "failed_count": 5},
                {"story_id": 203, "story_descendants": 20, "top_kids": [901], "comments": [{"id": 901, "parent": 203, **c_base}], "failed_count": 4},
            ])
            self.assertEqual(r2["new_comments_stored"], 1)  # only 901 is new; 501 skipped as duplicate
            self.assertEqual(r2["duplicate_comment_ids_skipped"], 1)

            cs_doc = store.assemble_story_comments(200)
            self.assertEqual(cs_doc["stored_comment_count"], 1)

            # Read raw shard fetches to verify status and coverage semantics
            all_fetches = {}
            for p in store._all_comment_files():
                d = json.loads(p.read_text())
                for sid, arr in d["fetches"].items():
                    all_fetches[sid] = arr[-1]

            self.assertEqual(all_fetches["201"]["status"], "no_comments")
            self.assertEqual(all_fetches["201"]["stored_for_story_total"], 0)
            self.assertEqual(all_fetches["202"]["status"], "fetch_failed")
            self.assertIsNone(all_fetches["202"]["coverage_ratio"], "failed fetch coverage must be null, never zero")
            self.assertEqual(all_fetches["203"]["status"], "partial_failed")
            # Comment 501 stored once globally, tracks both story memberships
            all_cids = []
            for p in store._all_comment_files():
                d = json.loads(p.read_text())
                all_cids.extend(int(k) for k in d["comments"].keys())
            self.assertEqual(all_cids.count(501), 1)

            # Re-run identical record_comment_fetches with same t_now and payload -> idempotent fetch slots and no new comments
            store.reset_changed()
            r3 = store.record_comment_fetches(t0 + 3600, [
                {"story_id": 200, "story_descendants": 5, "top_kids": [501], "comments": [{"id": 501, "parent": 200, **c_base}], "failed_count": 0, "priority_reason": "merge"},
            ])
            self.assertEqual(r3["new_comments_stored"], 0)
            self.assertEqual(r3["duplicate_comment_ids_skipped"], 1)
            # Only comment-stats unchanged? fetch rec identical content -> _write_if_changed yields False on comment shard
            comment_shards_changed = [p for p in store.changed_paths() if p.startswith("comments/")]
            self.assertEqual(comment_shards_changed, [])


class LifecycleCleanupTest(unittest.TestCase):
    def test_cleanup_respects_retention_and_long_term_protection(self):
        policy = load_data_policy()
        with tempfile.TemporaryDirectory() as tmp:
            store = DataRepoStore(Path(tmp) / "drepo", policy)
            main_data = Path(tmp) / "main" / "data"
            ref = 1767200000  # fixed reference time

            def dstr(days_ago):
                from datetime import datetime, timedelta, timezone
                return (datetime.fromtimestamp(ref, tz=timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")

            # Comments: 31d old (delete), 29d old (keep)
            for label, ds, cid in (("old_c", dstr(31), 900), ("new_c", dstr(29), 901)):
                y, m, dd = ds.split("-")
                rel = f"comments/{y}/{m}/{dd}.json"
                store._put(rel, {"schema_version": 2, "date": ds, "fetches": {"1": []}, "comments": {str(cid): {"id": cid, "story_id": 1, "parent": 1}}})
            # Snapshots: 181d (delete), 179d (keep)
            for label, ds in (("old_s", dstr(181)), ("new_s", dstr(179))):
                y, m, dd = ds.split("-")
                rel = f"snapshots/{y}/{m}/{dd}.json"
                store._put(rel, {"schema_version": 2, "date": ds, "fields": [], "series": {"1": [[ref - 181 * 86400 if ds == dstr(181) else ref - 179 * 86400, 10, 5, 2]]}})
            # Daily rankings: 181d (delete), 10d (keep)
            for label, ds in (("old_r", dstr(181)), ("new_r", dstr(10))):
                y, m, dd = ds.split("-")
                store._put(f"rankings/daily/{y}/{m}/{dd}.json", {"schema_version": 2, "date": ds, "generated_at": ref, "boards": {"composite": []}})
            # Long-term daily stats 400 days old inside monthly file (never delete)
            old_daily_ds = dstr(400)
            y, m, _ = old_daily_ds.split("-")
            store._put(f"daily/{y}/{m}.json", {"schema_version": 2, "month": f"{y}-{m}", "days": {old_daily_ds: {"date": old_daily_ds, "story_count": 12}}})
            store.save_articles({"1": {"id": 1, "title": "ancient", "story_created_at": ref - 400 * 86400, "categories": ["rust"]}}, ref)
            store.upsert_article_histories(None, ref)
            # Inject an out-of-window point directly into article-history bucket to test series trim
            b_rel = f"article-history/{y}/{m}/bucket-01.json"
            # Article id 1 -> bucket 1
            b_path = store._abs(b_rel)
            if b_path.exists():
                bdoc = json.loads(b_path.read_text())
                bdoc["stories"]["1"]["series"] = [[ref - 181 * 86400, 5, 2], [ref - 86400, 10, 3]]
                b_path.write_text(json.dumps(bdoc))

            # Main recent >7d cleanup
            (main_data / "recent" / "snapshots").mkdir(parents=True)
            (main_data / "recent" / "snapshots" / f"{dstr(9)}.json").write_text('{"series":{}}')

            store.update_manifest(updated_by="test_setup")

            # Dry run: nothing deleted
            dry = execute_cleanup(store, ref_ts=ref, main_data_dir=main_data, dry_run=True)
            self.assertEqual(len(list(store._abs("comments").rglob("*.json"))), 2)

            res = execute_cleanup(store, ref_ts=ref, main_data_dir=main_data, dry_run=False)
            self.assertTrue(res["post"]["manifest_ok"])
            self.assertTrue(res["post"]["protected_files_intact"])
            self.assertEqual(res["post"]["deleted_files_count"], 3)  # 1 comment + 1 snapshot + 1 ranking
            self.assertEqual(len(list(store._abs("comments").rglob("*.json"))), 1)
            self.assertEqual(len(list(store._abs("snapshots").rglob("*.json"))), 1)
            self.assertEqual(len(list(store._abs("rankings/daily").rglob("*.json"))), 1)

            # Long term files intact
            self.assertIn(old_daily_ds, store.load_daily_stats())
            self.assertIn("1", store.load_all_articles())
            self.assertEqual(len(list(store._abs("comment-stats").rglob("*.json"))), 0)

            hist = store.get_article_history_local(1)
            self.assertEqual(len(hist["series"]), 1)  # old point trimmed from rollup too
            self.assertFalse((main_data / "recent" / "snapshots" / f"{dstr(9)}.json").exists())

            # Check deleted paths absent from manifest, remaining present
            plan_paths = {f["path"] for f in res["plan"]["files"]}
            all_manifest_paths = set()
            root_m = json.loads(store._abs("manifest/index.json").read_text())
            for mrel in root_m["files_by_month_index"].values():
                md = json.loads(store._abs(mrel).read_text())
                for e in md["files"]:
                    all_manifest_paths.add(e["path"])
            self.assertTrue(plan_paths.isdisjoint(all_manifest_paths))


class AuthAndPolicyConfigTest(unittest.TestCase):
    def test_policy_central_values_and_token_missing_error(self):
        p = load_data_policy()
        self.assertEqual(p["comments"]["retention_days"], 30)
        self.assertEqual(p["snapshots"]["retention_days"], 180)
        self.assertEqual(p["tracking_pool"]["max_size"], 600)
        self.assertEqual(p["rankings"]["hourly_main_repo_retention_days"], 7)
        self.assertEqual(p["rankings"]["daily_data_repo_retention_days"], 180)

        with self.assertRaises(RuntimeError) as ctx:
            require_data_repo_token(env={}, required=True)
        self.assertIn("HN_DATA_REPO_TOKEN", str(ctx.exception))
        self.assertIsNone(require_data_repo_token(env={}, required=False))

        # CLI check-auth subprocess must exit non-zero with clear message when env missing
        import os
        env = {k: v for k, v in os.environ.items() if k != "HN_DATA_REPO_TOKEN"}
        proc = subprocess.run([sys.executable, "-m", "pipeline.hn_pulse.cli", "check-auth"], cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("HN_DATA_REPO_TOKEN", proc.stderr + proc.stdout)

        from unittest.mock import patch
        import os
        from pipeline.hn_pulse import config as cfg_mod
        env = {k: v for k, v in os.environ.items() if k != "HN_DATA_REPO_DIR"}
        with patch.dict(os.environ, env, clear=True), patch.object(cfg_mod, "ROOT", Path("/nonexistent-hn-pulse-root")):
            with self.assertRaises(ValueError) as dctx:
                resolve_data_repo_dir(None)
        self.assertIn("HN_DATA_REPO_DIR", str(dctx.exception))

    def test_workflows_share_concurrency_group(self):
        for fname in ("collect.yml", "daily.yml", "cleanup.yml"):
            p = ROOT / ".github" / "workflows" / fname
            if fname == "cleanup.yml" and not p.exists():
                self.fail("cleanup.yml missing")
            txt = p.read_text(encoding="utf-8")
            self.assertIn("group: hn-pulse-data", txt, f"{fname} must share hn-pulse-data concurrency group")


if __name__ == "__main__":
    unittest.main()
