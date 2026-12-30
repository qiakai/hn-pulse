import tempfile
import unittest
from pathlib import Path

from pipeline.hn_pulse.collector import CollectionFatalError, collect_stories
from pipeline.hn_pulse.comments import fetch_comment_tree, merge_comment_bundle
from pipeline.hn_pulse.data_repo import DataRepoStore
from pipeline.hn_pulse.storage import Store


class FakeClient:
    def __init__(self, items, fail_feeds=()):
        self.items = items
        self.fail_feeds = set(fail_feeds)
        self.stats = {"requests_total": 0, "requests_failed": 0, "retries_total": 0, "status_counts": {}}

    def get_json(self, url, params=None, timeout_sec=None):
        self.stats["requests_total"] += 1
        for f in self.fail_feeds:
            if url.endswith(f"/{f}.json"):
                raise RuntimeError(f"simulated outage for {f}")
        for sid, item in self.items.items():
            if url.endswith(f"/item/{sid}.json"):
                return item
        if url.endswith(".json") and "/item/" not in url:
            return list(self.items.keys())
        return None


class ResilienceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "main-data")
        self.data_store = DataRepoStore(Path(self.tmp.name) / "drepo")
        self.now = 1767250000
        self.items = {}
        for i in range(1, 31):
            sid = 1000 + i
            self.items[sid] = {
                "id": sid, "title": f"Python Rust test story {i}", "url": f"https://example.com/{i}",
                "by": "alice", "time": self.now - 3600, "type": "story", "score": 50 + i,
                "descendants": i, "kids": [], "text": "",
            }

    def tearDown(self):
        self.tmp.cleanup()

    def test_fatal_outage_preserves_previous_data(self):
        ok_client = FakeClient(self.items)
        collect_stories(mode="hourly", store=self.store, data_store=self.data_store, client=ok_client, t_now=self.now, enable_comments=False)
        articles_before = self.data_store.load_all_articles()
        snaps_before = self.data_store.load_all_snapshot_series()

        bad_client = FakeClient(self.items, fail_feeds=("topstories", "beststories", "newstories", "askstories", "showstories"))
        with self.assertRaises(CollectionFatalError):
            collect_stories(mode="hourly", store=self.store, data_store=self.data_store, client=bad_client, t_now=self.now + 3600, enable_comments=False)

        self.assertEqual(self.data_store.load_all_articles(), articles_before)
        self.assertEqual(self.data_store.load_all_snapshot_series(), snaps_before)
        state = self.store.load_state()
        self.assertEqual(state["last_run_status"], "failed")
        self.assertEqual(state["last_success_at"], self.now)
        self.assertGreaterEqual(state["consecutive_failures"], 1)

    def test_comment_tree_bounds_and_history_merge(self):
        raw_tree = {
            10: {"id": 10, "by": "u1", "time": 100, "text": "root A", "kids": [11, 12], "parent": 999},
            11: {"id": 11, "by": "u2", "time": 101, "text": "child of 10", "kids": [13], "parent": 10},
            12: {"id": 12, "deleted": True, "kids": [], "parent": 10},
            13: {"id": 13, "by": "u3", "time": 102, "text": "<p>deep <b>reply</b></p>", "kids": [14], "parent": 11},
            14: {"id": 14, "by": "u4", "time": 103, "text": "too deep", "kids": [], "parent": 13},
        }

        class C:
            stats = {}

            def get_json(self, url, params=None, timeout_sec=None):
                cid = int(url.rsplit("/", 1)[1].split(".")[0])
                return raw_tree.get(cid)

        res = fetch_comment_tree(999, [10], C(), "http://fake", max_comments=10, max_depth=2, time_budget_sec=10, workers=4)
        ids = [c["id"] for c in res["ordered_comments"]]
        self.assertEqual(ids, [10, 11, 13, 12])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["failed_count"], 0)
        self.assertEqual(res["ordered_comments"][2]["text"], "deep reply")
        deleted_node = [c for c in res["ordered_comments"] if c["id"] == 12][0]
        self.assertTrue(deleted_node["deleted"])
        self.assertEqual(deleted_node["depth"], 1)

        b1 = merge_comment_bundle(None, 999, [10], 50, 200, 50, res)
        res2 = fetch_comment_tree(999, [], C(), "http://fake", max_comments=5, max_depth=1, time_budget_sec=10, workers=2)
        b2 = merge_comment_bundle(b1, 999, [], 50, 300, 50, res2)
        self.assertEqual(b2["fetched_count"], b1["fetched_count"])
        self.assertEqual(b2["top_kids_order"], [10])


if __name__ == "__main__":
    unittest.main()
