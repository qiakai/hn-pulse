import json
import tempfile
import unittest
from pathlib import Path

from pipeline.hn_pulse.storage import Store


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_idempotency_and_interval(self):
        t0 = 1767225600  # 2026-01-01 00:00:00 UTC
        r1 = self.store.append_snapshots(t0, {"101": (10, 2, 1)}, min_interval_sec=900)
        self.assertEqual(r1["added"], 1)

        # Same timestamp re-run updates same slot, no duplicate
        r2 = self.store.append_snapshots(t0, {"101": (12, 3, 1)}, min_interval_sec=900)
        self.assertEqual(r2["added"], 0)
        self.assertEqual(r2["updated_same_ts"], 1)

        # Within interval -> skipped
        r3 = self.store.append_snapshots(t0 + 600, {"101": (15, 4, 1)}, min_interval_sec=900)
        self.assertEqual(r3["skipped_interval"], 1)

        # After interval -> appended
        r4 = self.store.append_snapshots(t0 + 3600, {"101": (20, 6, 2)}, min_interval_sec=900)
        self.assertEqual(r4["added"], 1)

        # Cross-midnight merge reads yesterday too
        t_late = t0 + 86300  # 23:58:20 UTC
        self.store.append_snapshots(t_late, {"101": (25, 8, 2)}, min_interval_sec=900)
        t_next_day = t0 + 87000  # next day 00:10 UTC, 700s later
        r5 = self.store.append_snapshots(t_next_day, {"101": (30, 9, 2)}, min_interval_sec=900)
        self.assertEqual(r5["skipped_interval"], 1)

        merged = self.store.load_snapshots_for_range(t0, t_next_day + 10)
        times = [p[0] for p in merged["101"]]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), len(set(times)))
        self.assertEqual(times[0], t0)

    def test_retention_and_non_overwrite(self):
        t_old = 1700000000
        self.store.append_snapshots(t_old, {"1": (1, 1, 0)}, min_interval_sec=1)
        removed = self.store.cleanup_old_snapshots(10, t_old + 20 * 86400)
        self.assertTrue(removed)
        self.assertEqual(list(self.store.snapshots_dir.glob("*.json")), [])

    def test_corrupt_json_never_silently_overwritten_on_read(self):
        p = self.store.meta_dir / "state.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{broken json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.store.load_state()


if __name__ == "__main__":
    unittest.main()
