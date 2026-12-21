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
