"""The offline reader and the search index must agree on every mathematical card."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from dataguard import basel, basel_evidence as evidence


class FormulaBook(unittest.TestCase):
    def setUp(self):
        from dataguard import basel_book,basel_catalogue,basel_markdown
        self.md = basel_markdown.prepare()
        self.book = basel_book
        self.catalogue = basel_catalogue
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(basel,"SNAPSHOT",self.root/"absent.pdf"))
        for fn in ("dataguard.basel.snapshot_bytes","dataguard.regulatory_index.extract",
                   "dataguard.regulatory_index.download","httpx.Client.send"):
            self.enterContext(patch(fn,side_effect=AssertionError("Markdown only")))

    def test_markdown_is_the_local_agent_input_with_per_card_citation_and_no_pdf_dependency(self):
        hit = self.catalogue.lookup("Формула CRE31.5 для капитала")[0]
        self.assertEqual(hit["formula_id"],"CRE31-003")
        self.assertEqual(hit["retrieval_format"],"markdown")
        self.assertFalse(hit["local_pdf"])
        row = self.catalogue.detail(hit["formula_id"])
        self.assertFalse(row["local_pdf"])
        card = self.book.card(row)
        self.assertIn(self.book.search_fragment(row),card)
        self.assertEqual(hit["card_sha256"],sha256(card.encode()).hexdigest())
        self.assertIn("G(0.999)",card)
        self.assertIn(row["expressions"][0]["tex"],card)
        self.assertIn(row["url"],card)
        self.assertIn("265",card)
        self.assertIn("2023-01-01",card)
        self.assertIn("DIS50-B00109",self.book.card(self.catalogue.detail("DIS20-B00205")))
        self.assertIn("Сверить",self.book.card(self.catalogue.detail("DIS20-B00205")))
        self.assertIn("Пример",self.book.card(self.catalogue.detail("CRE99-013")))
        self.assertFalse(self.catalogue.lookup("Формула CRE99.40"))

    def test_offline_export_has_all_records_and_no_embedded_publication_or_unrelated_files(self):
        (self.root/"private.csv").write_text("private-test")
        info=self.book.export(self.root)
        with ZipFile(self.root/"basel-formulas.zip") as arc:
            self.assertEqual(set(arc.namelist()),{"formulas.md","formulas.json","README.md"})
            source = arc.read("formulas.md").decode()
            self.assertEqual(source,(self.root/"basel-math/formulas.md").read_text())
            self.assertNotIn("private-test",source)
            self.assertIn("OV1_r22_c = MR2_r16-MR2_r13",source.replace(" - ","-"))
            self.assertIn("Bank for International Settlements",source)
            data = json.loads(arc.read("formulas.json"))
            self.assertEqual(data["pdf"],basel.PINNED)
            self.assertEqual(data["markdown"],evidence.shipped()["markdown"])
            self.assertEqual(info["records"],self.catalogue.search()["records"])
            self.assertEqual(len(data["records"]),info["records"])
            self.assertEqual(info["expressions"],sum(len(r["expressions"]) for r in data["records"]))
            self.assertEqual(sha256(source.encode()).hexdigest(),data["book_sha256"])
            self.assertTrue(all(not r["automatic"] for r in data["records"]))
            for r in data["records"]:
                self.assertEqual(source.count('id="'+r["id"]+'"'),1)
            self.assertFalse(any("local_pdf" in r for r in data["records"]))

    def test_all_124_chapters_can_be_read_with_embedded_math_and_tables(self):
        info = self.book.export(self.root,chapters=True)
        folder = self.root/"basel-math/chapters"
        files = sorted(folder.glob("*.md"))
        self.assertEqual(set(p.stem for p in files),set(evidence.shipped()["chapters"]))
        self.assertEqual(info["paragraphs"],3460)
        self.assertEqual(info["chapters"],124)
        self.assertEqual(sum(f.read_text().count('<a id="') for f in files),info["records"])
        cre = (folder/"CRE31.md").read_text()
        self.assertIn("## CRE31.5",cre)
        self.assertIn("For exposures not in default",cre)
        self.assertIn("CRE31-003",cre)
        self.assertLess(cre.index('id="CRE31-003"'),cre.index("## CRE31.6"))
        self.assertIn("DIS20-B00205",(folder/"DIS20.md").read_text())
        self.assertIn("Сверить",(folder/"DIS50.md").read_text())
        self.assertIn("Пример",(folder/"CRE99.md").read_text())
        self.assertIn("BCP02.10",(folder/"BCP02.md").read_text())
        self.assertIn("SCO95",(folder/"SCO95.md").read_text())
        before = (self.root/"basel-formulas.zip").read_bytes()
        with patch.object(evidence,"read_markdown",side_effect=ValueError("invalid digest")):
            with self.assertRaises(ValueError):
                self.book.export(self.root,chapters=True)
        self.assertEqual(before,(self.root/"basel-formulas.zip").read_bytes())

    def test_untrusted_markup_is_only_inert_indented_markdown(self):
        text = self.book.literal("first\n# fake heading\n\n<script>fake</script>\n\n[go](https://example.test)")
        self.assertTrue(all(line.startswith("    ") for line in text.split("\n")))
