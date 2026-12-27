import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from contextlib import closing

from dataguard import cbr, regulatory_corpus
from dataguard.source_markdown import markdown, read_pages


class ScanQueue(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"cbr"
        self.catalog=self.root/"knowledge"
        (self.db/"files").mkdir(parents=True)
        (self.catalog/"markdown").mkdir(parents=True)
        content=b"%PDF-1.6 example for tests"
        self.digest=h=hashlib.sha256(content).hexdigest()
        self.url=url="https://cbr.ru/na/123"
        doc=markdown(h,["", "Russian recognizer", "Обычный читаемый текст."])
        self.original=self.catalog/"markdown"/(h+".md")
        self.original.write_text(doc)
        regulatory_corpus.build(self.catalog,[("cbr","100-П",h,doc,url,"page"),("cbr","100-П копия",h,doc,url,"page")])
        with closing(sqlite3.connect(self.db/"index.sqlite3")) as db,db:
            db.execute("create table acts(id,number,url,status,digest)")
            for k,stat in [("14","scan"),("15","pdf"),("16","metadata")]:
                db.execute("insert into acts values (?,?,?,?,?)",(k,"100-П",url,stat,h))
                cbr.local_path(dict(id=k,url=url),self.db).write_bytes(content)
        self.reader=Mock(return_value=("Показатель достаточности капитала",92))

    def test_digest_deduplication_does_not_skip_distinct_bad_pages_or_allow_automatic_rules(self):
        from dataguard import cbr_recovery as rc
        jobs=rc.queue(self.root)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0].weak,2)
        stats=rc.execute(jobs[0],self.root,self.reader)
        self.assertEqual(stats["attempted"],2)
        self.assertEqual(stats["readable"],2)
        self.assertEqual(self.reader.call_count,2)
        self.assertEqual(rc.execute(jobs[0],self.root,self.reader)["attempted"],2)
        self.assertEqual(self.reader.call_count,2)
        self.assertEqual(len(list(rc.sources(self.root))),1)
        stats=rc.publish(self.root)
        self.assertEqual(stats["documents"],1)
        self.assertEqual(stats.get("candidates",0),0)
        self.assertEqual(regulatory_corpus.search(self.catalog,"достаточности капитала"),[])
        from dataguard.discovery import discover
        self.assertEqual(len(discover(self.catalog,"достаточности капитала")["items"]),2)

    def test_refined_ocr_is_searchable_but_can_never_be_an_automatic_rule(self):
        from dataguard import cbr_recovery as rc
        from dataguard.ocr_refine import jobs,refine
        from dataguard.discovery import discover
        job,=rc.queue(self.root)
        rc.execute(job,self.root,Mock(return_value=("Неразборчиво",29)))
        refine(*next(jobs(self.root,"cbr")),Mock(return_value=("Коэффициент ликвидности",94,90)))
        self.assertEqual(rc.audit(self.root,Mock(return_value=(3,set())))["readable"],2)
        self.assertEqual(rc.publish(self.root).get("candidates",0),0)
        self.assertEqual(discover(self.catalog,"Коэффициент ликвидности")["total"],2)

    def test_incomplete_ocr_keeps_intermediate_pages_private_and_can_resume_after_failure(self):
        from dataguard import cbr_recovery as rc
        job,=rc.queue(self.root)
        self.reader.side_effect=[("Первая страница",94),ValueError("broken")]
        with self.assertRaises(ValueError):
            rc.execute(job,self.root,self.reader)
        self.assertEqual(list(rc.sources(self.root)),[])
        self.reader.side_effect=None
        rc.execute(job,self.root,self.reader)
        self.assertEqual(self.reader.call_count,3)
        self.assertEqual(len(list(rc.sources(self.root))),1)

    def test_audit_distinguishes_blank_from_failed_text_and_accounts_for_every_weak_page(self):
        from dataguard import cbr_recovery as rc
        job,=rc.queue(self.root)
        inspector=Mock(return_value=(3,{1}))
        self.assertEqual(rc.audit(self.root,inspector)["pending"],2)
        inspector.assert_not_called()
        self.reader.side_effect=[("",0),("   ",0)]
        rc.execute(job,self.root,self.reader)
        stats=rc.audit(self.root,inspector)
        inspector.assert_called_once_with(job.pdf,[1,2])
        self.assertEqual(stats,dict(documents=1,complete=1,pages=2,pending=0,blank=1,
                                    no_text=1,readable=0,review=0))
        record=json.loads((self.catalog/"recovery/coverage.json").read_text())
        self.assertEqual(record["documents"][job.digest]["no_text"],[2])
        self.assertEqual(record["documents"][job.digest]["blank"],[1])
        self.assertEqual(record["counts"],stats)
        with self.assertRaises(ValueError):
            rc.audit(self.root,lambda *_:(4,{1}))
        self.assertEqual(json.loads((self.catalog/"recovery/coverage.json").read_text()),record)

    def test_scores_for_the_wrong_physical_pages_are_rejected_even_when_counts_match(self):
        from dataguard import cbr_recovery as rc
        job,=rc.queue(self.root)
        rc.execute(job,self.root,self.reader)
        path=self.catalog/"recovery/markdown"/(job.digest+".json")
        meta=json.loads(path.read_text())
        meta["scores"]={"2":91,"3":80}
        path.write_text(json.dumps(meta))
        with self.assertRaises(ValueError):
            list(rc.sources(self.root))
        with self.assertRaises(ValueError):
            rc.audit(self.root,lambda *_:(3,set()))

    def test_modified_markdown_blocks_recognition_and_reuse(self):
        from dataguard import cbr_recovery as rc
        job,=rc.queue(self.root)
        rc.execute(job,self.root,self.reader)
        self.original.write_text("# SHA-256 "+self.digest+"\n\n## Страница 1\n\n    other\n")
        with self.assertRaises(ValueError):
            rc.execute(job,self.root,self.reader)
        with self.assertRaises(ValueError):
            list(rc.sources(self.root))

    def test_modified_original_with_its_own_altered_markdown_is_not_a_valid_revision(self):
        from dataguard import cbr_recovery as rc
        job,=rc.queue(self.root)
        job.pdf.write_bytes(b"%PDF-1.6 altered")
        with self.assertRaises(ValueError):
            rc.execute(job,self.root,self.reader)
        self.reader.assert_not_called()
