import unittest

from pipeline.hn_pulse.categories import CategoryMatcher


class CategoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = CategoryMatcher()

    def test_ai_is_not_ai_agent(self):
        cats, kw = self.m.classify("A new AI model benchmark with LLM inference speedups")
        self.assertIn("ai-llm", cats)
        self.assertNotIn("ai-agent", cats)
        self.assertTrue(kw["ai-llm"])

    def test_ai_agent_positive(self):
        cats, kw = self.m.classify("Building reliable AI agents for coding workflows")
        self.assertIn("ai-agent", cats)
        self.assertIn("ai-llm", cats) if "AI" in "AI" else None
        self.assertTrue(any("agent" in x.lower() for x in kw["ai-agent"]))

    def test_go_false_positive_avoided(self):
        cats1, _ = self.m.classify("Let's go for a walk and go home")
        self.assertNotIn("go", cats1)
        cats2, _ = self.m.classify("Goroutine scheduler internals in Go")
        self.assertIn("go", cats2)
        cats3, _ = self.m.classify("A distributed database written in Go")
        self.assertIn("go", cats3)
        self.assertIn("databases", cats3)

    def test_case_normalization_and_multi_label(self):
        cats, _ = self.m.classify("RUST meets Python on LINUX kernels")
        for cid in ("rust", "python", "linux"):
            self.assertIn(cid, cats)

    def test_other_fallback(self):
        cats, kw = self.m.classify("Zzzqxwv unrelated gibberish 12345")
        self.assertEqual(cats, ["other"])
        self.assertEqual(kw, {})


if __name__ == "__main__":
    unittest.main()
