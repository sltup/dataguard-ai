"""Public links, duplicate pagination positions and bounded download plans."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dataguard import minfin_archive as archive, minfin_catalog as cat

FILE = "https://minfin.gov.ru/common/upload/library/2026/12/main/A.pdf"
LEGACY = "https://minfin.gov.ru/common/img/uploaded/library/no_date/2023/A.pdf"


def card(key="12",title="Банковская отчетность",kind="Приказ",url=FILE):
    return dict(title=title,url=f"https://minfin.gov.ru/ru/document?id_4={key}-test",
                kind=kind,date="Опубликовано: 13.12.2026Изменено: 15.12.2026",
                tags=[],files=[[url,"Документ PDF, 1,5 MB"]])


class MinistryCatalogue(unittest.TestCase):
    def test_positions_and_variants_do_not_inflate_files(self):
        item=card()
        cards,counts=cat.collect({"catalog":[item,item,card("70")],
                                  "history":[card("70",url=LEGACY)],
                                  "extra_history":[card("80",url=LEGACY)],
                                  "projects":[card("12","Изменённый заголовок")]},{FILE:"f"*64})
        summary=cat.summary(cards,counts)
        self.assertEqual(summary["unique_cards"],3)
        self.assertEqual(summary["unique_by_source"]["catalog"],2)
        self.assertEqual(counts["catalog"],3)
        self.assertEqual(summary["distinct_files"],2)
        self.assertEqual(summary["with_local_sha256"],1)
        self.assertEqual(summary["variants"],1)
        self.assertEqual(cards[0]["published"],"2026-12-13")
        self.assertEqual(cards[0]["modified"],"2026-12-15")
        self.assertTrue(cards[0]["project"])
        self.assertEqual(cards[0]["appearances"]["catalog"],[1,2])
        self.assertEqual(cards[1]["priority"],6)
        self.assertEqual(cards[2]["priority"],6)
        self.assertEqual(cat.next_files(cards)[0]["cards"],["70","80"])

    def test_order_and_constraints_are_independent_of_legality(self):
        cards,_=cat.collect({"catalog":[
            card("1","Статистика банков","Статистика",FILE.replace("A.pdf","1.pdf")),
            card("2","Правила аудита","Приказ",FILE.replace("A.pdf","2.pdf")),
            card("3","Проект приказа для банков","Проект",FILE.replace("A.pdf","3.pdf")),
            card("4","Банковская отчётность","Приказ",FILE),
            card("5","Банковская отчётность","Приказ",FILE.replace(".pdf",".exe")),
        ]})
        self.assertEqual([x["cards"][0] for x in cat.next_files(cards)],["4","3","2","1"])
        self.assertEqual(len(cat.next_files(cards,budget=2*1024**2)),1)
        self.assertFalse(cat.next_files(cards,max_file=128))
        self.assertEqual(cat.next_files(cards,count=1,skipped=[FILE])[0]["cards"],["3"])
        self.assertEqual(cat.approx_bytes("0,25 МБ"),262144)
        self.assertIsNone(cat.approx_bytes("документ"))
        with self.assertRaises(ValueError):cat.next_files(cards,count=0)

    def test_unknown_or_external_links_do_not_become_public_downloads(self):
        x=card()
        x["files"]=[[url,"PDF"] for url in ["https://minfin.gov.ru/", "https://external.org/1",
                       "https://minfin.gov.ru/common/../a","http://minfin.gov.ru/common/a.pdf"]]
        cards,_=cat.collect({"catalog":[x]})
        self.assertEqual(len(cards[0]["issues"]),4)
        self.assertFalse(cat.next_files(cards))
        files,_=cat.collect({"catalog":[card(url=FILE.replace("A.pdf","A..pdf"))]})
        self.assertEqual(len(cat.queue(files)),1)
        self.assertFalse(cat.next_files(files))
        for bad in ["file:///etc/hosts","javascript:void(0)","https://name@minfin.gov.ru/","https://bad.org\\x"]:
            with self.assertRaises(ValueError):cat.collect({"catalog":[dict(x,url=bad)]})
            with self.assertRaises(ValueError):archive.storage_key(bad)
        ext=dict(x,url="https://example.org/shared")
        cards,_=cat.collect({"catalog":[ext,dict(ext,title="Вторая публикация")]})
        self.assertEqual(len(cards),2)

    def test_same_basename_has_distinct_verified_paths(self):
        with TemporaryDirectory() as d:
            folder=Path(d)
            (folder/"inbox").mkdir()
            (folder/"inbox/A.pdf").write_bytes(b"first")
            for url in (FILE,LEGACY):
                self.assertEqual(archive.expand(archive.storage_key(url)),url)
            (folder/"links.txt").write_text("1 "+archive.storage_key(FILE)+"\n2 "+archive.storage_key(LEGACY))
            with self.assertRaises(ValueError):list(archive.inventory(folder))
            dest=archive.stored_path(folder,LEGACY)
            dest.parent.mkdir(parents=True)
            dest.write_bytes(b"second")
            self.assertEqual([p.read_bytes() for a,u,p in archive.inventory(folder)],[b"first",b"second"])
            self.assertNotEqual(dest,archive.stored_path(folder,FILE))

    def test_hash_bound_metadata(self):
        with TemporaryDirectory() as d:
            folder=Path(d)
            raw=json.dumps([card()]).encode()
            name="batch-"+sha256(raw).hexdigest()[:16]+".json"
            (folder/name).write_bytes(raw)
            self.assertEqual(list(cat.batches(folder,[name])),[card()])
            (folder/name).write_bytes(b"[]")
            for invalid in [name,"../"+name]:
                with self.assertRaises(ValueError):list(cat.batches(folder,[invalid]))
