import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dataguard.regulations import assess, lookup
from dataguard.regulatory_index import DOCUMENTS, build, download, extract, search_pages


class RegulationsTest(unittest.TestCase):
    def results(self, scope, fields, day="2026-11-30"):
        return {f["code"]: f for f in assess(scope, day, fields)}

    def test_license_is_material_and_no_rounding_before_comparison(self):
        fields = {"H6": "23", "Н1.0": "7,99999", "Н1.2": "6", "N3": 50}
        basic = self.results("basic", fields)
        universal = self.results("universal", fields)
        self.assertEqual(set(basic), {"Н1.0", "Н1.2", "Н3", "Н6", "Н25"})
        self.assertEqual(basic["Н6"]["margin_pp"], "-3")
        self.assertEqual(basic["Н6"]["status"], "outside")
        self.assertIn("221-И", basic["Н6"]["document"])
        self.assertEqual(universal["Н6"]["margin_pp"], "2")
        self.assertEqual(universal["Н6"]["status"], "within")
        self.assertEqual(universal["Н1.0"]["margin_pp"], "-0.00001")
        self.assertEqual(basic["Н1.2"]["status"], "within")
        self.assertEqual(basic["Н3"]["status"], "within")
        self.assertEqual(basic["Н25"]["status"], "missing")
        self.assertEqual(universal["Н4"]["limit_pct"], "120")
        self.assertTrue(all(f["url"].startswith("https://www.cbr.ru/") and f["clause"] for f in basic.values()))

    def test_scopes_and_bad_input(self):
        invalid = self.results("basic", {"Н6": 23, "N6": 12, "Н3": "NaN", "Н25": True, "Н1.0": "8%"})
        self.assertEqual({f["status"] for f in invalid.values()}, {"invalid", "missing"})
        self.assertEqual(invalid["Н6"]["status"], "invalid")
        for day in ("2025-12-31", "2026-12-19", "2026-02-29"):
            with self.assertRaises(ValueError):
                self.results("basic", {}, day)
        with self.assertRaises(ValueError):
            self.results("other", {})
        single = self.results("systemic", {"Н27": 99, "Н29": 100})
        self.assertEqual(single["Н27"]["status"], "outside")
        self.assertNotIn("Н26", single)
        self.assertNotIn("Н29", self.results("universal", {}))
        self.assertEqual(set(self.results("systemic_group", {})) - set(self.results("group", {})), {"Н26", "Н28"})
        group = self.results("group", {"Н21": 26})
        self.assertNotIn("Н6", group)
        self.assertEqual(group["Н21"]["margin_pp"], "-1")
        basel = self.results("basel", {"CET1": 4.5, "LCR": 98, "LEX": 16, "LEX_GSIB": 16})
        self.assertEqual(basel["CET1"]["margin_pp"], "0")
        self.assertEqual(basel["LCR"]["status"], "review")
        self.assertEqual(basel["LEX"]["status"], "within")
        self.assertEqual(basel["LEX_GSIB"]["status"], "outside")
        self.assertTrue(all(f["url"].startswith("https://www.bis.org/") for f in basel.values()))

    def test_reference_distinguishes_sources_and_does_not_invent_thresholds(self):
        facts = lookup("Какой лимит Н6?")
        self.assertEqual({f["limit_pct"] for f in facts if f["kind"] == "regulation"}, {"20", "25"})
        self.assertEqual(lookup("Н999999"), [])
        self.assertEqual(lookup("ликвидность Н6 базовая лицензия")[0]["limit_pct"], "20")

    def test_exact_document_and_clause_queries_and_no_unrelated_limits(self):
        self.assertEqual([r["limit_pct"] for r in lookup("Н6 по 221-И")], ["20"])
        self.assertEqual([r["limit_pct"] for r in lookup("Н6 по 220-И")], ["25"])
        self.assertEqual([r["code"] for r in lookup("LEX20.1")], ["LEX", "LEX_GSIB"])
        self.assertEqual(lookup("Н6 по 729-П"), [])
        self.assertEqual(lookup("Н1.0 по 221-И")[0]["page"], 24)
        self.assertEqual(self.results("universal", {"Н6": 23, "Н6_2": 18})["Н6"]["status"], "invalid")

    def test_document_codes_resolve_to_the_right_publication_without_an_index(self):
        for question, key in [("221-И", "basic"), ("220-И", "cbr"), ("BCBS 239", "bcbs239"),
                              ("Базель", "basel"), ("7334-У", "nsfr_update")]:
            hit = lookup(question)[0]
            self.assertEqual(hit["title"], DOCUMENTS[key].title)
            self.assertEqual(hit["page"], DOCUMENTS[key].first)
        self.assertEqual(lookup("999999-И"), [])
        self.assertEqual(self.results("universal", {"Н6_2": 18})["Н6"]["status"], "invalid")

    def test_download_size_format_and_snapshot_guards(self):
        self.assertIn("nsfr_update", DOCUMENTS)
        doc = DOCUMENTS["cbr"]
        for invalid in [b"html", b"%PDF-1.6 changed"]:
            with self.assertRaises(ValueError):
                extract(doc, invalid)
        with patch("dataguard.regulatory_index.httpx.stream") as stream, patch("dataguard.regulatory_index.MAX_BYTES", 9):
            response = stream.return_value.__enter__.return_value
            response.iter_bytes.return_value = [b"%PDF-", b"12345"]
            with self.assertRaises(ValueError):
                download(doc)
            self.assertFalse(stream.call_args.kwargs["follow_redirects"])

    @patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture")
    def test_fulltext_search_is_bounded_and_failed_rebuild_keeps_last_index(self, _download):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            with patch("dataguard.regulatory_index.extract", return_value=[(11, "Определение риска концентрации и достаточности капитала")]):
                build(path)
            hits = search_pages("риск концентрации", path)
            self.assertTrue(0 < len(hits) <= 5)
            self.assertTrue(search_pages("достаточность капитала", path))
            self.assertTrue(hits[0]["url"].endswith("#page=11"))
            self.assertEqual(search_pages('" OR * --', path), [])
            with patch("dataguard.regulatory_index.extract", side_effect=ValueError("broken")):
                with self.assertRaises(ValueError):
                    build(path)
            self.assertEqual(search_pages("риск концентрации", path), hits)
            self.assertEqual(search_pages("риск", Path(root) / "absent"), [])
