"""A sideways table, upright paragraph and blank can occupy the same filing."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

from dataguard.public_ocr import recover,sha
from dataguard.source_markdown import markdown,read_pages


class Refinement(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.original=self.root/"public.pdf"
        self.original.write_bytes(b"%PDF-1.6 orientation test")
        self.digest=h=sha(self.original)
        self.md=self.root/"first.md"
        self.md.write_text(markdown(h,["", "", "", "Читаемый текст внутри документа.", ""]))
        self.base=self.root/"ocr"
        self.out=self.root/"refined"
        self.text="Краткосрочные обязательства перед клиентами | Сумма 740 | Срок 15"
        self.clean="Операции организации за месяц"
        self.poor="ъыэ ыва аб"
        reader=Mock(side_effect=[(self.poor,29),(self.clean,93),("",0),("Было",51)])
        recover(self.original,self.md,sha(self.md),self.base,reader)
        self.reader=Mock(side_effect=[(self.text,90,90),("",0,0),("Неуверенная расшифровка",55,270)])

    def refine(self):
        from dataguard.ocr_refine import refine
        return refine(self.original,self.md,sha(self.md),self.base,self.out,self.reader)

    def test_only_weak_pages_considered_and_original_ocr_is_retained(self):
        before=(self.base/(self.digest+".md")).read_bytes()
        meta=self.refine()
        self.assertEqual([x.args[1] for x in self.reader.call_args_list],[1,3,5])
        self.assertEqual(meta["changes"],{"1":{"rotation":90,"before":29,"after":90}})
        self.assertEqual(meta["checked"],3)
        file=self.out/(self.digest+".md")
        self.assertEqual(list(read_pages(file.read_text())),[(1,self.text),(2,self.clean),(3,""),(4,""),(5,"Было")])
        self.assertEqual((self.base/(self.digest+".md")).read_bytes(),before)
        self.assertEqual(meta,self.refine())
        self.assertEqual(self.reader.call_count,3)
        self.assertEqual(sha(file),meta["ocr_hash"])

    def test_missing_or_damaged_input_and_modified_output_are_not_reused(self):
        self.refine()
        from dataguard.ocr_refine import preferred
        source=(self.base/(self.digest+".md")).read_text()
        result=preferred(self.out,self.digest,source,{"1":29,"2":93,"3":0,"5":51})
        self.assertEqual(result[1]["1"],90)
        file=self.out/(self.digest+".md")
        file.write_text("changed")
        with self.assertRaises(ValueError):
            preferred(self.out,self.digest,source,{"1":29,"2":93,"3":0,"5":51})
        with self.assertRaises(ValueError):
            self.refine()
        self.md.write_text(markdown(self.digest,["different"]))
        with self.assertRaises(ValueError):
            self.refine()

    def test_interrupted_second_pass_resumes_without_exposing_a_partial_document(self):
        self.reader.side_effect=[(self.text,88,90),RuntimeError()]
        with self.assertRaises(RuntimeError):
            self.refine()
        self.assertFalse((self.out/(self.digest+".json")).exists())
        self.reader.side_effect=[("",0,0),("",0,0)]
        result=self.refine()
        self.assertEqual(result["checked"],3)
        self.assertEqual(self.reader.call_count,4)
        self.assertIn("1",result["changes"])

    def test_unreliable_new_text_cannot_replace_the_first_reading(self):
        self.reader.side_effect=[("abc",99,90),("Неразборчиво",31,0),("Разбор",52,0)]
        self.assertFalse(self.refine()["changes"])

    def test_direction_is_decided_per_page_never_from_the_file_or_a_neighbour(self):
        from dataguard.ocr_refine import rotation
        for direction,conf,expected in [(270,18,90),(90,13,270),(180,8,180),(0,18,0),
                                        (270,0.2,0),(270,float("nan"),0),(360,20,0),(37,50,0)]:
            self.assertEqual(rotation(dict(orient_deg=direction,orient_conf=conf)),expected)
        self.assertEqual(rotation(None),0)

    def test_untrusted_recognizer_assets_are_not_loaded(self):
        from dataguard.ocr_refine import Reader
        (self.root/"osd.traineddata").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError,"orientation model"):
            Reader(self.root)

    def test_ministry_uses_only_complete_checked_version(self):
        from dataguard.minfin_archive import ocr
        self.refine()
        text=ocr(self.root,self.digest,sha(self.md),dict(read_pages(self.md.read_text())))
        self.assertIn(self.text,text)
        self.assertNotIn(self.poor,text)
