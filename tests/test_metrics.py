import unittest

from pipeline.hn_pulse.metrics import compute_story_metrics


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "sustained_window_hours": 3,
            "sustained_min_comment_delta": 10,
            "sustained_min_points_delta": 20,
            "sustained_min_windows_observed": 2,
            "sustained_min_active_windows": 2,
        }

    def test_window_growth_exact_baselines(self):
        t0 = 1700000000
        series = [
            [t0, 100, 20, 5],
            [t0 + 3600, 130, 35, 8],
            [t0 + 6 * 3600, 220, 90, 20],
            [t0 + 18 * 3600, 300, 150, 30],
            [t0 + 24 * 3600, 360, 190, 40],
        ]
        st = {"id": 1, "score": 360, "descendants": 190, "kids_count": 40, "story_created_at": t0 - 100, "last_seen_at": t0 + 24 * 3600}
        m = compute_story_metrics(st, series, self.cfg)
        # anchor = t0+24h; last snapshot <= anchor-1h is t0+18h (5h gap > 0.5h tolerance) -> no estimation
        self.assertIsNone(m["comment_growth"]["1h"]["value"])
        self.assertEqual(m["comment_growth"]["1h"]["reason"], "insufficient_history")
        self.assertEqual(m["points_growth"]["6h"]["value"], 60)
        self.assertEqual(m["points_growth"]["24h"]["value"], 260)
        self.assertEqual(m["comment_growth"]["24h"]["value"], 170)
        self.assertEqual(m["top_level_count"], 40)
        self.assertAlmostEqual(m["comments_per_point"], 190 / 360, places=3)

    def test_window_1h_available_with_close_baseline(self):
        t0 = 1700000000
        series = [[t0, 100, 20, 5], [t0 + 3500, 110, 28, 6], [t0 + 7200, 150, 60, 9]]
        st = {"id": 9, "score": 150, "descendants": 60, "kids_count": 9, "story_created_at": t0 - 100, "last_seen_at": t0 + 7200}
        m = compute_story_metrics(st, series, self.cfg)
        # anchor-1h = t0+3600, baseline t0+3500 (within 100s tolerance) -> C delta = 60 - 28 = 32
        self.assertEqual(m["comment_growth"]["1h"]["value"], 32)
        self.assertEqual(m["points_growth"]["1h"]["value"], 40)

    def test_rate_window_and_insufficient_span(self):
        t0 = 1700000000
        short_series = [[t0, 10, 2, 1], [t0 + 1200, 20, 5, 2]]
        st = {"id": 2, "score": 20, "descendants": 5, "kids_count": 2, "story_created_at": t0, "last_seen_at": t0 + 1200}
        m_short = compute_story_metrics(st, short_series, self.cfg)
        self.assertIsNone(m_short["points_per_hour"])
        self.assertIsNone(m_short["rate_window"])

        long_series = [[t0 + i * 1800, 100 + i * 10, 20 + i * 2, 5] for i in range(9)]
        m_long = compute_story_metrics({**st, "score": long_series[-1][1], "descendants": long_series[-1][2]}, long_series, self.cfg)
        self.assertIsNotNone(m_long["comments_per_hour"])
        self.assertIn(m_long["rate_window"], ("last_6h", "since_first_seen"))

    def test_sustained_windows(self):
        t0 = 1700000000
        series = [[t0 + h * 3600, 50 + h * 15, 10 + h * 8, 4] for h in range(25)]
        st = {"id": 3, "score": series[-1][1], "descendants": series[-1][2], "kids_count": 4, "story_created_at": t0, "last_seen_at": t0 + 24 * 3600}
        m = compute_story_metrics(st, series, self.cfg)
        self.assertGreaterEqual(m["sustained"]["windows_observed"], 2)
        self.assertTrue(m["sustained"]["qualifies"])
        self.assertGreaterEqual(m["sustained"]["active_windows"], 2)

    def test_negative_growth_preserved(self):
        t0 = 1700000000
        series = [[t0, 500, 100, 10], [t0 + 3600, 450, 95, 10]]
        st = {"id": 4, "score": 450, "descendants": 95, "kids_count": 10, "story_created_at": t0 - 7200, "last_seen_at": t0 + 3600}
        m = compute_story_metrics(st, series, self.cfg)
        self.assertEqual(m["points_growth"]["1h"]["value"], -50)
        self.assertEqual(m["comment_growth"]["1h"]["value"], -5)


if __name__ == "__main__":
    unittest.main()
