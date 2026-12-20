import importlib.util
import unittest


class RepairRankingTest(unittest.TestCase):
    def test_loss_respects_first_check_and_semantics_of_reference(self):
        from dataguard.repair_ranking import loss
        self.assertEqual(loss(False, "amount", 100, 100), 1)
        self.assertEqual(loss(True, "amount", 105, 100), .05)
        self.assertEqual(loss(True, "amount", 95, 100), .05)
        self.assertEqual(loss(True, "amount", 1, 0), 1)
        self.assertEqual(loss(True, "account", "01", "1"), 1)
        self.assertEqual(loss(True, "journal", 0, 0), 0)
        self.assertEqual(loss(True, "journal", 1, 0), 1)
        self.assertIsNone(loss(True, "amount", 100, None))
        self.assertIsNone(loss(None, "journal", 0, 0))

    def test_abstain_without_choices_or_representative_history(self):
        from dataguard.repair_ranking import rank
        self.assertIsNone(rank([], ["a", "b"], 3))
        self.assertIsNone(rank([("a", 3, 0)] * 100, ["a", "b"], 3))
        self.assertIsNone(rank([("a", 3, 0)] * 100, ["a"], 3))
        self.assertIsNone(rank([("a", 3, 0), ("b", 3, 1)] * 80, ["a", "b"], 3))

    @unittest.skipUnless(importlib.util.find_spec("sklearn"), "Optional ML dependencies")
    def test_context_can_beat_best_constant_choice_on_later_cases(self):
        from dataguard.repair_ranking import rank
        history = [("a", 1, 0), ("b", 1, 1), ("a", 50, 1), ("b", 50, 0)] * 60
        self.assertEqual(rank(history, ["a", "b"], 1), ["a", "b"])
        self.assertEqual(rank(history, ["a", "b"], 50), ["b", "a"])
        self.assertIsNone(rank(history, ["a", "b"], 50000))


class RepairHistoryTest(unittest.TestCase):
    def test_existing_journal_history_survives_startup_and_has_no_invented_currency(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from dataguard.workspace import State

        with TemporaryDirectory() as root:
            path = Path(root) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE repair_history (
                    connection_id INTEGER, version INTEGER, table_name TEXT, strategy TEXT, removed INTEGER,
                    first_check TEXT, checked_at INTEGER, observed_loss REAL, PRIMARY KEY(connection_id, version));
                INSERT INTO repair_history VALUES (1, 2, 'book', 'journal_dedup', 3, 'passed', 100, 0);
            """)
            db.close()
            State(path)
            with State(path).transaction() as db:
                row = db.execute("SELECT removed,filled,currency,currency_basis,first_check FROM repair_history").fetchone()
            self.assertEqual(row, (3, 0, None, None, "passed"))
