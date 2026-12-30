import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.hn_pulse import analytics
from pipeline.hn_pulse.categories import CategoryMatcher
from pipeline.hn_pulse.config import load_collector_config, load_data_policy
from pipeline.hn_pulse.data_repo import DataRepoStore
from pipeline.hn_pulse.storage import Store


class AnalyticsTest(unittest.TestCase):
    def test_leaderboards_and_export_consistency(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_store = Store(Path(tmp) / "main" / "data")
            data_store = DataRepoStore(Path(tmp) / "drepo")
            latest_dir = Path(tmp) / "main" / "data" / "latest"
            pub = Path(tmp) / "public" / "data"
            cfg = load_collector_config()
            cfg["high_discussion_min_comments"] = 20
            policy = load_data_policy()
            matcher = CategoryMatcher()

            import time as _time
            t_now = int(_time.time())
            t0 = t_now - 26 * 3600
            stories = {}
            snap_values = {}
            mid_values = {}
            for i in range(1, 6):
                sid = str(2000 + i)
                c0 = 10 if i == 1 else 50
                c_now = c0 + (200 if i == 1 else 10 * i)
                p_now = 500 if i != 5 else 40
                p0 = p_now - 100
                stories[sid] = {
                    "id": int(sid), "title": f"Rust database story {i}", "url": f"https://ex.com/{i}",
                    "by": "bob", "time": t0 - 100, "story_created_at": t0 - 100, "type": "story",
                    "score": p_now, "descendants": c_now, "kids_count": 10,
                    "first_seen_at": t0, "last_seen_at": t_now, "latest_score": p_now, "latest_descendants": c_now,
                    "latest_top_kids_count": 10, "in_tracking_pool": True,
                    "categories": ["rust", "databases"], "matched_keywords": {"rust": ["rust"]},
                }
                snap_values[sid] = (p_now, c_now, 10)
                mid_values[sid] = (p0 + 40, c0 + 30, 8)

            data_store.save_articles(stories, t_now)
            data_store.append_snapshots(t0, {k: (v[0] - 100 if False else 400, stories[k]["descendants"] - 50, 5) for k, v in snap_values.items()}, 1)
            data_store.append_snapshots(t_now - 6 * 3600, mid_values, 1)
            data_store.append_snapshots(t_now, snap_values, 1)
            main_store.save_state({
                "last_success_at": t_now, "last_run_status": "ok",
                "last_run_story_ids": [int(k) for k in stories.keys()],
                "topstories_ids": [],
            })

            with patch.object(analytics, "PUBLIC_DATA_DIR", pub):
                dash = analytics.run_analytics(
                    store=main_store, cfg=cfg, matcher=matcher, online_algolia=False, write_draw=False,
                    data_store=data_store, main_latest_dir=latest_dir, policy=policy, mode="hourly", write_to_public=True,
                )
                exp = analytics.export_public_data(store=main_store, latest_dir=latest_dir)

            disk_dash = json.loads((pub / "dashboard.json").read_text(encoding="utf-8"))
            idx = json.loads((pub / "stories-index.json").read_text(encoding="utf-8"))

            self.assertEqual(dash, disk_dash)
            top_growth = dash["boards"]["comment_growth"]["6h"]
            self.assertTrue(top_growth)
            self.assertEqual(top_growth[0]["id"], 2001)
            self.assertEqual(top_growth[0]["comment_growth_6h"], 170)
            self.assertEqual(top_growth, sorted(top_growth, key=lambda e: e["comment_growth_6h"], reverse=True))

            hd = dash["boards"]["high_discussion"]
            self.assertTrue(hd)
            self.assertEqual(hd[0]["id"], 2005)

            idx_map = {s["id"]: s for s in idx["stories"]}
            for pt in dash["scatter_points"]:
                self.assertEqual(pt["points"], idx_map[pt["id"]]["points"])
                self.assertEqual(pt["comments"], idx_map[pt["id"]]["comments"])

            rust_cat = next(c for c in dash["category_stats"] if c["id"] == "rust")
            self.assertEqual(rust_cat["story_count"], 5)
            self.assertAlmostEqual(rust_cat["avg_points"], sum(s["points"] for s in idx["stories"] if "rust" in s["categories"]) / 5, places=1)

            hist = data_store.get_article_history_local(2001)
            self.assertIsNotNone(hist)
            self.assertEqual(len(hist["series"]), 3)
            # No heavy prebuilt story directories in public output
            self.assertFalse((pub / "stories").exists())
            self.assertTrue((pub / "history-config.json").exists())
            self.assertEqual(exp["stories_count"], 5)

            # Manifest must match data repo files after analytics upserts
            vm = data_store.verify_manifest()
            self.assertTrue(vm["ok"], vm["issues"])


if __name__ == "__main__":
    unittest.main()
