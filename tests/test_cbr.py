import unittest
from dataguard import cbr


HTML = """<div class="results_counter">1 документ найден</div>
<div class="cross-result" data-doc-id="42">
<span class="number col-md-3">№&nbsp;112-П</span>
<span class="date col-md-2">от 01.02.2020</span>
<div class="title"><a href="/Crosscut/LawActs/File/42">О <span>капитале</span></a></div>
<div class="subtitle">Официально опубликовано 05.02.2020.</div>
<div class="source">Положение Банка России</div></div>"""


class CatalogTest(unittest.TestCase):
    def test_related_publications_are_typed_and_not_truncated_to_eight(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from dataguard.regulations import lookup_with_hint

        base, = cbr.parse(HTML)
        base = dict(base, number="590-П", title="О резервах по ссудам")
        items = [base] + [dict(base, id=str(100+i), number=f"{500+i}-У", source="Указание Банка России",
                              title="О внесении изменений в Положение № 590-П") for i in range(10)]
        for idx,(title,kind) in enumerate((
            ("О применении изменений в 590-П","Информационное письмо"),
            ("О признании утратившим силу пункта 3 Положения 590-П","Указание"),
            ("О внесении изменений в Положение 1590-П","Указание"),
            ("О внесении изменений в 112-П и признании утратившим силу пункта 590-П","Указание"),
            ("О внесении изменений в 590 – П","Указание"),
            ("Об особенностях применения 590-П","Указание"))):
            items.append(dict(base,id=str(200+idx),number=f"{600+idx}-У",source=kind,title=title))
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)), \
                patch.object(cbr,"fetch",side_effect=AssertionError):
            root=Path(folder)
            (root/"catalog.json").write_text(json.dumps(dict(items=items,count=len(items),fetched="2026-12-21")))
            cbr.build(root)
            def hits(q):
                return lookup_with_hint(q)[0]
            amendments = hits("Какие поправки к 590‑П?")
            self.assertEqual(len(amendments),11)
            self.assertEqual({x["relation"] for x in amendments},{"amendment"})
            self.assertTrue(all("сверк" in x["summary"] and "limit_pct" not in x for x in amendments))
            self.assertTrue(hits("Письма по 590-П")[0]["title"].startswith("600-У"))
            self.assertEqual(len(hits("Отмена 590-П")),1)
            related = hits("Что связано с 590-П?")
            self.assertEqual(len(related),15)
            self.assertEqual({x["relation"] for x in related},{"amendment","letter","repeal","mention"})
            self.assertFalse(hits("Поправки к 590-П и 112-П"))
            for q in ("Поправки к 33н и 590-П", "Объясни 33н и 590-П"):
                facts, hint = lookup_with_hint(q)
                self.assertFalse(facts)
                self.assertIn("один номер", hint)
            self.assertFalse(hits("Действует ли сейчас 590-П?"))
            for question in ("Что такое 590-П простыми словами?", "Как проверить резерв по ссуде?"):
                answer = hits(question)
                self.assertEqual(len(answer),1)
                self.assertIn("задолженности", answer[0]["summary"])
                self.assertIn("590-П", answer[0]["title"])
                self.assertIn("DataGuard",answer[0]["clause"])
                self.assertNotIn("limit_pct",answer[0])


    def test_cbr_search_filters_examples_before_limiting_hits(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        row, = cbr.parse(HTML)
        with TemporaryDirectory() as folder, patch.object(cbr,"ROOT",Path(folder)), \
             patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
            root = Path(folder)
            (root/"files").mkdir()
            (root/"catalog.json").write_text(json.dumps(dict(items=[row], count=1, fetched="2026-12-21")))
            cbr.archive(None,row,root/"files")
            with patch.object(cbr,"pages",return_value=["Пример расчета. Лимит 999."]*6 +
                              ["Лимит пересматривается на отчетную дату."]):
                cbr.build(root)
            self.assertEqual([x["page"] for x in cbr.search("112-П лимит")],[7])


    def test_extract(self):
        item, = cbr.parse(HTML)
        self.assertEqual((item["id"], item["number"], item["title"]), ("42", "112-П", "О капитале"))
        self.assertEqual(item["date"], "2020-02-01")
        self.assertIn("05.02.2020", item["subtitle"])
        self.assertEqual(item["url"], "https://cbr.ru/Crosscut/LawActs/File/42")

    def test_reject_foreign_source(self):
        for url in ["//evil.test/", "http://cbr.ru/", "https://cbr.ru@evil.test/", "/../admin"]:
            self.assertFalse(cbr.allowed(url))

    def test_incomplete_or_duplicate_catalog(self):
        row, = cbr.parse(HTML)
        for items in ([], [row], [row, row]):
            with self.assertRaises(ValueError):
                cbr.validate(items, 2)

    def test_download_cache_and_refuse_html(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        item, = cbr.parse(HTML)
        with TemporaryDirectory() as folder, patch.object(cbr, "fetch") as request:
            request.return_value = b"<html>not an act</html>"
            with self.assertRaises(ValueError):
                cbr.archive(None, item, Path(folder))
            request.return_value = b"%PDF-1.6 test"
            first = cbr.archive(None, item, Path(folder))
            self.assertEqual(first.read_bytes(), request.return_value)
            self.assertEqual(first, cbr.archive(None, item, Path(folder)))
            self.assertEqual(request.call_count, 2)

    def test_analysis_is_a_review_queue_not_legal_status(self):
        item, = cbr.parse(HTML)
        item["title"] = "О внесении изменений в Положение Банка России № 590-П о резервах"
        self.assertIn("590-П", cbr.analyze(item)["references"])
        self.assertIn("amendment", cbr.analyze(item)["flags"])
        item["title"] = "О признании утратившим силу Указания № 123-У"
        self.assertIn("repeal", cbr.analyze(item)["flags"])
        self.assertEqual(cbr.changes({"1":"abc", "2":"abc"}, {"2":"def", "3":"def"}),
                         {"new":["3"], "changed":["2"], "missing":["1"]})

    def test_offline_page_and_atomic_index(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        import json
        from dataguard.regulations import lookup
        with TemporaryDirectory() as folder, patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
            root = Path(folder)
            (root / "files").mkdir()
            item, = cbr.parse(HTML)
            path = cbr.archive(None, item, root / "files")
            catalog = dict(items=[item], count=1, fetched="2026-12-21")
            (root / "catalog.json").write_text(json.dumps(catalog))
            with patch.object(cbr, "pages", return_value=["О капитале", "Оценка ликвидности банка"]):
                cbr.build(root)
            with patch.object(cbr, "ROOT", root):
                hit = lookup("112-П ликвидность")[0]
                self.assertEqual(hit["page"], 2)
                self.assertIn("применим", hit["summary"])
                self.assertEqual(lookup("112-П")[0]["url"], item["url"]+"#page=1")
                self.assertEqual(lookup("ЦБ ликвидность")[0]["page"], 2)
                self.assertEqual(lookup("999999-П"), [])
                self.assertEqual(cbr.pdf("42", hit["sha256"]), path.read_bytes())
                path.write_bytes(b"corrupt")
                with self.assertRaises(ValueError):
                    cbr.pdf("42", hit["sha256"])
                with self.assertRaises(ValueError):
                    cbr.build(root)
                self.assertEqual(lookup("ЦБ ликвидность")[0]["page"], 2)

    def test_official_supplement_does_not_replace_base_with_amendment(self):
        item, = cbr.parse(HTML)
        base = {**item, "url":cbr.HOME}
        official = HTML.replace('data-doc-id="42"', '').replace('/Crosscut/LawActs/File/42', '/Queries/UniDbQuery/File/90134/20')
        publication, = cbr.parse(official)
        self.assertEqual(publication["id"], "official20")
        merged = cbr.merge([base], [publication, {**publication, "id":"official21", "number":"66-У"}])
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["id"], "42")
        self.assertEqual(merged[0]["url"], publication["url"])
        self.assertEqual(merged[1]["number"], "66-У")

    def test_extract_keeps_blank_pages_and_reuses_cached_text(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as folder, patch("subprocess.run") as extract:
            data = b"%PDF-1.6 test"
            extract.return_value.stdout = "Начало\f\fЛиквидность\f".encode()
            self.assertEqual(cbr.pages(data, Path(folder)), ["Начало", "", "Ликвидность"])
            cbr.pages(data, Path(folder))
            self.assertEqual(extract.call_count, 1)

    def test_issue_or_unavailable_pdf_does_not_invent_act_page(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        row, = cbr.parse(HTML)
        issue = dict(row, url="https://cbr.ru/Publ/Vestnik/ves123.pdf")
        missing = dict(row, id="43", number="123-У", url=cbr.HOME)
        with TemporaryDirectory() as folder, patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
            root = Path(folder)
            (root / "files").mkdir()
            (root / "catalog.json").write_text(json.dumps(dict(items=[issue, missing], count=2, fetched="2026-12-21")))
            cbr.archive(None, issue, root / "files")
            with patch.object(cbr, "pages", return_value=["Соседняя статья"]):
                cbr.build(root)
            with patch.object(cbr, "ROOT", root):
                self.assertEqual(cbr.search("112-П соседняя"), [])
                self.assertIsNone(cbr.search("112-П")[0]["page"])
                self.assertIsNone(cbr.search("123-У")[0]["page"])
                self.assertNotIn("cbr_pdf", cbr.search("123-У")[0])
                self.assertIn("Вестник", cbr.search("соседняя")[0]["title"])

    def test_release_can_be_restored_offline_and_modified_pdf_is_rejected(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        row, = cbr.parse(HTML)
        with TemporaryDirectory() as folder, patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
            root = Path(folder)
            (root / "files").mkdir()
            (root / "catalog.json").write_text(json.dumps(dict(items=[row], count=1, fetched="2026-12-21")))
            path = cbr.archive(None, row, root / "files")
            with patch.object(cbr, "pages", return_value=["Начало документа"]):
                cbr.build(root)
                cbr.bundle(root)
                from zipfile import ZipFile
                with ZipFile(root / "release" / "cbr-001.zip") as archive:
                    self.assertEqual(archive.infolist()[0].date_time, (1980, 1, 1, 0, 0, 0))
                restored = root / "offline"
                cbr.restore(root / "release", restored)
                self.assertEqual((restored / "files" / path.name).read_bytes(), path.read_bytes())
                with patch.object(cbr, "ROOT", restored):
                    self.assertEqual(cbr.search("112-П")[0]["page"], 1)
                path.write_bytes(b"%PDF-1.6 changed")
                with self.assertRaises(ValueError):
                    cbr.bundle(root)

    def test_resolve_only_explicit_cbr_attachments(self):
        row, = cbr.parse(HTML)
        self.assertEqual(cbr.attachment(row, '<a href="/Queries/UniDbQuery/File/90134/156">№ 112-П</a>'),
                         'https://cbr.ru/Queries/UniDbQuery/File/90134/156')
        self.assertIsNone(cbr.attachment(row, '<a href="/Queries/UniDbQuery/File/90134/42">№ 666-И</a>'))
        self.assertIsNone(cbr.attachment(row, '<a href="https://evil.test/file.pdf">№ 112-П</a>'))

    def test_docx_text_and_binary_attachments_are_not_served_as_pdf(self):
        import io
        from zipfile import ZipFile
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>Отчетность</w:t></w:r></w:p></w:document>')
        self.assertEqual(cbr.format_of(content.getvalue()), "docx")
        self.assertEqual(cbr.document_text(content.getvalue()), ["Отчетность"])
        self.assertEqual(cbr.format_of(b"Rar!\x1a\x07\x00test"), "rar")
        with self.assertRaises(ValueError):
            cbr.format_of(b"<html>not an attachment</html>")

    def test_update_log_and_changes_lookup_only_return_review_candidates(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from dataguard.regulations import lookup
        row, = cbr.parse(HTML)
        new = dict(row, id="43", number="123-У", title="О внесении изменений в Положение № 112-П")
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)):
            root = Path(folder)
            for batch in [[row], [dict(row, title="Новое название"), new]]:
                (root / "catalog.json").write_text(json.dumps(dict(items=batch, count=len(batch), fetched="2026-12-21")))
                cbr.build(root)
            self.assertEqual(cbr.report(root)["delta"], {"changed":1, "new":1})
            self.assertIn("123-У", lookup("Изменения 112-П")[0]["title"])
            self.assertIn("сверк", lookup("Изменения 112-П")[0]["summary"])
            self.assertEqual(len(lookup("Обновления ЦБ")), 2)
            self.assertTrue(all("limit_pct" not in hit for hit in lookup("Обновления ЦБ")))

    def test_title_and_nonstandard_number_search_when_text_is_absent(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        row, = cbr.parse(HTML)
        letter = dict(row, title="Проверка кредитных историй", number="ИН-09-10/56", date="0001-01-01")
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)):
            root = Path(folder)
            (root / "catalog.json").write_text(json.dumps(dict(items=[letter], count=1, fetched="2026-12-21")))
            cbr.build(root)
            for question in ("ИН-09-10/56", "ЦБ кредитных историй"):
                hit = cbr.search(question)[0]
                self.assertIsNone(hit["page"])
                self.assertNotIn("0001", hit["title"])
                self.assertIn("карточка", hit["summary"])

    def test_pdf_extractor_failure_does_not_invent_fulltext(self):
        from unittest.mock import patch
        import subprocess
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as folder, patch("subprocess.run", side_effect=subprocess.TimeoutExpired("pdf",1)):
            self.assertEqual(cbr.index_text(b"%PDF-1.6 test", Path(folder)), ("unreadable", []))

    def test_follow_only_official_redirect_chain(self):
        import httpx
        from unittest.mock import patch
        url = "https://cbr.ru/Publ/Vestnik/ves123.pdf"
        def send(req):
            if req.url.path.startswith("/Publ/"):
                return httpx.Response(302, headers={"location":"/ref/vestnik/ves123.pdf"})
            if req.url.path.startswith("/ref/"):
                return httpx.Response(302, headers={"location":"/Queries/XsltBlock/File/144005/-1/ves123.pdf"})
            return httpx.Response(200, content=b"%PDF-1.6 test")
        with httpx.Client(transport=httpx.MockTransport(send)) as client, patch("time.sleep"):
            self.assertTrue(cbr.fetch(client, url).startswith(b"%PDF-"))
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(302, headers={"location":"//evil.test/"}))) as client:
            with self.assertRaises(ValueError):
                cbr.fetch(client, url)

    def test_exact_filename_can_identify_act_on_official_page(self):
        item, = cbr.parse(HTML)
        url = "/Content/Document/File/1234/112-p.pdf"
        self.assertEqual(cbr.attachment(item, f'<a href="{url}">Положение Банка России</a>'), "https://cbr.ru"+url)

    def test_large_publication_fits_and_stream_overflow_is_rejected(self):
        import httpx
        from unittest.mock import patch
        self.assertGreaterEqual(cbr.LIMIT, 228135358)  # 5851-У
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"12345"))) as client:
            with patch.object(cbr, "LIMIT", 4), self.assertRaises(ValueError):
                cbr.fetch(client, "https://cbr.ru/Queries/UniDbQuery/File/90134/2401")

    def test_legacy_doc_only_accepts_one_bounded_ole_stream(self):
        from unittest.mock import patch
        from zipfile import ZipFile
        from io import BytesIO
        doc = bytes.fromhex("d0cf11e0a1b11ae1") + b"word"
        def package(name):
            output = BytesIO()
            with ZipFile(output, "w") as archive:
                archive.writestr(name, doc)
            return output.getvalue()
        with patch("shutil.which", return_value="/usr/bin/antiword"), patch("subprocess.run") as run:
            run.return_value.stdout = "Инструкция\nОтчетность".encode()
            self.assertEqual(cbr.legacy_text(package("act.doc")), ["Инструкция", "Отчетность"])
            self.assertEqual(run.call_args.kwargs["input"], doc)
            self.assertEqual(cbr.legacy_text(package("act.exe")), [])
            run.assert_called_once()

    def test_legacy_issue_detects_encoding_and_never_links_doc_as_local_pdf(self):
        value = "ВЕСТНИК БАНКА РОССИИ"
        self.assertEqual(cbr.russian_text(value.encode("cp1251").decode("latin1")), value)
        self.assertEqual(cbr.russian_text(value), value)
        card = cbr.card(dict(status="issue_doc", page=2, number="42-У", stamp="2002-01-01",
                             url=cbr.HOME, digest="a"*64, fetched="2026-12-21", excerpt="Фрагмент"))
        self.assertIn("Вестник", card["title"])
        self.assertNotIn("cbr_pdf", card)
        self.assertIsNone(card["page"])

    def test_attachment_uses_own_adjacent_number_and_date(self):
        item, = cbr.parse(HTML)
        link = "/Queries/UniDbQuery/File/85920?fileId=-1&amp;scope=123"
        html = (f'<a href="{link}">Стандарт</a></div>'
                '<div class="document-regular_comment">от 01.02.2020 № 112-П</div>')
        self.assertEqual(cbr.attachment(item, html), "https://cbr.ru" + link.replace("&amp;","&"))
        self.assertIsNone(cbr.attachment(item, html.replace("01.02", "02.02")))

    def test_parallel_cache_writers_use_private_temporary_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            temp = Path(folder) / "index.tmp"
            temp.write_bytes(b"other writer")
            cbr.save(Path(folder) / "index", b"new")
            self.assertEqual(temp.read_bytes(), b"other writer")

    def test_release_prefers_small_volumes_and_never_splits_a_pdf(self):
        self.assertLessEqual(cbr.PART_SIZE, 48 * 1024**2)
        self.assertTrue(cbr.next_volume(cbr.PART_SIZE - 1, 2))
        self.assertFalse(cbr.next_volume(0, cbr.PART_SIZE + 1))

    def test_scoped_verified_pages_prevent_cross_act_matches_and_detect_corruption(self):
        import hashlib
        from dataguard import regulatory_index as curated
        from dataguard.regulations import lookup
        from unittest.mock import patch
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile
        files = {"cbr":b"%PDF-1.6 cbr", "basic":b"%PDF-1.6 basic"}
        docs = {key:curated.Document(curated.DOCUMENTS[key].title,curated.DOCUMENTS[key].url,
                                     1,1,hashlib.sha256(data).hexdigest()) for key,data in files.items()}
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)), patch.dict(curated.DOCUMENTS, docs, clear=True):
            path = Path(folder)/"verified.zip"
            with ZipFile(path,"w") as archive:
                for key, data in files.items():
                    archive.writestr(key+".pdf",data)
            with patch.object(curated, "extract", side_effect=[[(1,"Норматив ликвидности")],[(1,"Капитал банка")]]):
                cbr.install_verified(path, Path(folder))
            hit = lookup("220-И ликвидность")[0]
            self.assertEqual(hit["title"],docs["cbr"].title)
            self.assertEqual(cbr.pdf(hit["cbr_pdf"],hit["sha256"]),files["cbr"])
            self.assertEqual(lookup("220-И капитал"), [])
            with ZipFile(path,"w") as archive:
                archive.writestr("cbr.pdf",b"incorrect")
            with self.assertRaises(ValueError):
                cbr.install_verified(path,Path(folder))
            self.assertEqual(lookup("220-И ликвидность")[0],hit)

    def test_quality_screen_flags_mojibake_and_short_text_for_human_review(self):
        self.assertEqual(cbr.text_quality("H0pMaTuB liquidity " * 120), "low_cyrillic")
        self.assertEqual(cbr.text_quality("Содержание"), "short")
        self.assertEqual(cbr.text_quality("Указание Банка России " * 100), "text")
        self.assertEqual(cbr.text_quality(""), "empty")

    def test_ocr_citation_is_versioned_and_keeps_real_page_number(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        row, = cbr.parse(HTML)
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)), patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
            root = Path(folder)
            (root / "files").mkdir()
            (root / "catalog.json").write_text(json.dumps(dict(items=[row], count=1, fetched="2026-12-21")))
            file = cbr.archive(None, row, root / "files")
            with patch.object(cbr, "pages", return_value=["",""]):
                cbr.build(root)
                from dataguard import cbr_ocr
                with patch.object(cbr_ocr,"recognize",return_value=[(2,"Качество резервов по ссудам")]):
                    cbr_ocr.run(root, ["112-П"], limit=2)
                hit = cbr.search("112-П резервов")[0]
                self.assertEqual(hit["page"], 2)
                self.assertIn("OCR", hit["summary"])
                file.write_bytes(b"%PDF-1.6 other")
                cbr.build(root)
                self.assertEqual(cbr.search("112-П резервов"), [])

    def test_explicit_act_and_topic_cannot_fall_back_to_an_unrelated_threshold(self):
        from dataguard.regulations import lookup
        from unittest.mock import patch
        self.assertEqual(lookup("Н6 по 115-ФЗ"), [])
        with patch.object(cbr, "search", return_value=[]) as search:
            self.assertEqual(lookup("221-И кредитный риск"), [])
            search.assert_called_once_with("221-И кредитный риск")
            self.assertEqual(lookup("Инструкция Банка России № 221-И")[0]["page"], 18)
            self.assertEqual(lookup("Н6 по 221-И")[0]["limit_pct"], "20")

    def test_exact_page_prefers_the_requested_original_and_reports_empty_scans(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from dataguard import cbr_ocr
        from dataguard.regulations import lookup
        row = dict(cbr.parse(HTML)[0], number="220-И")
        with TemporaryDirectory() as folder, patch.object(cbr, "ROOT", Path(folder)):
            root = Path(folder)
            (root / "files").mkdir()
            (root / "catalog.json").write_text(json.dumps(dict(items=[row], count=1, fetched="2026-12-21")))
            with patch.object(cbr, "fetch", return_value=b"%PDF-1.6 test"):
                path = cbr.archive(None, row, root / "files")
            with patch("subprocess.run") as extract:
                extract.return_value.stdout = ("Страница первая\f\f" + "ABCD " * 120 + "\f").encode()
                cbr.build(root)
            with patch.object(cbr, "fetch", side_effect=AssertionError), patch("subprocess.run", side_effect=AssertionError):
                hit, = lookup("220-И, стр. 2")
                self.assertEqual((hit["page"],hit["page_count"],hit["cbr_pdf"]), (2,3,"42"))
                self.assertIn("нет текста", hit["summary"].lower())
                self.assertNotIn("Страница первая", hit["summary"])
                self.assertTrue(hit["url"].endswith("#page=2"))
                self.assertNotIn("ABCD", lookup("220-И страница 3")[0]["summary"])
                for q in ["220-И стр. 0", "220-И стр. 4", "220-И стр. 1–3",
                          "220-И и 221-И стр. 1", "Н6 по 220-И стр. 10000"]:
                    self.assertEqual(lookup(q), [], q)
                with patch.object(cbr_ocr, "recognize", return_value=[(2,"Качество резервов по ссудам")]):
                    cbr_ocr.run(root, ["220-И"], limit=3)
                page, = lookup("Покажи страницу 2 из 220‑И")
                self.assertIn("OCR", page["summary"])
                self.assertIn("Качество резервов", page["summary"])
                path.unlink()
                self.assertEqual(lookup("220-И стр. 2"), [])
