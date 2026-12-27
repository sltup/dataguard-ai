import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from dataguard.source_markdown import markdown, read_pages


class LocalRecovery(unittest.TestCase):
    def test_unverified_recognition_model_is_rejected_before_it_is_loaded(self):
        from dataguard.public_ocr import Tesseract
        (self.root/"rus.traineddata").write_bytes(b"not the approved model")
        with self.assertRaisesRegex(ValueError,"model"):
            Tesseract(self.root)

    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.pdf=self.root/"public.pdf"
        self.pdf.write_bytes(b"%PDF-1.6 test double")
        self.digest=hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.md=self.root/"original.md"
        self.md.write_text(markdown(self.digest,["Читаемый русский текст.", "", "UEHTPAIibHbII BAHK"]))
        self.md_hash=hashlib.sha256(self.md.read_bytes()).hexdigest()
        self.out=self.root/"ocr"
        self.reader=Mock(return_value=("Документ подлежит обязательной проверке на дату.",85))

    def recover(self,**params):
        from dataguard.public_ocr import recover
        return recover(self.pdf,self.md,self.md_hash,self.out,self.reader,**params)

    def test_only_visually_empty_pages_can_skip_ocr_even_if_there_is_one_tiny_line(self):
        from PIL import Image, ImageDraw
        from dataguard.public_ocr import blank
        paper=Image.new("L",(1400,1760),255)
        self.assertTrue(blank(paper))
        ImageDraw.Draw(paper).text((21,41),"1",fill=215)
        self.assertFalse(blank(paper))
        self.assertFalse(blank(Image.new("L",(1400,1760),115)))

    def test_scans_require_checksum_matched_markdown_and_original_before_rendering(self):
        self.md.write_text(markdown(self.digest,["modified"]))
        with self.assertRaises(ValueError):
            self.recover()
        self.md_hash=hashlib.sha256(self.md.read_bytes()).hexdigest()
        self.pdf.write_bytes(b"%PDF-1.6 different")
        with self.assertRaises(ValueError):
            self.recover()
        self.reader.assert_not_called()

    def test_only_weak_pages_recovered_once_and_partial_results_keep_their_original_positions(self):
        first=self.recover(limit=1)
        self.assertEqual((first["attempted"],first["readable"],first["remaining"]),(1,1,1))
        self.assertEqual(self.reader.call_args.args[1],2)
        second=self.recover()
        self.assertEqual((second["attempted"],second["readable"],second["remaining"]),(2,2,0))
        self.assertEqual(self.reader.call_args.args[1],3)
        self.assertEqual(self.reader.call_count,2)
        path=self.out/(self.digest+".md")
        self.assertTrue(path.read_text().startswith("# SHA-256 "+self.digest+"\n"))
        self.assertEqual([x.strip() for _,x in read_pages(path.read_text())],["",self.reader.return_value[0],self.reader.return_value[0]])
        self.assertEqual(hashlib.sha256(self.md.read_bytes()).hexdigest(),self.md_hash)
        self.recover()
        self.assertEqual(self.reader.call_count,2)
        path.write_text("changed after OCR")
        with self.assertRaises(ValueError):
            self.recover()

    def test_review_only_output_cannot_automatically_seed_a_rule(self):
        from dataguard import regulatory_corpus as corpus
        from dataguard.discovery import discover
        self.recover()
        text=(self.out/(self.digest+".md")).read_text()
        stats=corpus.build(self.root/"recovery",[("cbr","124-П",self.digest,text,"https://cbr.ru/na/","ocr")])
        self.assertEqual(stats.get("candidates",0),0)
        self.assertEqual(corpus.search(self.root,"обязательной проверке"),[])
        result=discover(self.root,"обязательной проверке")["items"]
        self.assertEqual(len(result),2)
        self.assertEqual({i["page"] for i in result},{2,3})
        self.assertEqual({i["quality"] for i in result},{"review"})
        self.assertEqual({i["locator"] for i in result},{"ocr"})

    def test_low_confidence_or_blank_is_flagged_and_not_treated_as_clean(self):
        self.reader.side_effect=[("",0),("Данные сомнительного качества",32)]
        report=self.recover()
        self.assertEqual([report[k] for k in ("readable","review","empty")],[0,1,1])
        self.assertEqual(report["remaining"],0)

    def test_unfinished_batch_is_never_passed_off_as_complete(self):
        self.reader.side_effect=[("Первая страница",93),RuntimeError("broken")]
        with self.assertRaises(RuntimeError):
            self.recover()
        self.assertFalse((self.out/(self.digest+".md")).exists())
        self.reader.side_effect=None
        self.assertEqual(self.recover()["attempted"],2)
