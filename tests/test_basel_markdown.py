"""An agent reads versioned Markdown even if the PDF, BIS and old SQL library are gone."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dataguard import basel, basel_evidence as evidence


class MarkdownSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from dataguard import basel_markdown as md
        cls.md = md
        cls.original = md.prepare()
        cls.pages, cls.digest = evidence.read_markdown(cls.original.parent)

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.home / (basel.PINNED + ".md")
        shutil.copyfile(self.original, self.file)
        self.enterContext(patch.object(evidence, "MARKDOWN", self.home))
        self.enterContext(patch.object(basel, "OFFLINE_INDEX", self.home / "md.sqlite3"))
        self.enterContext(patch.object(basel, "INDEX", self.home / "legacy.sqlite3"))
        self.enterContext(patch.object(basel, "SNAPSHOT", self.home / "absent.pdf"))
        for fn in ("dataguard.basel.snapshot_bytes", "dataguard.regulatory_index.extract",
                   "dataguard.regulatory_index.download", "httpx.Client.send"):
            self.enterContext(patch(fn, side_effect=AssertionError("unexpected PDF/network access")))

    def test_index_from_markdown_instead_of_legacy_source_even_on_first_query(self):
        with closing(sqlite3.connect(basel.INDEX)) as db, db:
            db.execute(basel.SCHEMA)
            db.execute("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)",
                       ("misleading stale text", "RBC20.4", 12, 12, "", "pdf", "", basel.PINNED, ""))
        rows = basel.search_basel("Текст RBC20.4")
        self.assertEqual(len(rows), 1)
        fact = rows[0]
        self.assertEqual((fact["source"], fact["retrieval_format"], fact["page"]), ("markdown", "markdown", 139))
        self.assertFalse(fact["local_pdf"])
        self.assertEqual(fact["sha256"], basel.PINNED)
        self.assertEqual(fact["markdown_sha256"], self.digest)
        self.assertIn("Markdown", fact["clause"])
        self.assertIn("higher of", fact["summary"].lower())
        self.assertTrue(fact["url"].endswith("#20.4"))
        with patch.object(evidence, "read_markdown", side_effect=AssertionError("unnecessary rescan")):
            self.assertEqual(basel.search_basel("RBC20.4"), rows)
            self.assertEqual(basel.search_basel("Текст RBC20.4 из PDF")[0]["retrieval_format"], "markdown")
            self.assertTrue(basel.search_basel("capital conservation buffer"))
        with closing(sqlite3.connect(basel.OFFLINE_INDEX)) as db:
            self.assertEqual(db.execute("SELECT COUNT(DISTINCT ref), COUNT(*) FROM basel").fetchone(), (3584,3584))
            self.assertEqual(db.execute("SELECT DISTINCT source FROM basel").fetchall(), [("markdown",)])
            self.assertEqual(db.execute("SELECT count(*) FROM refs JOIN basel ON id=basel.rowid "
                                        "WHERE refs.code=basel.ref").fetchone()[0], 3584)
        pair = basel.search_basel("BCP02.10 BCP02.11")
        self.assertEqual([x["reference"] for x in pair],["BCP02.10","BCP02.11"])
        self.assertIn("fulfil their purpose",pair[0]["summary"])
        self.assertIn("appropriate intensity",pair[1]["summary"])

    def test_corruption_after_warming_does_not_use_stale_pdf_or_forged_cache(self):
        self.assertTrue(basel.search_basel("RBC20.4"))
        with closing(sqlite3.connect(basel.OFFLINE_INDEX)) as db, db:
            db.execute("UPDATE basel SET body='untrusted replacement' WHERE ref='RBC20.4'")
        self.assertNotIn("untrusted", basel.search_basel("RBC20.4")[0]["summary"])
        original = self.file.read_bytes()
        self.file.write_bytes(original.replace(b"capital", b"private", 1))
        self.assertEqual(basel.search_basel("RBC20.4"), [])
        self.assertNotEqual(self.file.read_bytes(), original)
        self.file.write_bytes(original)
        self.assertTrue(basel.search_basel("RBC20.4"))

    def test_all_chapters_and_numbered_paragraphs_continuations_and_missing_markers(self):
        records = {r[0]:r[1:] for r in self.md.passages(self.pages)}
        self.assertEqual(len(records), 3584)
        self.assertEqual(records["CRE31.5"][:2], (264,265))
        self.assertEqual(records["RBC20.4"][0], 139)
        # Both BIS renditions put 02.11 before 02.10 on this page.
        self.assertLess(list(records).index("BCP02.11"),list(records).index("BCP02.10"))
        self.assertIn("appropriate intensity",records["BCP02.11"][3])
        self.assertIn("fulfil their purpose",records["BCP02.10"][3])
        duplicate = list(self.pages)
        duplicate[1345] = 1346, self.pages[1345][1].replace("02.11 ", "02.10 ", 1)
        with self.assertRaises(ValueError):
            list(self.md.passages(duplicate))
        self.assertIn("5-business day", " ".join(r[3] for r in records.values() if r[0]<=235<=r[1]))
        for ref,term in [("CRE36.19","non-defaulted"),("CRE60.20","SEC-SA"),("BCP40.67","group-wide")]:
            self.assertIn(term,records[ref][3])
        self.assertGreater(sum(r[1]>r[0] for r in records.values()), 50)
        for pos in (138,264):
            changed = list(self.pages)
            changed[pos] = pos+1, ""
            with self.assertRaises(ValueError):
                list(self.md.passages(changed))

    def test_concurrent_first_search_is_consistent_and_uses_one_markdown_build(self):
        with patch.object(evidence,"read_markdown", wraps=evidence.read_markdown) as checked:
            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(basel.search_basel, ["RBC20.4"] * 9))
            self.assertTrue(results[0] and all(hits==results[0] for hits in results))
            self.assertEqual(checked.call_count,1)

    def test_multi_source_reindex_preserves_verified_copy_without_pdf_or_sqlite_page_text(self):
        from dataguard import regulatory_corpus
        index = self.home/"regulations/index.sqlite3"
        index.parent.mkdir()
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("CREATE TABLE sources (key TEXT, sha256 TEXT)")
            db.execute("INSERT INTO sources VALUES ('basel',?)", (basel.PINNED,))
        original = self.file.stat().st_ino
        item = next(regulatory_corpus.sources(self.home,self.home))
        self.assertEqual((item[0],item[2],item[3]),("basel",basel.PINNED,self.file.read_text()))
        self.assertEqual(self.file.stat().st_ino,original)
        self.file.write_text("unverified")
        with self.assertRaises(ValueError):
            next(regulatory_corpus.sources(self.home,self.home))
        self.assertEqual(self.file.read_text(),"unverified")

    def test_failed_first_conversion_does_not_install_partial_copy(self):
        self.file.unlink()
        with patch.object(basel,"snapshot_bytes",return_value=b"test"), \
                patch("dataguard.regulatory_index.extract",return_value=[(1, "Incomplete")]):
            self.assertFalse(basel.search_basel("RBC20.4"))
        self.assertFalse(self.file.exists() or basel.OFFLINE_INDEX.exists())
