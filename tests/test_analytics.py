import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.hn_pulse import analytics
from pipeline.hn_pulse.categories import CategoryMatcher
from pipeline.hn_pulse.config import load_collector_config
from pipeline.hn_pulse.storage import Store, utc_date_str


class AnalyticsTest(unittest.TestCase):
    def test_leaderboards_and_export_consistency(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "data")
            pub = Path(tmp) / "public" / "data"
            cfg = load_collector_config()
            cfg["high_discussion_min_comments"] = 20
            matcher = CategoryMatcher()

            t_now = 1767250000
            t0 = t_now - 26 * 3600
            snaps = {}
            stories = {}
            for i in range(1, 6):
                sid = str(2000 + i)
                # story 1 has massive comment growth; story 5 has high discussion ratio
                c0 = 10 if i == 1 else 50
                c_now = c0 + (200 if i == 1 else 10 * i)
                p_now = 500 if i != 5 else 40
                p0 = p_now - 100
                stories[sid] = {
                    "id": int(sid), "title": f"Rust database story {i}", "url": f"https://ex.com/{i}",
                    "by": "bob", "time": t0 - 100, "story_created_at": t0 - 100, "type": "story",
                    "score": p_now, "descendants": c_now, "kids_count": 10,
                    "first_seen_at": t0, "last_seen_at": t_now,
                    "categories": ["rust", "databases"], "matched_keywords": {"rust": ["rust"]},
                }
                snaps[sid] = [(t0, p0, c0, 5), (t_now - 6 * 3600, p0 + 40, c0 + 30, 8), (t_now, p_now, c_now, 10)]

            store.save_stories_batch(stories)
            store.append_snapshots(t0, {k: (v[0][1], v[0][2], v[0][3]) for k, v in snaps.items()}, 1)
            # append mid and end snapshots manually with store API respecting min interval
            store.append_snapshots(t_now - 6 * 3600, {k: (v[1][1], v[1][2], v[1][3]) for k, v in snaps.items()}, 1)
            store.append_snapshots(t_now, {k: (v[2][1], v[2][2], v[2][3]) for k, v in snaps.items()}, 1)
            store.save_state({
                "last_success_at": t_now, "last_run_status": "ok",
                "last_run_story_ids": [int(k) for k in stories.keys()],
                "topstories_ids": [],
            })

            with patch.object(analytics, "PUBLIC_DATA_DIR", pub):
                dash = analytics.run_analytics(store, cfg, matcher, online_algolia=False, write_draw=False)

            import json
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

            # Scatter and index consistency
            idx_map = {s["id"]: s for s in idx["stories"]}
            for pt in dash["scatter_points"]:
                self.assertEqual(pt["points"], idx_map[pt["id"]]["points"])
                self.assertEqual(pt["comments"], idx_map[pt["id"]]["comments"])

            # Category stats consistency with entries
            rust_cat = next(c for c in dash["category_stats"] if c["id"] == "rust")
            self.assertEqual(rust_cat["story_count"], 5)
            self.assertAlmostEqual(rust_cat["avg_points"], sum(s["points"] for s in idx["stories"] if "rust" in s["categories"]) / 5, places=1)

            # Detail bundles exist and match leaderboard entries
            detail1 = json.loads((pub / "stories" / "2001.json").read_text(encoding="utf-8"))
            self.assertEqual(detail1["story"]["points"], idx_map[2001]["points"])
            self.assertEqual(len(detail1["series"]), 3)


if __name__ == "__main__":
    unittest.main()
