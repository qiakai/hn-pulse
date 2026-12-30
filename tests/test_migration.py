import tempfile
import unittest
from pathlib import Path

from pipeline.hn_pulse.data_repo import DataRepoStore
from pipeline.hn_pulse.migrate import run_migration, verify_migration
from pipeline.hn_pulse.storage import Store, atomic_write_json


class MigrationTest(unittest.TestCase):
    def test_synthetic_legacy_migration_and_dedup_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "legacy-data"
            store = Store(legacy)
            t0 = 1767200000
            articles = {
                "101": {"id": 101, "title": "A", "url": "https://a.com", "by": "u", "time": t0, "story_created_at": t0, "score": 10, "descendants": 2, "kids_count": 2, "first_seen_at": t0, "last_seen_at": t0, "categories": ["rust"]},
                "102": {"id": 102, "title": "B", "url": "https://b.com", "by": "u", "time": t0 + 100, "story_created_at": t0 + 100, "score": 20, "descendants": 3, "kids_count": 2, "first_seen_at": t0, "last_seen_at": t0, "categories": ["go"]},
            }
            store.save_stories_batch(articles)
            store.append_snapshots(t0, {"101": (10, 2, 2), "102": (20, 1, 1)}, 1)
            store.append_snapshots(t0 + 3600, {"101": (15, 4, 3), "102": (25, 3, 2)}, 1)

            # Simulate HN thread merge: comment 900 present in two different story bundles on different shard dates
            atomic_write_json(legacy / "comments" / "2025-12-31.json", {
                "schema_version": 1, "date": "2025-12-31",
                "stories": {
                    "101": {
                        "updated_at": t0 + 3600, "story_descendants": 2, "top_kids_order": [900], "truncated": False,
                        "comments": [{"id": 900, "author": "a", "text": "once", "time": t0, "parent": 101, "kids": [], "depth": 0, "deleted": False, "dead": False}],
                    }
                },
            })
            atomic_write_json(legacy / "comments" / "2026-01-01.json", {
                "schema_version": 1, "date": "2026-01-01",
                "stories": {
                    "102": {
                        "updated_at": t0 + 4000, "story_descendants": 1, "top_kids_order": [900], "truncated": False,
                        "comments": [{"id": 900, "author": "a", "text": "once", "time": t0, "parent": 102, "kids": [], "depth": 0, "deleted": False, "dead": False}],
                    }
                },
            })

            dstore = DataRepoStore(Path(tmp) / "drepo")
            run_migration(legacy, dstore, t0 + 5000)
            res = verify_migration(legacy, dstore)
            self.assertTrue(res["all_passed"], res["checks"])
            self.assertEqual(res["post"]["article_count"], 2)
            self.assertEqual(res["post"]["snapshot_points_unique"], 4)
            self.assertEqual(res["post"]["unique_comment_ids_count"], 1)
            self.assertEqual(res["post"]["comment_storage_records"], 1)
            self.assertTrue(res["checks"]["manifest_consistent"])


if __name__ == "__main__":
    unittest.main()
