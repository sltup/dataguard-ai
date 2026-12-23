import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dataguard import cbr, document_reader
from dataguard.regulations import lookup_with_hint


class ReadingNotesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        archive = self.root / "cbr"
        (archive / "files").mkdir(parents=True)
        self.enterContext(patch.object(cbr, "ROOT", archive))
        self.raw = b"%PDF-1.6 test"
        self.digest = hashlib.sha256(self.raw).hexdigest()
        row = dict(id="42", number="6377-У", date="2023-03-15", source="Указание", subtitle="",
                   title="О внесении изменений в Положение 590-П",
                   url="https://cbr.ru/Crosscut/LawActs/File/42")
        self.path = cbr.local_path(row, archive)
        self.path.write_bytes(self.raw)
        (archive / "catalog.json").write_text(json.dumps(dict(items=[row],count=1,fetched="2026-01-01")))
        with patch.object(cbr, "index_text", return_value=("scan", [""]*5)):
            cbr.build(archive)

    def pin_fixture(self):
        from dataguard.cbr_notes import PINS
        self.enterContext(patch.dict(PINS, {"6377-У": self.digest}))

    def test_exact_point_and_timing_on_two_pages(self):
        self.pin_fixture()
        for question in ("Поправки к 590-П", "Поправки к 590-П.", "Поправки к 590-П п. 3.21",
                         "Изменения пункта 3.21 в 590-П"):
            with self.subTest(q=question):
                facts, hint = lookup_with_hint(question)
                self.assertIsNone(hint)
                fact, = facts
                note = fact["reading"]
                self.assertEqual((note["page"],note["timing_page"]),(2,5))
                self.assertIn("ипотеч",note["change"].lower())
                self.assertIn("30 мая 2023",note["timing"])
                self.assertIn("3.21",fact["summary"])
                self.assertNotIn("limit_pct",fact)
        for q in ("Поправки к 590-П п. 3.2","Поправки к 590-П п. 3.21.1","Поправки к 590-П за 2019 год",
                  "Поправки к 590-П п. 3.21 и 3.22","Поправки к 590-П п. 3.21 за 2019 год"):
            facts, hint = lookup_with_hint(q)
            self.assertFalse(facts)
            self.assertTrue(hint)

    def test_unverified_or_replaced_original_never_gets_a_note(self):
        def check():
            self.assertNotIn("reading",lookup_with_hint("Поправки к 590-П")[0][0])
            self.assertFalse(lookup_with_hint("Поправки к 590-П п. 3.21")[0])
        check()
        self.pin_fixture()
        self.path.write_bytes(b"%PDF-1.6 other")
        check()
        self.path.unlink()
        check()

    def test_reader_packages_only_matching_pinned_original(self):
        self.pin_fixture()
        out = self.root / "out" / "index.html"
        document_reader.export(self.root,out)
        self.assertEqual((out.parent / "cbr-6377.pdf").read_bytes(), self.raw)
        self.assertIn("30 мая 2023",out.read_text())
        self.assertIn("Ипотечные ссуды",out.read_text())
        self.assertIn("О внесении изменений в Положение 590-П",out.read_text())
        self.path.write_bytes(b"%PDF-changed")
        document_reader.export(self.root,out)
        self.assertNotIn("30 мая 2023",out.read_text())
        self.assertNotIn("cbr-6377.pdf",out.read_text())

    def test_no_attachment_on_a_different_target_or_issue(self):
        self.pin_fixture()
        with sqlite3.connect(cbr.ROOT/"index.sqlite3") as db:
            db.execute("UPDATE acts SET title='О внесении изменений в 590-П и 220-И'")
        self.assertNotIn("reading",lookup_with_hint("Поправки к 220-И")[0][0])
        with sqlite3.connect(cbr.ROOT/"index.sqlite3") as db:
            db.execute("UPDATE acts SET status='issue'")
        self.assertNotIn("reading",lookup_with_hint("Поправки к 590-П")[0][0])
