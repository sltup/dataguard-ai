"""Blind examples, with numbers disjoint from the synthetic training set."""
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from dataguard.reporting_guides import references, normalize_numbers
from dataguard import regulatory_corpus as corpus
from dataguard.source_markdown import markdown

CASES = (
    ("220- И","220-И"),
    ("5 96-П","596-П"),
    ("596-Пначало другого предложения","596-П"),
    ("5\u202f9\u200b6\u00ad П","596-П"),
    ("Положение Банка России № 59\n6 — п","596-П"),
    ("596-ПСледующее предложение","596-П"),
    ("Пункт 5 96-П","96-П"),
    ("стр. 5 96-П","96-П"),
    ("в 2025 96-П","96-П"),
    ("от 31.12.2018 96-П","96-П"),
    ("220-И\n5 96-П","596-П"),
    ("№ 812-Увступает в силу","812-У"),
    ("Положение № 8 6 4 – П","864-П"),
    ("Изменения 73 34-У","7334-У"),
    ("№ 115 - Ф З","115-ФЗ"),
)


class ActSearchTests(TestCase):
    def test_variants(self):
        for text,number in CASES:
            with self.subTest(text):
                self.assertEqual(references(text),{number}|({"220-И"} if text.startswith("220-И\n") else set()))
                self.assertEqual(normalize_numbers(normalize_numbers(text)),normalize_numbers(text))
        for text in ("596-ПР","596-П2","596-процентов","abc596-П","596-пункт",
                     "число 596, 22 0","код 1000-ИП","800-INFO","формат 32-бит",
                     "596-П_счет","R220-И","01-01-33/26614","по 5-му пункту"):
            self.assertFalse(references(text),text)

    def test_context_actually_changes_the_model_ranking(self):
        from dataguard.act_search import rank_spans
        for query,want in (("5 96-П","596-П"),("см. пункт 5 96-П","96-П")):
            matches=rank_spans(query)[0]
            self.assertEqual(matches[0].number,want)
            self.assertTrue({"96-П","596-П"} <= {x.number for x in matches})
            self.assertGreater(matches[0].score,matches[1].score)
            self.assertGreater(matches[0].score,.8)
        self.assertIn("НАЧАЛО ДРУГОГО",normalize_numbers(CASES[2][0]))

    def test_local_agent_can_route_to_the_official_card_and_refuses_unsafe_substitutions(self):
        from dataguard.regulations import lookup, lookup_with_hint
        from dataguard.agent_graph import route
        from dataguard.regulatory_index import DOCUMENTS
        for text,key in CASES[:3]:
            with self.subTest(text):
                self.assertEqual(route({"query":{"question":text}}),"library")
                self.assertEqual(route({"query":{"question":text,"project":"Проверка"}}),"projects")
                self.assertEqual(route({"query":{"question":text,"connection_id":5}}),"sheet")
                actual,hint=lookup_with_hint(text)
                self.assertEqual([x["title"] for x in actual],[DOCUMENTS["cbr" if key=="220-И" else "nsfr"].title])
                if "начало" in text:
                    self.assertTrue(hint)
        self.assertFalse(lookup("5 96-П действует ли сейчас?"))
        self.assertFalse(lookup("220- И и 5 96-П"))
        self.assertFalse(lookup("220- И Н27"))
        self.assertFalse(lookup("Н2 596-П"))
        self.assertEqual(lookup("220- И Н2"),lookup("220-И Н2"))

    def test_configuration_scope_is_strict_and_number_is_not_a_report_line(self):
        from dataguard.property_search import search
        from dataguard.rule_graph import catalog
        for text,number in CASES[:3]:
            with self.subTest(text):
                found=search(text)
                self.assertTrue(found["items"])
                self.assertEqual({catalog()[case]["document"].split()[0] for row in found["items"] for case in row["cases"]},{number})
        self.assertEqual(search("220- И Н2")["suggestion"],search("Н2")["suggestion"])
        self.assertFalse(search("220- И Н27")["items"])
        self.assertFalse(search("220-П")["items"])
        self.assertFalse(search("5 96-П",authority="basel")["items"])
        self.assertFalse(search("5 96-П 220-И")["items"])

    def test_originals_mentions_and_examples_remain_distinct_on_all_pages(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            sources=[
                ("cbr","220-И · 26.05.2025","a"*64,markdown("a"*64,["Норматив Н2 должен быть соблюдён."])),
                ("cbr","596-П · 26.07.2017","b"*64,markdown("b"*64,["Норматив Н27 должен контролироваться ежедневно."])),
                ("cbr","96-П","c"*64,markdown("c"*64,["Норматив должен рассчитываться отдельно."])),
                ("cbr","7334-У · изменения 596-П","d"*64,markdown("d"*64,[
                    "См. Положение 5 96-П и Инструкцию 220- И.",
                    "Пример расчёта. Используется 596-Пначало другого предложения.",
                    "В 596-Пначало другого предложения. Показатель должен быть раскрыт.",
                    "Здесь должно быть число 596."])),
            ]
            corpus.build(root,sources)
            for q,key in CASES[:3]:
                with self.subTest(q):
                    originals=corpus.search(root,q)
                    self.assertTrue(originals)
                    self.assertEqual({r["document"].split()[0] for r in originals},{key})
                    self.assertEqual(originals,corpus.search(root,key))
            self.assertFalse(corpus.search(root,"5 96-П",authority="basel"))
            self.assertFalse(corpus.search(root,"220-П"))
            self.assertFalse(corpus.search(root,"220- И Н27"))
            self.assertFalse(corpus.search(root,"596-П",product="insurance"))
            self.assertFalse(corpus.search(root,"220-И и 5 96-П"))
            hits=corpus.mentions(root,"5 96-П")
            self.assertEqual({h["page"] for h in hits},{1,3})
            self.assertTrue(all(h["status"]=="mention" and h["document"].startswith("7334-У") for h in hits))
            self.assertTrue(any("596-Пначало" in h["text"] for h in hits))
            self.assertEqual({h["page"] for h in corpus.mentions(root,"220-И")},{1})
            self.assertFalse(corpus.mentions(root,"96-П"))
            self.assertFalse(corpus.mentions(root,"220-И",authority="minfin"))

    def test_recall_includes_low_rank_hypotheses_and_text_without_requirement_verbs(self):
        from dataguard.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            inputs=[
                ("596-П","a",["Определение стабильного фондирования.","Содержание норматива."]),
                ("96-П","b",["Старая методика расчёта."]),
                ("7334-У","c",["Приложение к Положению 5 96-П.","Пример расчета по 596-П."]),
                ("590-П","d",["О фондах." ]),
                ("220-И","e",["Совсем иной вопрос."]),
            ]
            corpus.build(root,[("cbr",n,s*64,markdown(s*64,p)) for n,s,p in inputs])
            def all_hits(query,**opts):
                result=discover(root,query,**opts)
                self.assertEqual(len(result["items"]),result["total"])
                return result["items"]
            hits=all_hits("5 96-П")
            self.assertEqual(hits[0]["match"],"source")
            self.assertTrue({"596-П","96-П","7334-У"}<={r["document"] for r in hits})
            self.assertEqual({r["match"] for r in hits if r["document"]=="96-П"},{"alternative"})
            self.assertTrue(all("id" not in hit and hit["status"]=="review" for hit in hits))
            self.assertEqual({(r["page"],r["match"]) for r in hits if r["document"]=="7334-У"},
                             {(1,"mention"),(2,"example")})
            self.assertFalse(all_hits("5 96-П",authority="basel"))
            self.assertFalse(all_hits("5 96-П",product="insurance"))
            self.assertFalse(all_hits("траектория марсохода"))
            self.assertEqual(all_hits("стабилного фоднирования")[0]["document"],"596-П")
            self.assertEqual(all_hits("5 96-П",product="liquidity")[0]["document"],"596-П")
            for h in hits:
                self.assertNotIn("score_as_probability",h)
            self.assertTrue(any(x["document"]=="596-П" and x["match"]=="alternative"
                                for x in all_hits("59б-П")))
            self.assertTrue(any(x["document"]=="220-И" and x["match"]=="source"
                                for x in all_hits("5 96-П, 220- И")))
            first=discover(root,"5 96-П",limit=1)
            second=discover(root,"5 96-П",offset=1,limit=1)
            self.assertNotEqual(first["items"],second["items"])
            self.assertEqual(first["total"],second["total"])
            self.assertEqual(len(first["items"]),1)
            self.assertEqual(first["items"]+second["items"],hits[:2])
            self.assertEqual(first["total"],len(hits))

    def test_rebuild_uses_the_markdown_cache_and_keeps_citations_stable(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"markdown").mkdir()
            item="a"*64
            md=markdown(item,["Резерв должен быть создан в срок.","Определение договора."])
            data=root/"markdown"/(item+".md")
            data.write_text(md)
            corpus.build(root,[("cbr","590-П",item,md,"https://www.cbr.ru/na/","page")])
            hit=corpus.search(root,"590-П")[0]
            before=corpus.citation(root,hit["id"])
            with patch("dataguard.regulatory_corpus.convert",side_effect=AssertionError):
                self.assertEqual(corpus.reindex(root)["searchable_pages"],2)
            self.assertEqual(corpus.citation(root,hit["id"]),before)
            data.write_text(md.replace("создан","восстановлен"))
            with self.assertRaises(ValueError):
                corpus.reindex(root)
            self.assertEqual(corpus.citation(root,hit["id"]),before)

    def test_official_source_does_not_get_buried_under_many_newer_mentions(self):
        from dataguard.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            corpus.build(root,[("cbr","596-П","a"*64,markdown("a"*64,["О расчёте фондирования."]))])
            corpus.build(root/"updates",[("cbr","5001-У","b"*64,
                         markdown("b"*64,["См. Положение 5 96-П."]*103))])
            first=discover(root,"5 96-П",limit=1)
            self.assertEqual(first["items"][0]["match"],"source")
            self.assertEqual(first["total"],104)
            pages=[h for pos in range(0,104,10) for h in discover(root,"5 96-П",limit=10,offset=pos)["items"]]
            self.assertEqual(len(set((h["page"],h["document"]) for h in pages)),104)

    def test_review_filters_and_untrusted_search_operators_do_not_choose_a_candidate(self):
        from dataguard.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            corpus.build(root,[("cbr","596-П","a"*64,markdown("a"*64,["Контроль лимитов.","Пример расчета."]))])
            corpus.build(root/"updates",[("cbr","7737-У","b"*64,markdown("b"*64,["См. Положение 596-П.","Пример отчета."]))])
            for category in ("mention","source","example"):
                res=discover(root,"596-П",category=category)
                self.assertEqual(res["total"],1)
                self.assertEqual([x["match"] for x in res["items"]],[category])
            with self.assertRaises(ValueError):
                discover(root,"1-У",category="example' OR 1")
            self.assertFalse(discover(root,'*" OR @foo:NEAR()',authority="basel")["items"])
            self.assertTrue(discover(root,"контроль лимитов")["items"])
            self.assertFalse(discover(root,"контроль лимитов")["partial"])
            self.assertTrue(discover(root/"missing","596-П")["partial"])

    def test_blind_assessment_splits_by_number_and_reports_hypotheses_separately(self):
        from dataguard.search_audit import audit
        report=audit(["220-И","220-И","596-П","96-П","111-У","4700-У","not an act","28-И"])
        self.assertEqual(report["held_out_numbers"],5)
        self.assertGreaterEqual(report["clean"]["total"],5)
        self.assertGreaterEqual(report["noise"]["total"],30)
        self.assertEqual(report["clean"]["top"],report["clean"]["total"])
        self.assertGreater(report["noise"]["top"],report["noise"]["literal"])
        self.assertEqual(report["noise"]["retrieved"],report["noise"]["total"])
        self.assertEqual(report["distractors"]["false_accepted"],0)

    def test_ocr_substitutions_apply_to_digits_only_and_cannot_authorize_a_check(self):
        from dataguard.discovery import readings
        for noisy,correct in (("I03-ФЗ","103-ФЗ"),("I1-ОР","11-ОР"),("З06-ФЗ","306-ФЗ"),
                              ("З6-МР","36-МР"),("59б-П","596-П"),("22О-И","220-И")):
            with self.subTest(noisy):
                self.assertIn((correct,0,False),list(readings(noisy)))
                self.assertNotIn(correct,references(noisy))

    def test_numeric_hyphens_survive_line_wrapping_and_missing_dash_is_still_discoverable(self):
        from dataguard.discovery import readings
        from dataguard.regulatory_index import normalize
        self.assertIn("220-И",references(normalize("В соответствии с 220-\nИ.")))
        self.assertEqual(normalize("регу-\nлятор"),"регулятор")
        for text in ("по 596П", "596 П", "№ 596Пначало фразы", "№ 5 96 П"):
            self.assertIn("596-П",{code for code,_,_ in readings(text)},text)
        for text in ("23 июня", "ровно 23 позиции", "96 процентов", "2025 и 2026","12 июня 2019 года"):
            self.assertFalse(list(readings(text)),text)

    def test_numeric_context_does_not_replace_a_named_metric_or_scope(self):
        from dataguard.property_search import search
        from dataguard.agent_graph import route
        from dataguard.regulations import lookup
        for q,p in (("НКЛ","cbr.short"),("НЧСФ","cbr.stable"),
                    ("п. 1.5 5 96-П Н29","cbr.stable"),
                    ("Н29 на 2026-03-31 по 5 96-П","cbr.stable"),
                    ("Н2 · 15 % по 220- И от 26.05.2025","cbr.instant"),
                    ("220-И 4.2 мгновенная ликвидность","cbr.instant")):
            with self.subTest(q):
                self.assertEqual(search(q)["items"][0]["id"],p)
        self.assertEqual(route({"query":{"question":"59б-П"}}),"library")
        self.assertFalse(lookup("59б-П"))
        self.assertEqual(search("Н29 220-И")["decision"],"none")
        self.assertEqual(search("Н29 5 96-П")["suggestion"],"cbr.stable")

    def test_collection_does_not_assign_adjacent_acts_to_selected_publication(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_index import DOCUMENTS
        import sqlite3
        from contextlib import closing
        pub=DOCUMENTS["nsfr"]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            pages=["За пределами публикации должен учитываться иной запас."]+[""]*47+[
                "Норматив Н29 должен соблюдаться во всех установленных случаях.",
                "Минимальное допустимое значение Н29 установлено в размере 100 процентов."]+[""]*14+[
                "См. Положение 5 96-П. Следующий акт должен учитываться отдельно."]
            corpus.build(root,[("cbr",pub.title,pub.sha256,markdown(pub.sha256,pages),pub.url,"page")])
            self.assertEqual({x["page"] for x in corpus.search(root,"5 96-П")},{49,50})
            with closing(sqlite3.connect(root/"index.sqlite3")) as db:
                wrong=db.execute("select id from fragments where page=1").fetchone()[0]
            self.assertIsNone(corpus.citation(root,wrong))
            hits=discover(root,"5 96-П")
            self.assertEqual({x["page"] for x in hits["items"] if x["match"]=="source"},{49,50})
            self.assertTrue(all(x["document"]!=pub.title for x in hits["items"] if x["page"]==65))
            self.assertEqual({x["page"] for x in hits["items"] if x["match"]=="mention"},{65})
            self.assertFalse(any(x["document"]==pub.title for x in discover(root,"иной запас")["items"] if x["page"]==1))

    def test_semantics_rank_across_snapshot_and_updates_and_over_a_hundred_distractors(self):
        from dataguard.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            doc="220-И · 26.05.2025"
            pages=["Требования к банкам."]*41+["Норматив мгновенной ликвидности Н2 установлен в размере 15 процентов."]
            corpus.build(root,[("cbr",doc,"a"*64,markdown("a"*64,pages)),
                         ("cbr","220-И","b"*64,markdown("b"*64,["xxxxxxxxxxx."]*113))])
            corpus.build(root/"updates",[("cbr","7400-У","c"*64,markdown("c"*64,
                         ["Подать отчёт о ликвидности."]*143))])
            for q in ("Н2 по 2 20-И","220-И 4.2","мгновенная ликвидность","22О-И"):
                with self.subTest(q):
                    d=discover(root,q,limit=1)
                    self.assertEqual(d["items"][0]["document"],doc)
                    self.assertEqual(d["items"][0]["quality"],"text")
                    if q!="22О-И":
                        self.assertEqual(d["items"][0]["page"],42)
            def results(batch):
                return [(hit["document"],hit["page"]) for start in range(0,155,batch)
                        for hit in discover(root,"220-И Н2",limit=batch,offset=start)["items"]]
            self.assertEqual(results(17),results(39))
            self.assertEqual(len(set(results(17))),155)

    def test_learned_topics_expand_into_documented_numeric_aliases_without_changing_user_input(self):
        from dataguard.discovery import discover
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            corpus.build(root,[
                ("cbr","864-П · 31.07.2025","d"*64,markdown("d"*64,[""]*9+["Минимум Н27 раскрывается в процентах."])),
                ("cbr","596-П · 26.07.2017","a"*64,markdown("a"*64,[""]*49+["Минимум Н29 раскрывается в процентах."])),
                ("cbr","220-И · 26.05.2025","b"*64,markdown("b"*64,[""]*41+["Норматив Н2 должен быть соблюдён."])),
            ])
            for query,code in (("стабилного фоднирования","Н29"),("НЧСФ","Н29"),("НКЛ","Н27"),("н 2","Н2")):
                hits=discover(root,query)
                self.assertTrue(hits["items"],query)
                self.assertIn(code,hits["items"][0]["text"])
                self.assertFalse(discover(root,query,authority="basel")["items"])
            self.assertFalse(discover(root,"Н2999")["items"])

    def test_ocr_review_prioritizes_own_pages_over_mentions_on_adjacent_pages(self):
        from dataguard.discovery import discover
        from dataguard.regulatory_index import DOCUMENTS
        pub=DOCUMENTS["nsfr"]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            pages=["Соседняя публикация с упоминанием 596-П."]*48+["Положение о расчёте фондирования."]+[""]*20
            corpus.build(root,[("cbr",pub.title,pub.sha256,markdown(pub.sha256,pages),pub.url,"page")])
            hits=discover(root,"59б-П")
            self.assertEqual(hits["items"][0]["match"],"alternative")
            self.assertEqual(hits["items"][0]["document"],pub.title)
            self.assertEqual(hits["items"][0]["page"],49)

    def test_weak_number_is_not_a_validated_candidate_or_unrelated_topic_in_the_strict_panel(self):
        from dataguard.property_search import search
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            corpus.build(root,[("cbr","3300-У","a"*64,markdown("a"*64,["Показатель ликвидности должен быть представлен."]))])
            for q in ("59б-П ликвидность","59б-П Н2","596-ПР ликвидность"):
                self.assertFalse(corpus.search(root,q))
                self.assertFalse(search(q)["items"])

    def test_adjacent_metric_cannot_be_fused_into_the_act_number(self):
        for question in ("Н2 220-И","Н29 220- И","Н1.0 220-И","H20_2 2 20-И","код2 2 20-И"):
            with self.subTest(question):
                self.assertEqual(references(question),{"220-И"})
        self.assertEqual(references("Н29 5 96-П"),{"596-П"})
