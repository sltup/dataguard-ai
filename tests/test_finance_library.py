import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dataguard.finance_library import search, build
from dataguard.finance_controls import evaluate


class OfflineLibraryTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_cards_without_database(self):
        for question, text, framework in (
            ("Как проверить строку 1600 баланса?", "1600 = 1100 + 1200", "minfin"),
            ("НДС раздел 3 строка 190", "190 = 120 + 130", "fns"),
            ("0503737 строка 450 графа 9", "450_c9 = 010_c9 − 200_c9", "minfin"),
            ("Минфин 23-01-12/111739", "ГАДБ", "minfin"),
            ("Минфин 33н", "0503737", "minfin"),
        ):
            with self.subTest(question=question):
                facts = search(question, self.root)
                self.assertTrue(facts)
                self.assertIn(text, facts[0]["summary"])
                self.assertIn("DataGuard",facts[0]["clause"])
                self.assertEqual(facts[0]["framework"],framework)
        for q in ["ЦБ РФ НДС", "Basel баланс", "НДС строка 999", "Минфин приказ 999н", "ФСБУ 99/2000"]:
            self.assertFalse(search(q, self.root),q)

    def test_never_substitute_a_generic_match_for_an_exact_line(self):
        data = "строка 120 налог налог\nБАЛАНС (актив) | 1600".encode()
        (self.root/"fsbu.txt").write_bytes(data)
        build(self.root, {"fsbu":hashlib.sha256(data).hexdigest()})
        facts = search("ФСБУ 4/2023 строка 1600 налог", self.root)
        self.assertIn("БАЛАНС",facts[0]["summary"])
        self.assertIn("строка снимка 2",facts[0]["clause"])
        self.assertTrue(any("1100 + 1200" in f["summary"] for f in facts))
        self.assertFalse(search("ФСБУ баланс строка 9999",self.root))

    def test_new_fields_need_new_confirmation(self):
        row = dict(entity_id="a",date="2025-12-31",r1600=100,r1700=100)
        args = ("commercial","balance",row["date"])
        first = evaluate([row],*args)
        next_run = evaluate([dict(row,r1100=0,r1200=0)],*args,baseline=first["baseline"])
        self.assertEqual(next_run["status"],"unknown")
        self.assertFalse(next_run["checks"])

    def test_section_limits_and_natural_questions(self):
        for question, text in (
            ("Как проверить строку 2400 финансовых результатов?", "2400 = 2300"),
            ("НДС раздел 3 строка 190", "190 = 120"),
            ("ФСБУ 4/2023 строка 2100", "2100 = 2110"),
        ):
            with self.subTest(question=question):
                facts = search(question, self.root)
                self.assertTrue(facts)
                self.assertIn(text, facts[0]["summary"])
        self.assertFalse(search("НДС раздел 8 строка 190", self.root))
        self.assertFalse(search("НДС раздел 3 строка 190 графа 6", self.root))

    @unittest.skipUnless(Path("var/finance/library.sqlite3").is_file(), "Local text archive")
    def test_actual_snapshot_anchors(self):
        for question, anchor in (("НДС раздел 3 строка 190","38.20."),
                                 ("0503737 строка 450 графа 9","40. По строке 450"),
                                 ("ФСБУ 4/2023 строка 1600","БАЛАНС (актив)")):
            with self.subTest(question=question):
                snippets = [x for x in search(question) if "sha256" in x]
                self.assertIn(anchor,snippets[0]["summary"])
