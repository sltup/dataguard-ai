from contextlib import closing
from io import BytesIO
from pathlib import Path
import hashlib
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile,ZipInfo

import httpx
from openpyxl import Workbook

from dataguard import publications
from dataguard.source_markdown import markdown,read_pages

SITE="https://minfin.gov.ru"
LINK=SITE+"/common/upload/library/2026/12/main/Budget_2026-27.zip"
CARD=SITE+"/ru/document?id_4=313119"
OLD=SITE+"/common/img/uploaded/library/no_date/2007/pismo.pdf"


def zip_bytes(attachments):
    data=BytesIO()
    with ZipFile(data,"w") as archive:
        for name,content in attachments:
            archive.writestr(name,content)
    return data.getvalue()


def word(text,more="",others=()):
    xml=f"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
    <w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p>
    <w:tbl><w:tr>
    <w:tc><w:p><w:r><w:t>Оценочные</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>обязательства</w:t></w:r></w:p></w:tc>
    </w:tr></w:tbl>{more}</w:body></w:document>""".encode()
    return zip_bytes([("word/document.xml",xml),*others])


def book(formula=False):
    data=BytesIO()
    x=Workbook()
    x.active.title="Регион"
    x.active.append(["Код","КВР"])
    x.active.append([None,None])
    x.active.append(["0102","=SUM(C1:C5)" if formula else 121])
    x.create_sheet("Вторая").append(["Гранты","324"])
    x.save(data)
    x.close()
    return data.getvalue()


class Sources(unittest.TestCase):
    def test_exact_paragraph_wins_inside_the_reranking_window_and_is_visible_in_the_quote(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_corpus import build
        with TemporaryDirectory() as d:
            pages=["ПБУ 23/2011. Приказ. Абзац 22 · Справочная информация.",
                   "Абзац 81 · "+"Предыдущее предложение. "*32+"\nАбзац 86 · 22. Организация представляет увязку с балансом."]
            root=Path(d)
            build(root/"minfin",[("minfin","Минфин № 12405 · ПБУ 23/2011","a"*64,
                  markdown("a"*64,pages),LINK,"supplement")])
            result=discover(root,"ПБУ 23/2011 п. 22",limit=1)
            self.assertEqual(result["items"][0]["page"],2)
            self.assertIn("22. Организация",result["items"][0]["text"])

    def test_exact_paragraph_on_last_page_beats_cover_even_for_a_long_file(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_corpus import build
        with TemporaryDirectory() as d:
            pages=["Операции организации"]*91+["Абзац 81 · 22. Организация представляет увязку с балансом."]
            root=Path(d)
            build(root/"minfin",[("minfin","Минфин № 12405 · ПБУ 23/2011","a"*64,
                  markdown("a"*64,pages),LINK,"supplement")])
            for q in ["ПБУ 23/2011 увязка с балансом","ПБУ 23/2011 п. 22"]:
                result=discover(root,q,limit=1)
                self.assertEqual(result["items"][0]["page"],92,q)
                self.assertEqual(result["total"],92)

    def test_explicit_and_noisy_standard_ids_rank_the_actual_document_without_hiding_mentions(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_corpus import build
        with TemporaryDirectory() as d:
            root=Path(d)
            def doc(name,letter,body,locator="supplement"):
                return ("minfin",name,letter*64,markdown(letter*64,[body]),LINK,locator)
            build(root/"minfin",[
                doc("Минфин № 12405 · ПБУ 23/2011 · Отчёт о движении денежных средств","a",
                    "Организация показывает сверку денежных эквивалентов с балансом."),
                doc("Минфин № 133537 · ФСБУ 6/2020 · Основные средства","b",
                    "Стоимость амортизируемого объекта.","ocr"),
                doc("Минфин № 2279 · ПБУ 20/03 · Совместная деятельность","c",
                    "По теме см. ПБУ 23/2011 и ФСБУ 6/2020."),
                doc("Минфин № 313791 · КВР и КОСГУ 2026","d","Расходы на материальные запасы."),
                doc("Минфин № 317953 · КВР и КОСГУ 2027","e","Выплаты персоналу."),
                doc("Минфин № 11979 · ПБУ 8/2010","f","Хозяйственные операции.")
            ])
            for q,key in [("ПБУ 23/2011","a"),("п б у 2 3 / 20 11","a"),
                          ("ФСБУ6/2020продолжение","b"),("ФСБУ 6/2020","b"),
                          ("ПБУ20/03","c"),("КВР КОСГУ 2026","d"),("КОСГУ 2027","e"),
                          ("движении денжных средств","a")]:
                with self.subTest(q):
                    page=discover(root,q,limit=1)
                    self.assertTrue(page["items"])
                    self.assertEqual(page["items"][0]["digest"],key*64)
                    self.assertEqual(page["items"][0]["status"],"review")
            page=discover(root,"ПБУ 23/2011")
            self.assertIn("c"*64,{i["digest"] for i in page["items"]})
            all_ids=[discover(root,"ПБУ 23/2011",offset=k,limit=1)["items"][0]["digest"] for k in range(page["total"])]
            self.assertEqual(len(all_ids),len(set(all_ids)))
            self.assertEqual(discover(root,"ПБУ 23/2011","cbr")["total"],0)
            self.assertEqual(discover(root,"ПБУ 23/1990")["counts"]["source"],0)
            self.assertEqual(discover(root,"ПБУ 23/2011",only_mentions=True)["total"],0)

    def test_watch_uses_the_actual_attachments_and_does_not_publish_a_partial_set(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_corpus import search
        title=["Уточнения по движению средств"]
        second=LINK.replace(".zip",".xlsx")
        fail=[False]
        seen=[]
        def serve(req):
            u=str(req.url)
            seen.append(u)
            self.assertEqual(req.content,b"")
            self.assertNotIn("cookie",req.headers)
            self.assertNotIn("authorization",req.headers)
            headers={"Set-Cookie":"untrusted=ignore"}
            if u==publications.HOMES["minfin"]:
                return httpx.Response(200,text=f'<a href="{CARD}">{title[0]}</a>',headers=headers)
            if u==CARD:
                body=f'<p>Свежие новости</p><a href="{LINK}">Скачать</a><a href="{second}">Скачать</a>'
                return httpx.Response(200,text=body,headers=headers)
            if u==LINK:
                body="Изменены проводки" if fail[0] else "Бюджетная отчётность"
                return httpx.Response(200,content=zip_bytes([("a.docx",word(body))]),headers=headers)
            if u==second:
                if fail[0]:
                    return httpx.Response(302,headers={"Location":"https://untrusted.invalid"})
                return httpx.Response(200,content=book(),headers=headers)
            return httpx.Response(503)
        t=httpx.MockTransport(serve)
        with TemporaryDirectory() as d:
            root=Path(d)
            self.assertEqual(publications.refresh(root,t)["minfin"]["new"],1)
            outcome=publications.ingest(root,transport=t)
            self.assertEqual(outcome,dict(review=1,manual=0))
            self.assertEqual(seen[-3:],[CARD,LINK,second])
            self.assertEqual(publications.changes(root)[0]["status"],"review")
            self.assertTrue(discover(root,"отчётность")["items"])
            self.assertTrue(discover(root,"Гранты")["items"])
            self.assertFalse(discover(root,"Свежие новости")["items"])
            self.assertEqual(search(root,"Гранты"),[])
            self.assertEqual(publications.refresh(root,t)["minfin"]["new"],0)
            version=(root/"updates/index.sqlite3").read_bytes()
            fail[0]=True
            title[0]="Новая редакция от 30.12"
            self.assertEqual(publications.refresh(root,t)["minfin"]["new"],1)
            self.assertEqual(publications.ingest(root,transport=t),dict(review=0,manual=1))
            self.assertEqual((root/"updates/index.sqlite3").read_bytes(),version)
            self.assertFalse(discover(root,"проводки")["items"])
            self.assertFalse(any("untrusted.invalid" in u for u in seen))
            fail[0]=False
            title[0]="Повторная публикация"
            publications.refresh(root,t)
            self.assertEqual(publications.ingest(root,transport=t),dict(review=1,manual=0))
            self.assertTrue(discover(root,"отчётность")["items"])

    def test_unknown_download_and_invalid_file_payload_cannot_silently_count_as_complete(self):
        from dataguard.minfin_archive import attachments
        for ext in ["rar","xls","docm","7z"]:
            with self.assertRaises(ValueError):
                attachments(f'<a href="{LINK}">Загрузить</a><a href="{LINK[:-3]+ext}">Скачать</a>')

    def test_minfin_current_links_with_slugs_legacy_paths_and_closed_destinations(self):
        html=(f'<a href="{CARD}-perechen.1_n">Перечень</a><a href="/ru/document/?id_4=313119">Копия</a>'
              f'<a href="/ru/document?id_4=133539-fsbu_52019">Запасы</a>')
        items=publications.discover("minfin",html)
        self.assertEqual({r[0] for r in items},{"313119","133539"})
        self.assertEqual(len(items),2)
        for tail in ("///","-a?url=evil","-..","-a#other","-a%2fb","&url=elsewhere"):
            with self.assertRaises(ValueError):
                publications.discover("minfin",f'<a href="{CARD+tail}">Неверная ссылка</a>')

    def test_attachment_discovery_is_bounded_and_only_ministry_files_are_fetched(self):
        from dataguard.minfin_archive import attachments
        urls=[LINK,OLD,LINK.replace("gov.ru","gov.ru.evil.invalid"),LINK.replace("/12/","/21/"),
              LINK.replace("Budget","../Budget"),LINK+"#x",LINK+"?url=http",LINK.replace("https:","http:"),
              LINK.replace("minfin.gov.ru","evil@minfin.gov.ru"),LINK.replace("zip","exe")]
        html="".join(f'<a href="{x}">Скачать</a>' for x in urls)
        html+=f'<a href="{LINK.removeprefix(SITE)}">Скачать</a>'
        self.assertEqual(set(attachments(html)),{LINK,OLD})
        requests=[]
        def block(req):
            requests.append(req)
            return httpx.Response(302,headers={"Location":LINK})
        for url in urls:
            with self.assertRaises(ValueError):
                publications.get(url,httpx.MockTransport(block))
        self.assertEqual([str(r.url) for r in requests],[LINK,OLD])
        self.assertFalse(any("cookie" in r.headers or "authorization" in r.headers for r in requests))
        with self.assertRaises(ValueError):
            attachments("".join(f'<a href="{LINK.replace("Budget",str(k))}">Скачать</a>' for k in range(101)))


class Import(unittest.TestCase):
    def test_office_generated_clause_numbers_keep_their_own_counter_and_dont_guess_nested_labels(self):
        from dataguard.public_office import word_rows
        numbers="""<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
          <w:abstractNum w:abstractNumId="7"><w:lvl w:ilvl="0"><w:start w:val="1"/>
          <w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum>
          <w:abstractNum w:abstractNumId="8"><w:lvl w:ilvl="0"><w:start w:val="1"/>
          <w:numFmt w:val="upperRoman"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum>
          <w:num w:numId="3"><w:abstractNumId w:val="7"/>
           <w:lvlOverride w:ilvl="0"><w:startOverride w:val="21"/></w:lvlOverride></w:num>
          <w:num w:numId="4"><w:abstractNumId w:val="8"/></w:num>
          <w:num w:numId="5"><w:abstractNumId w:val="7"/></w:num>
        </w:numbering>""".encode()
        def part(n,level,title):
            return (f'<w:p><w:pPr><w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{n}"/></w:numPr>'
                    f'</w:pPr><w:r><w:t>{title}</w:t></w:r></w:p>')
        more=part(3,0,"Суммы")+part(4,0,"Раздел")+part(3,1,"Деталь")+part(3,0,"Сверка")+part(5,0,"Итог")
        raw=word("Заголовок",more,[("word/numbering.xml",numbers)])
        self.assertEqual([x[1][0] for x in word_rows(raw)][-5:],
                         ["21. Суммы","I. Раздел","Деталь","22. Сверка","1. Итог"])

    def test_windows_legacy_names_with_redundant_utf8_are_accepted_only_when_identical(self):
        import struct,zlib
        from dataguard.public_office import members
        legacy="План.docx".encode("cp866")
        for alias in ("План.docx","Чужой.docx","../file.docx"):
            item=ZipInfo("file.docx")
            value=b"\x01"+struct.pack("<I",zlib.crc32(legacy))+alias.encode()
            item.extra=struct.pack("<HH",0x7075,len(value))+value
            data=zip_bytes([(item,word("Указания"))]).replace(b"file.docx",legacy)
            if alias=="План.docx":
                self.assertEqual(list(members("f.zip",data))[0][0],alias)
            else:
                with self.assertRaises(ValueError):
                    list(members("f.zip",data))

    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.folder=self.root/"minfin"
        self.inbox=self.folder/"inbox"
        self.inbox.mkdir(parents=True)
        self.index=self.root/"knowledge/minfin/index.sqlite3"
        self.put("Budget_2026-27.zip",zip_bytes([("норма.docx",word("Учёт выданных гарантий")),
                                               ("справочник.xlsx",book())]))

    def put(self,name,raw):
        (self.folder/"links.txt").write_text(f"313119 2026/12/{name}\n")
        (self.inbox/name).write_bytes(raw)

    def test_one_archive_becomes_two_addressable_search_only_sources_with_physical_anchors(self):
        from dataguard.minfin_archive import build
        from dataguard.discovery import discover
        from dataguard.regulatory_corpus import search
        result=build(self.root)
        self.assertEqual(result["articles"],1)
        self.assertEqual(result["files"],1)
        self.assertEqual(result["documents"],2)
        self.assertEqual(result.get("candidates",0),0)
        self.assertEqual(search(self.root/"knowledge","гарантий"),[])
        passages=discover(self.root/"knowledge","выданных гарантий","minfin")["items"]
        self.assertTrue(passages)
        self.assertTrue(all(p["url"]==LINK and p["locator"]=="supplement" for p in passages))
        body=discover(self.root/"knowledge","Гранты","minfin")["items"][0]
        self.assertEqual(body["locator"],"worksheet")
        catalog=json.loads((self.folder/"manifest.json").read_text())
        self.assertEqual({p["member"] for p in catalog},{"норма.docx","справочник.xlsx"})
        sha=hashlib.sha256((self.inbox/"Budget_2026-27.zip").read_bytes()).hexdigest()
        self.assertEqual({p["parent"] for p in catalog},{sha})
        self.assertEqual({p["article"] for p in catalog},{CARD})
        for p in catalog:
            path=self.folder/"markdown"/(p["digest"]+".md")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),p["markdown"])
            body=path.read_text()
            if p["member"].endswith("xlsx"):
                self.assertIn("Регион",body)
                self.assertIn("A3",body)
                self.assertIn("0102",body)
                self.assertIn("B3",body)
                self.assertIn("121",body)
                self.assertIn("Вторая",body)
            else:
                self.assertIn("Таблица 1",body)
                self.assertIn("строка 1",body)
                self.assertIn("Оценочные",body)
        self.assertEqual(build(self.root),result)

    def test_non_document_archives_external_execution_and_suspicious_members_fail_closed(self):
        from dataguard.minfin_archive import build
        build(self.root)
        index=self.index.read_bytes()
        manifest=(self.folder/"manifest.json").read_bytes()
        item=ZipInfo("part.docx")
        item.external_attr=0o120777<<16
        good=word("Государственные субсидии")
        for content in [b"<!doctype html>blocked",zip_bytes([("../x.docx",good)]),
                        zip_bytes([("a.docx",good),("A.docx",good)]),
                        zip_bytes([("doc.docx",good),("child.zip",b"PK")]),
                        zip_bytes([("a.docx",good),("b.exe",b"MZ")]),
                        zip_bytes([(item,good)]),
                        zip_bytes([("a.docx",word("запасы",others=[("word/vbaProject.bin",b"any")]))]),
                        zip_bytes([("a.docx",zip_bytes([("word/document.xml",b'<!DOCTYPE a [<!ENTITY x "x">]><a>&x;</a>')]))]),
                        zip_bytes([("a.xlsx",book(True))]),
                        zip_bytes([])]:
            (self.inbox/"Budget_2026-27.zip").write_bytes(content)
            with self.assertRaises(ValueError):
                build(self.root)
            self.assertEqual(self.index.read_bytes(),index)
            self.assertEqual((self.folder/"manifest.json").read_bytes(),manifest)
        self.assertFalse((self.root/"x.docx").exists())

    def test_symlink_duplicate_filenames_and_invalid_local_links_are_blocked(self):
        from dataguard.minfin_archive import build
        for line in ["1 2026/12/../file.docx","1 2026/00/abc.docx","1 2026/12/x.docx 2025/10/x.docx",
                     "1 2026/12/unknown.docx","x 2026/12/Budget_2026-27.zip"]:
            (self.folder/"links.txt").write_text(line)
            with self.assertRaises(ValueError):
                build(self.root)
        (self.folder/"links.txt").write_text("1 2026/12/alternate.zip")
        (self.inbox/"alternate.zip").symlink_to(self.inbox/"Budget_2026-27.zip")
        with self.assertRaises(ValueError):
            build(self.root)
        self.assertFalse(self.index.exists())

    def test_pdf_converted_before_use_with_original_page_anchors_and_ocr_kept_separate(self):
        from dataguard.minfin_archive import build
        from dataguard.public_ocr import recover,sha
        from dataguard.discovery import discover
        raw=b"%PDF-1.6 Test"
        digest=hashlib.sha256(raw).hexdigest()
        self.put("test.pdf",raw)
        first=markdown(digest,["Документ о резервах","","Расшифровка"])
        with patch("dataguard.minfin_archive.convert_public",return_value=first) as convert:
            build(self.root)
            convert.assert_called_once_with(raw)
        path=self.folder/"markdown"/(digest+".md")
        self.assertEqual(path.read_text(),first)
        recover(self.inbox/"test.pdf",path,sha(path),self.folder/"ocr",lambda *_:("Арендные каникулы",97))
        with patch("dataguard.minfin_archive.convert_public",side_effect=AssertionError):
            build(self.root)
        hit=discover(self.root/"knowledge","арендные каникулы","minfin")["items"][0]
        self.assertEqual((hit["page"],hit["locator"],hit["quality"]),(2,"ocr","review"))
        self.assertEqual(path.read_text(),first)
        path.write_text(first+"    подмена")
        with self.assertRaises(ValueError):
            build(self.root)

    def test_office_field_codes_external_targets_deletions_and_hidden_runs_stay_out_of_search(self):
        from dataguard.minfin_archive import build
        body=word("Обязательства",'<w:p><w:r><w:instrText>URL_MARKER</w:instrText></w:r>'
                  '<w:r><w:rPr><w:vanish/></w:rPr><w:t>HIDDEN_MARKER</w:t></w:r>'
                  '<w:del><w:r><w:t>OLD_MARKER</w:t></w:r></w:del></w:p>',
                  [("word/_rels/document.xml.rels",b"PUBLIC_TARGET")])
        self.put("word.docx",body)
        build(self.root)
        text=next((self.folder/"markdown").glob("*.md")).read_text()
        self.assertIn("Обязательства",text)
        self.assertNotIn("MARKER",text)
        self.assertNotIn("PUBLIC_TARGET",text)
