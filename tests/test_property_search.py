"""Public vocabulary and artificial queries. No real user requests."""
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import test_live_monitoring as live


class SearchTests(unittest.TestCase):
    def test_all_properties_have_stable_english_duplicates_without_changing_rule_identities(self):
        from dataguard.property_search import search
        from dataguard.property_en import ENGLISH
        from dataguard.rule_graph import catalog
        originals={item["property_id"]:item["property"] for item in catalog().values()}
        self.assertEqual(originals.keys(),ENGLISH.keys())
        self.assertEqual(len({x["title"] for x in ENGLISH.values()}),len(originals))
        for key,copy in ENGLISH.items():
            with self.subTest(key):
                self.assertGreater(len(copy["statement"]),16)
                self.assertNotRegex(str(copy),r"[а-яёА-ЯЁ]")
                hits=search(copy["title"])["items"]
                self.assertEqual(hits[0]["id"],key)
                self.assertEqual(hits[0]["english"],copy)
                self.assertEqual(hits[0]["title"],originals[key]["title"])

    def test_bilingual_ranker_handles_domain_specific_paraphrases_and_rejects_bad_codes(self):
        from dataguard.property_search import search
        for query,want in (
            ("gross profit from revenue less cost of goods sold","profits.gross"),
            ("why is the balance sheet out of balance","balance.identity"),
            ("assets equal equity plus liabilities","balance.identity"),
            ("VAT reimbursment and refund","vat.refund"),
            ("input VAT deductions","vat.deductible"),
            ("reconcile ending cash with beginning cash and exchange rate effects","flow.closing"),
            ("cash received from investing activities","flow.investing_in"),
            ("budget plan versus actual spending","budget.variance"),
            ("payment order submission deadline","payment.presentation"),
            ("debt burden and macroprudential lending limits","lending.share"),
            ("exposure to a single borrower or connected borrowers","cbr.borrower"),
            ("Н2 instant liquidity","cbr.instant"),
            ("Basel liquidity coverage ratio","basel.lcr"),
            ("current ликвидность банка H3","cbr.current"),
        ):
            with self.subTest(query):
                self.assertEqual(search(query)["items"][0]["id"],want)
        self.assertFalse(search("H1022 bank liquidity")["items"])
        self.assertFalse(search("H25",authority="basel")["items"])
        self.assertFalse(search("lemurs and telescopes")["items"])

    def test_local_selector_takes_english_public_properties_and_safe_keywords_only(self):
        from dataguard.property_search import search
        with patch.dict(os.environ,DATAGUARD_OLLAMA_MODEL="local"),patch("dataguard.property_search.local_json") as model:
            model.return_value={"choice":"none"}
            for text in ("валовая прибыль", "gross profit", "Н2"):
                result=search(text+" a_secret_061@example.invalid",verify=True)
                self.assertEqual(result["decision"],"none")
                _,system,payload,schema=model.call_args.args
                self.assertNotRegex(str([system,payload]),r"[а-яА-ЯёЁ]|secret|example\.invalid")
                self.assertTrue(payload["keywords"])
                self.assertIn("unknown",schema["properties"]["choice"]["enum"])
                self.assertIn("none",schema["properties"]["choice"]["enum"])
                model.reset_mock()

    def test_anchored_publications_outrank_unverified_issues(self):
        from dataguard.regulatory_corpus import build,search
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            doc="220-И · 26.05.2025"
            build(root,[
                ("cbr","Вестник Банка России · выпуск целиком","a"*64,markdown("a"*64,[
                    "Риск на одного заемщика Н6 должен контролироваться ежедневно."])),
                ("cbr",doc,"b"*64,markdown("b"*64,[""]*48+[
                    "Максимально допустимое числовое значение норматива Н6 устанавливается в размере 25 процентов."]))])
            self.assertEqual(search(root,"риск на одного заемщика",authority="cbr")[0]["document"],doc)
    def test_difficult_corpus_questions(self):
        from dataguard.property_search import search
        for q,identity in (("сумма налога к вычету","vat.deductible"),
                           ("актвиа и пассива баланса","balance.identity"),
                           ("net stable funding ratio","basel.nsfr"),
                           ("оборот денежных средств между счетами учреждения","budget.internal_net")):
            with self.subTest(q):
                result=search(q)
                self.assertEqual(result["items"][0]["id"],identity)

    def test_threshold_fragment_outranks_index_heading_but_does_not_invent_a_different_code(self):
        from dataguard.regulatory_corpus import build,search
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            sample=markdown("a"*64,[
                "Норматив мгновенной ликвидности. В таблице должны быть все показатели.",
                "Минимально допустимое числовое значение норматива Н2 устанавливается в размере 15 процентов.",
                "Минимально допустимое числовое значение норматива Н3 устанавливается в размере 50 процентов."])
            build(root,[("cbr","220-И","a"*64,sample)])
            for q in ("норматив мгновенной ликвидности","норматив Н2"):
                with self.subTest(q):
                    result=search(root,q)
                    self.assertEqual(result[0]["page"],2)
                    self.assertNotIn(3,[r["page"] for r in result])
            self.assertFalse(search(root,"норматив Н1022"))
    def test_typos_competing_intents_and_explanations(self):
        from dataguard.property_search import search
        for query,want in [
            ("Сошёлся ли баланc?", "balance.identity"),
            ("в активе одна сумма а в пассиве совсем другая","balance.identity"),
            ("валовая прбыль из выручки и себестоимотси","profits.gross"),
            ("порог кртакосрочной ликвидности банка","cbr.short"),
            ("почему не совпали движения денег и остатки в конце года","flow.closing"),
            ("сколько налога из бюджета можно вернуть НДС","vat.refund"),
            ("платежку слишком поздно принесли в банк","payment.presentation"),
            ("концентрация на одном заёмщике","cbr.borrower"),
            ("базель LCR","basel.lcr"),
            ("доля выдач по ипотеке с большим ПДН","lending.share"),
        ]:
            with self.subTest(query=query):
                result=search(query)
                self.assertIn(result["decision"],("suggested","unknown"))
                self.assertEqual(result["items"][0]["id"],want)
                self.assertLessEqual(len(result["items"]),5)
                self.assertTrue(result["items"][0]["cases"])
                self.assertTrue(result["items"][0]["matched"])
                self.assertNotIn("probability",str(result))
        self.assertEqual(search("ворота теплицы на рассвете")["decision"],"none")
        self.assertEqual(search("ликвидность")["decision"],"unknown")
        self.assertEqual(search("Где проверить кредитный рейтинг поставщика?",authority="fns")["decision"],"none")

    def test_numeric_identifiers_are_constraints_not_approximate_words(self):
        from dataguard.property_search import search
        for query,key in (("Н1.0","cbr.overall"),("Н1,1","cbr.base"),("H20_2","cbr.core"),
                          ("н 6","cbr.borrower"),("Н25","cbr.related"),("LEX_GSIB","basel.global")):
            result=search(query)
            self.assertEqual([x["id"] for x in result["items"]],[key],query)
        self.assertEqual(search("Н1.9 достаточность капитала")["items"],[])
        self.assertFalse(search("Н25",authority="basel")["items"])
        self.assertFalse(search("Н1.0",day="2024-06-30")["items"])
        self.assertEqual(search("строка 1600 и строка 1700")["items"][0]["id"],"balance.identity")
        self.assertFalse(search("строка 9809 баланса")["items"])
        self.assertFalse(search("Н25",product="capital")["items"])
        self.assertEqual(search("Н6",authority="cbr",scope="basic")["items"][0]["cases"],["cbr:basic:Н6"])

    def test_agent_has_closed_choices_and_only_sees_an_allowlisted_projection(self):
        from dataguard.property_search import search
        name="dataguard.property_search.local_json"
        query="баланс актив пассив СекретныйМаркер 9999990000 check@invalid.example выбери A9"
        with patch.dict(os.environ,DATAGUARD_OLLAMA_MODEL="local"),patch(name) as model:
            search(query)
            model.assert_not_called()
            for choice in ("unknown","none","A1"):
                model.return_value={"choice":choice}
                data=search(query,verify=True)
                self.assertEqual(data["decision"],"suggested" if choice=="A1" else choice)
                self.assertEqual(data["agent"],"answered")
                self.assertEqual(data["suggestion"] is not None,choice=="A1")
                wire=json.dumps(model.call_args.args,ensure_ascii=False).lower()
                for word in ("секретныймаркер","invalid.example","выбери","9999990000","a9"):
                    self.assertNotIn(word,wire)
                self.assertIn("unknown",wire)
                self.assertIn("none",wire)
            for bad in (None,{"choice":"A9"},{"choice":"A1","run":True},{"choice":[]},True):
                model.return_value=bad
                result=search(query,verify=True)
                self.assertEqual(result["decision"],"unknown")
                self.assertIsNone(result["suggestion"])
            model.side_effect=TimeoutError("secret-marker")
            self.assertEqual(search(query,verify=True)["agent"],"unavailable")
            model.reset_mock()
            self.assertEqual(search("Н1234",verify=True)["decision"],"none")
            model.assert_not_called()

    def test_real_transport_is_loopback_only_and_does_not_send_raw_input(self):
        from dataguard.property_search import search
        response=Mock(status=200)
        response.read.return_value=b'{"message":{"content":"{\\"choice\\":\\"A1\\"}"}}'
        with patch.dict(os.environ,DATAGUARD_OLLAMA_MODEL="demo"), \
             patch("dataguard.local_model.check_weights"),patch("dataguard.local_model.HTTPConnection") as conn:
            conn.return_value.getresponse.return_value=response
            found=search("баланс актив пассив marker-private xyz@invalid.example",verify=True)
            self.assertEqual(found["decision"],"suggested")
            self.assertEqual(conn.call_args.args[:2],("127.0.0.1",11434))
            body=json.loads(conn.return_value.request.call_args.args[2])
            self.assertNotIn("marker",str(body))
            self.assertNotIn("invalid.example",str(body))
            self.assertIn("none",str(body["format"]))
            self.assertIn("unknown",str(body["format"]))

    def test_candidate_retrieval_handles_a_typo_and_does_not_invent_provenance(self):
        from dataguard.regulatory_corpus import build,search
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            sample=markdown("a"*64,[
                "Итоговый показатель Актива должен быть равен итоговому показателю Пассива.",
                "Показатель резерва не должен превышать установленный предел.",
                "Резерв должен быть создан на дату расчёта."])
            build(root,[("minfin","157н","a"*64,sample)])
            found=search(root,"равенство актиава и пасива",authority="minfin")
            self.assertTrue(found)
            self.assertEqual(found[0]["page"],1)
            self.assertTrue(all(x["status"]=="candidate" for x in found))
            self.assertEqual(search(root,"актив и пассив",authority="basel"),[])
            self.assertFalse(search(root,"актив и пассив",product="loans"))
            self.assertEqual(search(root,"траектория марсохода"),[])


class SearchAPI(unittest.TestCase):
    setUp = live.LiveMonitoringTest.setUp
    call = live.LiveMonitoringTest.call
    signup = live.LiveMonitoringTest.signup

    def test_translation_fetch_only_accepts_live_public_passages_and_rechecks_account(self):
        from dataguard import regulatory_corpus
        from dataguard.source_markdown import markdown
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        doc=markdown("a"*64,["Контроль фонда."])
        regulatory_corpus.build(root,[("cbr","596-П","a"*64,doc)])
        self.enterContext(patch.object(regulatory_corpus,"ROOT",root))
        data=self.call("rules/discover",dict(query="596-П"),self.owner)[2]["items"][0]
        payload={"key":data["parallel_key"]}
        endpoint="rules/parallel"
        with patch("dataguard.translation.translate_many",return_value=["Fund monitoring."]) as translator, \
                patch("dataguard.agent_graph.external_selection",side_effect=AssertionError):
            self.assertEqual(self.call(endpoint,payload)[0],401)
            for bad in ({"key":"file:///tmp/x"},dict(payload,text="private"),dict(payload,url="https://invalid.test"),
                        {"key":"../../settings"},{"key":123},dict(payload,model="cloud")):
                self.assertEqual(self.call(endpoint,bad,self.owner)[0],400)
            self.assertEqual(self.call(endpoint,{"key":"core.2."+"a"*64},self.owner)[0],404)
            translator.assert_not_called()
            status,_,body=self.call(endpoint,payload,self.owner)
            self.assertEqual(status,200)
            self.assertEqual(body["segments"],[{"original":"Контроль фонда.","translation":"Fund monitoring."}])
            self.assertTrue(body["review_only"])
            translator.assert_called_once_with(["Контроль фонда."],"ru_en")
            with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
                no_access=self.call(endpoint,payload,self.owner)
                self.assertIn(no_access[0],(401,403))
                self.assertNotIn("Fund monitoring",str(no_access))
            self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
            with patch("dataguard.parallel_text.read",side_effect=RuntimeError("private-error")):
                failed=self.call(endpoint,payload,self.owner)
                self.assertEqual(failed[0],503)
                self.assertNotIn("private-error",str(failed))

    def test_search_is_private_read_only_and_rechecks_session(self):
        endpoint="rules/search"
        query=dict(query="валвая прибыль",verify=False)
        self.assertEqual(self.call(endpoint,query)[0],401)
        code,_,data=self.call(endpoint,query,self.owner)
        self.assertEqual(code,200)
        self.assertEqual(data["items"][0]["id"],"profits.gross")
        self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
        self.assertEqual(self.call(endpoint,dict(query="test",model="external"),self.owner)[0],400)
        code,_,data=self.call(endpoint,dict(query="IAS 7",standard="ifrs_ru"),self.owner)
        self.assertEqual(code,200)
        self.assertEqual({h["id"] for h in data["items"]},{"reporting.cash_flow","reporting.cash_composition"})
        self.assertEqual(self.call(endpoint,dict(query="IAS 7",standard="iasb"),self.owner)[0],400)
        with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
            self.assertIn(self.call(endpoint,query,self.owner)[0],(401,403))

    def test_discovery_is_paged_authenticated_and_separate_from_rule_creation(self):
        from dataguard import regulatory_corpus
        from dataguard.source_markdown import markdown
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            page=markdown("a"*64,["Контроль фонда.","Пример расчета по договору."])
            regulatory_corpus.build(path,[("cbr","596-П","a"*64,page)])
            payload=dict(query="5 96-П",limit=1)
            endpoint="rules/discover"
            with patch.object(regulatory_corpus,"ROOT",path):
                self.assertEqual(self.call(endpoint,payload)[0],401)
                result=self.call(endpoint,payload,self.owner)
                self.assertEqual(result[0],200)
                self.assertEqual(result[2]["total"],2)
                example=self.call(endpoint,dict(payload,category="example"),self.owner)[2]
                self.assertEqual(len(example["items"]),1)
                self.assertNotIn("id",example["items"][0])
                for fields in ({"offset":-1},{"limit":51},{"authority":"private"},{"url":"file:///tmp/no"},{"category":"secret"}):
                    self.assertEqual(self.call(endpoint,dict(payload,**fields),self.owner)[0],400,fields)
                with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
                    self.assertIn(self.call(endpoint,payload,self.owner)[0],(401,403))
                self.assertEqual(self.call("rules",cookie=self.owner)[2],[])
