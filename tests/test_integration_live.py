import os
import unittest

from pipeline.hn_pulse.config import load_collector_config
from pipeline.hn_pulse.http_client import HttpClient


@unittest.skipUnless(os.environ.get("HN_PULSE_LIVE_TESTS") == "1", "set HN_PULSE_LIVE_TESTS=1 for live HN API tests")
class LiveApiTest(unittest.TestCase):
    def test_live_top_and_story_and_comment(self):
        cfg = load_collector_config()
        client = HttpClient(user_agent=cfg["user_agent"], timeout_sec=cfg["request_timeout_sec"], max_retries=2)
        base = cfg["api_base"].rstrip("/")
        top = client.get_json(f"{base}/topstories.json")
        self.assertIsInstance(top, list)
        self.assertGreater(len(top), 100)
        story = client.get_json(f"{base}/item/{top[0]}.json")
        self.assertEqual(story["id"], top[0])
        self.assertIn("score", story)
        if story.get("kids"):
            c = client.get_json(f"{base}/item/{story['kids'][0]}.json")
            self.assertIsNotNone(c)
            self.assertEqual(c["id"], story["kids"][0])


if __name__ == "__main__":
    unittest.main()
