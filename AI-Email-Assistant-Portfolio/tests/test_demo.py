import unittest
from demo.engine import DemoStore, classify


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.store = DemoStore()

    def tearDown(self):
        self.store.close()

    def test_initial_state_and_counts(self):
        self.assertEqual(self.store.stats()["total"], 8)
        self.assertEqual(self.store.stats()["analyzed"], 0)
        self.store.analyze()
        self.assertEqual(self.store.stats()["analyzed"], 8)
        self.assertEqual(self.store.stats()["important"], 3)

    def test_priority_classification(self):
        self.assertEqual(classify("Urgent interview", "Please reply")[0], "High")
        self.assertEqual(classify("Newsletter", "Browse today's offers")[0], "Low")
        self.store.analyze()
        self.assertEqual(len(self.store.rows("High")), 3)

    def test_drafts_stay_local_and_review(self):
        self.store.analyze()
        result = self.store.generate_draft(1)
        self.assertIn("Thank you", result)
        self.assertEqual(self.store.stats()["drafts"], 1)
        self.assertIsNone(self.store.generate_draft(3))
        self.store.mark_reviewed(1)
        self.assertEqual(self.store.stats()["reviewed"], 1)

    def test_reanalysis_does_not_duplicate_data(self):
        self.store.analyze()
        self.store.generate_draft(1)
        self.store.analyze()
        self.assertEqual(self.store.stats()["total"], 8)
        self.assertEqual(self.store.stats()["drafts"], 1)


if __name__ == "__main__":
    unittest.main()
