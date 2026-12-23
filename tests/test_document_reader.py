import json
from pathlib import Path
import tempfile
import unittest

from dataguard import document_reader as reader


class ReaderTest(unittest.TestCase):
    def test_title_is_not_legal_advice_and_unsafe_links_are_dropped(self):
        for status, marker in (("scan","Скан"),("metadata","карточка"),("issue","выпуск")):
            item = reader.cbr_card("112-П","2026-02-01","О внесении изменений в Положение № 42-П",
                                   "Указание",status,"https://cbr.ru.evil.invalid/file")
            self.assertIn(marker.casefold(),item["coverage"].casefold())
            self.assertIn("42-П",item["title"])
            self.assertIn("поправ",item["guide"].lower())
            self.assertFalse(item["url"])
        self.assertFalse(reader.cbr_card("1","2025","T","", "pdf","javascript:alert(1)")["url"])

    def test_offline_export_escapes_all_source_text(self):
        payload = '</script><img src=x onerror="bad()">'
        item = reader.cbr_card("123-У","2025",payload,"", "pdf","https://cbr.ru/doc")
        html = reader.render([item])
        self.assertNotIn(payload,html)
        self.assertIn("Content-Security-Policy",html)
        self.assertIn("connect-src 'none'",html)
        self.assertNotIn("innerHTML",html)
        self.assertIn("123-У",html)

    def test_guides_are_always_available_without_external_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"guide.html"
            counts = reader.export(Path(tmp),out)
            self.assertEqual(counts, {"finance":4,"cbr":0,"basel":0})
            html = out.read_text()
            for word in ("4114","0503737","38.20","111739"):
                self.assertIn(word,html)

    def test_pdf_paragraphs_are_separate_from_local_interpretation(self):
        item = reader.basel_card("CRE20.1","Credit risk. For example, 999.",42,"2025")
        self.assertIn("кредитн",item["title"].lower())
        self.assertNotIn("999",item["quote"])
        self.assertIn("#page=42",item["url"])
        self.assertIn("Basel",item["coverage"])

    @unittest.skipUnless(Path("var/cbr/index.sqlite3").exists() and Path("var/regulations/index.sqlite3").exists(),
                         "operator archives")
    def test_operator_archive_has_one_record_per_entry_and_pinned_clause(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            counts = reader.export(Path("var"),Path(tmp)/"guide.html")
            with closing(sqlite3.connect("file:var/cbr/index.sqlite3?mode=ro",uri=True)) as db:
                self.assertEqual(counts["cbr"],db.execute("select count(*) from acts").fetchone()[0])
            self.assertEqual(counts["basel"],3460)

    def test_domain_guidance_is_linked_to_the_right_subject(self):
        item = reader.cbr_card("590-П","2017-06-28","О порядке формирования резервов","Положение","pdf","")
        self.assertIn("ссуд",item["title"].lower())
        self.assertIn("задолженности",item["guide"].lower())
        self.assertIn("источник",item["quote"].lower())
        for topic in reader.TOPICS:
            card = reader.basel_card(topic+"20.1", "Text", 12,"2024")
            self.assertIn("Сверьте",card["guide"])
        self.assertIn("ликвид",reader.basel_card("LCR30.1","Text",12,"")["guide"])

    def test_saved_reading_copy_is_pinned_and_escapes_document_content(self):
        from unittest.mock import patch
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"finance").mkdir()
            raw = ("1. Условие <script>bad()</script>. Например, образец 999.\n"
                   "2. Исключения сохраняются.\n│ │ │ │ │\n").encode()
            (root/"finance/fsbu.txt").write_bytes(raw)
            out = root/"reader/index.html"
            with patch.dict(reader.DOCUMENTS["fsbu"],sha256=hashlib.sha256(raw).hexdigest()):
                reader.export(root,out)
                doc = (out.parent/"fsbu.html").read_text()
                self.assertIn("Показать пример",doc)
                self.assertNotIn("<script>bad()",doc)
                self.assertIn("&lt;script&gt;",doc)
                self.assertIn('id="line-2"',doc)
                self.assertIn("Исключения сохраняются",doc)
                self.assertNotIn("│",doc)
                self.assertIn("fsbu.html",out.read_text())
                (root/"finance/fsbu.txt").write_bytes(raw+b"changed")
                with self.assertRaises(ValueError):
                    reader.export(root,out)
                self.assertEqual((out.parent/"fsbu.html").read_text(),doc)

    @unittest.skipUnless(Path("var/finance/income.txt").exists(), "operator snapshots")
    def test_letter_paragraphs_and_numbered_headings_remain_readable(self):
        for key in ("income","fsbu","vat","budget"):
            html = reader.reading_copy(key, Path("var/finance",key+".txt").read_bytes())
            if key=="income":
                self.assertIn("сообщает, что с 1 января", html)
                self.assertNotIn('id="line-81"', html)
            if key=="fsbu":
                self.assertIn("1. Настоящий Стандарт",html)
            for n in reader.SECTIONS[key]:
                self.assertIn(f'id="section-{n}"',html)

    def test_reader_links_only_exact_cbr_references_and_keeps_mixed_titles_neutral(self):
        card = reader.cbr_card("14-У","2020-03-04",
            "О внесении изменений в 590 – П, 220‑И и 1590-П","Указание","pdf","")
        self.assertEqual(card["number"],"14-У")
        self.assertEqual(set(card["targets"]),{"590-П","220-И","1590-П"})
        self.assertEqual(card["relation"],"amendment")
        mixed = reader.cbr_card("15-У","","О внесении изменений в 590-П и отмене 220-И","Указание","scan","")
        self.assertEqual(mixed["relation"],"mention")
        self.assertNotIn("поправки",mixed["guide"].lower())
        letter = reader.cbr_card("16-У","","О применении изменений в 590-П","Письмо","pdf","")
        self.assertEqual(letter["relation"],"letter")
        self.assertFalse(reader.cbr_card("590-П","","О 590-П","Положение","pdf","")["targets"])
