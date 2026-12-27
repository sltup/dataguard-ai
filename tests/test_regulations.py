import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dataguard.regulations import assess, lookup
from dataguard.regulatory_index import DOCUMENTS, build, download, extract, search_pages


class RegulationsTest(unittest.TestCase):
    def test_group_disclosure_does_not_confuse_dbf_code_separator_with_duplicate_suffix(self):
        # Form 805 uses H20_2 as the reporter's code. A second alias is still a duplicate.
        values=self.results("group",{"H20_2":"10.90","H20.1":"10.65","H20_4":None})
        self.assertEqual(values["Н20.2"]["status"],"within")
        self.assertEqual(values["Н20.4"]["status"],"missing")
        doubled=self.results("group",{"H20_2":"10.90","Н20.2":"10.90"})
        self.assertEqual(doubled["Н20.2"]["status"],"invalid")
        self.assertEqual(self.results("basic",{"Н6":2,"Н6_2":2})["Н6"]["status"],"invalid")
    def test_examples_are_not_basel_requirements(self):
        import sqlite3
        from contextlib import closing
        from dataguard.basel import SCHEMA, search_basel
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(SCHEMA)
                for ref, text in [("RBC20.1","Illustrative example: capital is 999."),
                                  ("RBC20.2","Capital must be assessed. For example, capital is 999. Exceptions apply.")]:
                    db.execute("INSERT INTO basel VALUES(?,?,?,?,?,?,?,?,?)",
                               (text,ref,1,1,"2026-01-01","pdf","https://www.bis.org/test","digest","today"))
            facts = search_basel("capital",path)
            self.assertEqual(len(facts),1)
            self.assertIn("Exceptions apply",facts[0]["summary"])
            self.assertNotIn("999",facts[0]["summary"])
            self.assertFalse(search_basel("RBC20.1",path))

    def test_page_example_heading_before_snippet_still_blocks_hit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"index.sqlite3"
            pages = [(1,"Пример расчета. " + "условные данные "*60 + "лимит 999"),
                     (2,"Лимит устанавливается на отчетную дату.")]
            with patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture"), \
                 patch("dataguard.regulatory_index.extract",return_value=pages):
                build(path)
            hits = search_pages("лимит",path,source="cbr")
            self.assertEqual([x["page"] for x in hits],[2])


    def test_priority_and_authority_are_independent_of_missing_or_suspect_data(self):
        primary = self.results("basic", {"Н6":23})
        self.assertEqual((primary["Н6"]["framework"],primary["Н6"]["severity"]),("cbr","critical"))
        self.assertEqual(primary["Н3"]["severity"],"data_quality")
        benchmark = self.results("basel", {"CET1":3,"LCR":92})
        self.assertEqual((benchmark["CET1"]["framework"],benchmark["CET1"]["severity"]),("basel","advisory"))
        self.assertFalse(any(f["severity"]=="critical" for f in benchmark.values()))

    def test_library_prioritizes_cbr_and_never_substitutes_basel_for_a_russian_query(self):
        with patch("dataguard.regulations.cbr.search",return_value=[{"title":"ЦБ"}]), \
                patch("dataguard.regulations.search_basel",side_effect=AssertionError):
            self.assertEqual(lookup("достаточность капитала")[0]["title"],"ЦБ")
        with patch("dataguard.regulations.cbr.search",return_value=[]), \
                patch("dataguard.regulations.search_pages",return_value=[{"url":"https://www.bis.org/report"}]), \
                patch("dataguard.regulations.search_basel",side_effect=AssertionError):
            for text in ("ЦБ РФ капитал","LCR по ЦБ РФ","Банк России CET1","ЦБ РФ RBC20.4"):
                self.assertEqual(lookup(text),[])
        mixed = lookup("Н6 и LEX")
        self.assertEqual([r["framework"] for r in mixed],["cbr","cbr","basel"])
        self.assertEqual(lookup("Basel CET1")[0]["framework"],"basel")

    def results(self, scope, fields, day="2026-11-30"):
        return {f["code"]: f for f in assess(scope, day, fields)}

    def test_separate_signals_for_quality_threshold_and_guidance(self):
        rows = self.results("basic", {"Н6":23, "Н3":"ошибка", "Н1.0":3, "N1.0":4, "Н1.2":6})
        self.assertEqual(rows["Н6"]["signal"], "regulatory_threshold")
        self.assertIn("221-И", rows["Н6"]["document"])
        self.assertEqual(rows["Н1.2"]["signal"], "within")
        for code, reason in [("Н1.0","дубл"), ("Н3","число"), ("Н25","нет значения")]:
            self.assertEqual(rows[code]["signal"], "data_quality")
            self.assertIn(reason, rows[code]["summary"].lower())
            self.assertNotIn("margin_pp", rows[code])
        self.assertEqual(self.results("basel", {"CET1":3})["CET1"]["signal"], "benchmark")
        self.assertEqual(self.results("basel", {"LCR":92})["LCR"]["signal"], "review")

    def test_separate_signals_scale_shift_and_robust_history(self):
        history = [{"Н6":v} for v in [18, 19, 18, 17, 18, 18, 19]]
        def risk(value, prior):
            return {row["signal"]:row for row in assess("basic", "2026-11-30", {"Н6":value}, history=prior)
                    if row["code"] == "Н6"}
        scale = risk(1800, history)
        self.assertEqual(set(scale), {"data_quality", "regulatory_threshold"})
        self.assertIn("100", scale["data_quality"]["summary"])
        self.assertEqual(scale["regulatory_threshold"]["value_pct"], "1800")
        self.assertEqual(set(risk(65, history)), set(scale))
        self.assertEqual(set(risk(21, history)), {"regulatory_threshold"})
        self.assertEqual(set(risk(65, history[:1])), {"regulatory_threshold"})
        for value in ("Н/Д", 0.18, 0):
            self.assertEqual(set(risk(value, history)), {"data_quality"})

    def test_distinct_review_actions_never_change_reported_numbers(self):
        fields = {"Н6":1800, "Н3":"2a", "Н1.0":None, "Н25":23, "N25":25}
        baseline = fields.copy()
        rows = assess("basic","2026-11-30",fields,history=[{"Н6":18}]*6)
        self.assertEqual(baseline,fields)
        risk, suspected = [r for r in rows if r["code"] == "Н6"]
        self.assertIn("применим", risk["next_step"])
        self.assertIn("процент", suspected["next_step"])
        self.assertEqual(suspected["value_pct"], "1800")
        self.assertIn("формат", next(r for r in rows if r["code"]=="Н3")["next_step"])
        self.assertIn("дубл", next(r for r in rows if r["code"]=="Н25")["next_step"])
        self.assertTrue(all("next_step" in r for r in rows if r["signal"]=="data_quality"))

    def test_license_is_material_and_no_rounding_before_comparison(self):
        fields = {"H6": "23", "Н1.0": "7,99999", "Н1.2": "6", "N3": 50}
        basic = self.results("basic", fields)
        universal = self.results("universal", fields)
        self.assertEqual(set(basic), {"Н1.0", "Н1.2", "Н3", "Н6", "Н25"})
        self.assertEqual(basic["Н6"]["margin_pp"], "-3")
        self.assertEqual(basic["Н6"]["status"], "outside")
        self.assertIn("221-И", basic["Н6"]["document"])
        self.assertEqual(universal["Н6"]["margin_pp"], "2")
        self.assertEqual(universal["Н6"]["status"], "within")
        self.assertEqual(universal["Н1.0"]["margin_pp"], "-0.00001")
        self.assertEqual(basic["Н1.2"]["status"], "within")
        self.assertEqual(basic["Н3"]["status"], "within")
        self.assertEqual(basic["Н25"]["status"], "missing")
        self.assertEqual(universal["Н4"]["limit_pct"], "120")
        self.assertTrue(all(f["url"].startswith("https://www.cbr.ru/") and f["clause"] for f in basic.values()))

    def test_scopes_and_bad_input(self):
        invalid = self.results("basic", {"Н6": 23, "N6": 12, "Н3": "NaN", "Н25": True, "Н1.0": "8%"})
        self.assertEqual({f["status"] for f in invalid.values()}, {"invalid", "missing"})
        self.assertEqual(invalid["Н6"]["status"], "invalid")
        for day in ("2025-12-31", "2026-12-19", "2026-02-29"):
            with self.assertRaises(ValueError):
                self.results("basic", {}, day)
        with self.assertRaises(ValueError):
            self.results("other", {})
        single = self.results("systemic", {"Н27": 99, "Н29": 100})
        self.assertEqual(single["Н27"]["status"], "outside")
        self.assertNotIn("Н26", single)
        self.assertNotIn("Н29", self.results("universal", {}))
        self.assertEqual(set(self.results("systemic_group", {})) - set(self.results("group", {})), {"Н26", "Н28"})
        group = self.results("group", {"Н21": 26})
        self.assertNotIn("Н6", group)
        self.assertEqual(group["Н21"]["margin_pp"], "-1")
        basel = self.results("basel", {"CET1": 4.5, "LCR": 98, "LEX": 16, "LEX_GSIB": 16})
        self.assertEqual(basel["CET1"]["margin_pp"], "0")
        self.assertEqual(basel["LCR"]["status"], "review")
        self.assertEqual(basel["LEX"]["status"], "within")
        self.assertEqual(basel["LEX_GSIB"]["status"], "outside")
        self.assertTrue(all(f["url"].startswith("https://www.bis.org/") for f in basel.values()))

    def test_reference_distinguishes_sources_and_does_not_invent_thresholds(self):
        facts = lookup("Какой лимит Н6?")
        self.assertEqual({f["limit_pct"] for f in facts if f["kind"] == "regulation"}, {"20", "25"})
        self.assertEqual(lookup("Н999999"), [])
        self.assertEqual(lookup("ликвидность Н6 базовая лицензия")[0]["limit_pct"], "20")

    def test_exact_document_and_clause_queries_and_no_unrelated_limits(self):
        self.assertEqual([r["limit_pct"] for r in lookup("Н6 по 221-И")], ["20"])
        self.assertEqual([r["limit_pct"] for r in lookup("Н6 по 220-И")], ["25"])
        self.assertEqual([r["code"] for r in lookup("LEX20.1")], ["LEX", "LEX_GSIB"])
        self.assertEqual(lookup("Н6 по 729-П"), [])
        self.assertEqual(lookup("Н1.0 по 221-И")[0]["page"], 24)
        self.assertEqual(self.results("universal", {"Н6": 23, "Н6_2": 18})["Н6"]["status"], "invalid")

    def test_document_codes_resolve_to_the_right_publication_without_an_index(self):
        for question, key in [("221-И", "basic"), ("220-И", "cbr"), ("BCBS 239", "bcbs239"),
                              ("Базель", "basel"), ("7334-У", "nsfr_update")]:
            hit = lookup(question)[0]
            self.assertEqual(hit["title"], DOCUMENTS[key].title)
            self.assertEqual(hit["page"], DOCUMENTS[key].first)
        self.assertEqual(lookup("999999-И"), [])
        self.assertEqual(self.results("universal", {"Н6_2": 18})["Н6"]["status"], "invalid")

    def test_download_size_format_and_snapshot_guards(self):
        self.assertIn("nsfr_update", DOCUMENTS)
        doc = DOCUMENTS["cbr"]
        for invalid in [b"html", b"%PDF-1.6 changed"]:
            with self.assertRaises(ValueError):
                extract(doc, invalid)
        with patch("dataguard.regulatory_index.httpx.stream") as stream, patch("dataguard.regulatory_index.MAX_BYTES", 9):
            response = stream.return_value.__enter__.return_value
            response.iter_bytes.return_value = [b"%PDF-", b"12345"]
            with self.assertRaises(ValueError):
                download(doc)
            self.assertFalse(stream.call_args.kwargs["follow_redirects"])

    @patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture")
    def test_fulltext_search_is_bounded_and_failed_rebuild_keeps_last_index(self, _download):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            with patch("dataguard.regulatory_index.extract", return_value=[(11, "Определение риска концентрации и достаточности капитала")]):
                build(path)
            hits = search_pages("риск концентрации", path)
            self.assertTrue(0 < len(hits) <= 5)
            self.assertTrue(search_pages("достаточность капитала", path))
            self.assertTrue(hits[0]["url"].endswith("#page=11"))
            self.assertEqual(search_pages('" OR * --', path), [])
            with patch("dataguard.regulatory_index.extract", side_effect=ValueError("broken")):
                with self.assertRaises(ValueError):
                    build(path)
            self.assertEqual(search_pages("риск концентрации", path), hits)
            self.assertEqual(search_pages("риск", Path(root) / "absent"), [])


    def test_basel_navigation_handles_references_continuations_and_missing_clauses(self):
        from dataguard.basel import passages, search_basel
        pages = [(138, "   RBC20\n\nMinimum risk-based capital\n\nVersion effective as of 01\nJanuary 2023\n"),
                 (139, "20.1\n\nCapital ratio refers to RBC20.2.\n\n20.2\n\nRisk-\nweighted assets\n19/12/2026 139 / 1430"),
                 (140, "continue here.\n\n20.3\n\nConsolidated risk.\n"),
                 (179, "CRE20\n\nIndividual exposures\n\nVersion effective as of 30 November 2026"),
                 (180, "20.1\n\nCredit risk for individual exposures.\n")]
        parsed = {row[0]:row[1:] for row in passages(pages)}
        self.assertEqual(parsed["RBC20.2"][:3], (139, 140, "2023-01-01"))
        self.assertIn("continue here", parsed["RBC20.2"][-1])
        self.assertNotIn("1430", parsed["RBC20.2"][-1])
        self.assertNotIn("Credit", parsed["RBC20.3"][-1])
        self.assertEqual(parsed["CRE20.1"][2], "2026-11-30")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            with patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture"), \
                    patch("dataguard.regulatory_index.extract", side_effect=lambda doc, _: pages if doc == DOCUMENTS["basel"] else [(1, "other")]):
                build(path)
            facts = search_basel("Что означает rbc20.2?", path)
            self.assertEqual(len(facts), 1)
            self.assertIn("RBC20.2", facts[0]["clause"])
            self.assertTrue(facts[0]["url"].endswith("#page=139"))
            self.assertEqual(facts[0]["end_page"], 140)
            self.assertEqual(facts[0]["effective"], "2023-01-01")
            self.assertEqual(search_basel("RBC20.9999", path), [])
            self.assertEqual(search_basel("RBC20.2", Path(root) / "absent"), [])
            self.assertEqual(search_basel("individual exposures", path)[0]["page"], 180)
            with patch("dataguard.regulations.search_basel", side_effect=lambda q: search_basel(q, path)):
                self.assertIn("RBC20.2", lookup("Что означает RBC20.2?")[0]["clause"])
                self.assertEqual(lookup("RBC20.9999"), [])
                self.assertEqual(len(lookup("RBC20.1")), 3)


    def test_bis_only_accepts_official_paths_and_keeps_source_dates_separate(self):
        from dataguard.basel import chapter_links, web_passages, attach_web, search_basel
        link = "/committees/bcbs/basel-framework/standard/rbc/20/inforce/2023-01-01/published/2020-11-26"
        html = f'<a href="{link}">RBC20</a><a href="https://invalid.test{link}">wrong</a>'
        url = "https://www.bis.org" + link
        self.assertEqual(chapter_links(html), {"RBC20": (url, "2023-01-01")})
        self.assertFalse(chapter_links(f'<a href="{link}?q=1">query</a>'))
        block = ('<div id="20.2" class="framework-paragraph mb-5"><h5>20.2</h5>'
                 '<div class="paragraph-body"><p>Eligible <b>capital</b>.</p></div></div><p>Unrelated</p>')
        self.assertEqual(list(web_passages("RBC20", block)), [("RBC20.2", "Eligible capital .")])
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            pages = [(138, "RBC20\n\nMinimum risk\n\nVersion effective as of 01 January 2023"),
                     (139, "20.2\n\nRegulatory adjustments.")]
            with patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture"), \
                    patch("dataguard.regulatory_index.extract", return_value=pages):
                build(path)
            attach_web(path, html, {"RBC20": block})
            hits = search_basel("RBC20.2", path)
            self.assertEqual([x["source"] for x in hits], ["pdf", "bis"])
            self.assertEqual(hits[1]["url"], url + "#20.2")
            self.assertNotIn("Unrelated", hits[1]["summary"])
            with self.assertRaises(ValueError):
                attach_web(path, html, {"RBC20": "unavailable"})
            self.assertEqual(search_basel("RBC20.2", path), hits)
            with self.assertRaises(ValueError):
                attach_web(path, html, {"RBC20": block.replace("20.2", "20.3")})
            self.assertEqual(search_basel("RBC20.2", path), hits)


    def test_bis_update_comparison_is_local_and_never_promotes_a_new_edition(self):
        from dataguard.basel_updates import compare_catalog, update_facts
        from dataguard.basel import search_basel
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "index.sqlite3"
            pages = [(138, "RBC20\n\nMinimum risk\n\nVersion effective as of 01 January 2023"),
                     (139, "20.1\n\nCapital ratios.")]
            with patch("dataguard.regulatory_index.download", return_value=b"%PDF-fixture"), \
                    patch("dataguard.regulatory_index.extract", return_value=pages):
                build(path)
            before = search_basel("RBC20.1", path)
            html = '<a href="/committees/bcbs/basel-framework/standard/rbc/20/inforce/2023-01-01/published/2020-11-26">RBC20</a>'
            self.assertEqual(compare_catalog(path, html)["changes"], [])
            change = compare_catalog(path, html.replace("2023-01-01", "2028-01-01"))
            self.assertEqual(change["changes"][0]["chapter"], "RBC20")
            self.assertIn("2028-01-01", update_facts(path)[0]["summary"])
            self.assertEqual(search_basel("RBC20.1", path), before)
            with self.assertRaises(ValueError):
                compare_catalog(path, "<html>error</html>")
            self.assertIn("2028-01-01", update_facts(path)[0]["summary"])
            with patch("dataguard.regulations.update_facts", return_value=[{"test":1}]):
                self.assertEqual(lookup("Изменения BIS"), [{"test":1}])
                self.assertEqual(lookup("Что обновилось на BIS?"), [{"test":1}])
            with patch("dataguard.regulations.search_basel", side_effect=lambda q: search_basel(q, path)):
                self.assertEqual(lookup("Текст RBC20.1 из PDF"), before)


    def test_rag_benchmark_has_closed_answers_and_only_pinned_public_context(self):
        from dataguard.basel_benchmark import CASES, prepare, score, PINNED, gemini
        self.assertGreaterEqual(len(CASES), 6)
        with patch("dataguard.basel_benchmark.search_basel", return_value=[
            dict(source="pdf", sha256="wrong", summary="private", reference="secret")]):
            with self.assertRaises(ValueError):
                prepare()
        def public(ref):
            return [dict(source="pdf", sha256=PINNED, reference=ref, summary="public item " + ref),
                    dict(source="bis", sha256="other", summary="do not send web copy")]
        with patch("dataguard.basel_benchmark.search_basel", side_effect=public):
            tasks = prepare()
        self.assertTrue(all("public item" in item["prompt"] and "web copy" not in item["prompt"] for item in tasks))
        result = score(tasks, [item["gold"] for item in tasks])
        self.assertEqual(result["correct"], len(tasks))
        self.assertEqual(result["invalid"], 0)
        self.assertEqual(score(tasks, ["A or B"] * len(tasks))["invalid"], len(tasks))
        with patch("dataguard.basel_benchmark.httpx.post") as post:
            post.return_value.status_code = 429
            with self.assertRaises(RuntimeError):
                gemini("gemini-3.1-flash-lite", "public", "dummy")
            self.assertEqual(post.call_count, 1)
            self.assertNotIn("dummy", post.call_args.args[0])
            self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "dummy")
            with self.assertRaises(ValueError):
                gemini("invalid", "public", "dummy")
            self.assertEqual(post.call_count, 1)


    def test_russian_topic_links_only_when_basel_is_explicit_and_never_guesses_codes(self):
        with patch("dataguard.regulations.search_basel", side_effect=lambda q: [{"ref":q}]):
            for text, ref in [("Как считается чистое стабильное фондирование по Базелю?", "NSF20.2"),
                              ("Какой лимит по Базелю для одного контрагента?", "LEX20.1"),
                              ("Финансовый рычаг Basel", "LEV20.7"),
                              ("Basel минимальные требования к капиталу", "RBC20.1")]:
                self.assertEqual(lookup(text), [{"ref":ref}])
            self.assertEqual(lookup("Н6 по 220-И")[0]["limit_pct"], "25")
            self.assertEqual(lookup("BIS LEX20.999 лимит на контрагента"), [{"ref":"BIS LEX20.999 лимит на контрагента"}])
        with patch("dataguard.regulations.search_pages", return_value=[]):
            self.assertEqual(lookup("Basel норма для магазина конфет"), [])


    def test_gemini_key_input_allows_dotted_tokens_and_rejects_header_injection(self):
        from dataguard.basel_benchmark import valid_key
        from dataguard.basel_benchmark import GEMINI
        self.assertNotIn("gemini-2.5-flash-lite", GEMINI)
        self.assertIn("gemini-3.5-flash-lite", GEMINI)
        self.assertTrue(valid_key("AQ.test-example_key"))
        self.assertFalse(valid_key("example\nX-Header: test"))
        self.assertFalse(valid_key(""))


    def test_kimi_never_queries_balance_or_retries_quota_errors(self):
        from dataguard.basel_benchmark import kimi
        with patch("dataguard.basel_benchmark.httpx.get", side_effect=AssertionError), \
                patch("dataguard.basel_benchmark.httpx.post") as post:
            post.return_value.status_code = 429
            with self.assertRaises(RuntimeError):
                kimi("public", "dummy")
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.args[0], "https://api.moonshot.ai/v1/chat/completions")
            self.assertFalse(post.call_args.kwargs["follow_redirects"])
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {"content": "U", "reasoning_content": "hidden"}}]}
            self.assertEqual(kimi("public", "dummy"), "U")
