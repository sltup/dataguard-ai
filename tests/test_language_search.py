"""Multilingual expansion can find evidence, never create evidence."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dataguard.discovery import discover
from dataguard.regulatory_corpus import build,search
from dataguard.source_markdown import markdown


class Search(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,DATAGUARD_TRANSLATION="off"))
        def sample(a,name,code,*rows):
            return a,name,code*64,markdown(code*64,list(rows))
        build(self.root,[
            sample("cbr","220-И","a","Достаточность капитала и ликвидность банка."),
            sample("cbr","596-П","b","Обеспечение информационной безопасности."),
            sample("basel","Basel Framework","c","The bank measures its liquidity coverage ratio."),
            sample("minfin","Минфин № 12405 · ПБУ 23/2011","d","Заглавие","22. Денежные средства и денежные эквиваленты."),
            sample("minfin","Минфин № 133537 · ФСБУ 6/2020","e","Амортизация основных средств."),
            sample("minfin","Минфин № 313791 · КВР и КОСГУ 2026","f","Коды классификации расходов."),
            sample("cbr","Данные для поиска","7","Резервирование и обесценение","Пример. Обесценение."),
        ])

    def test_schema_identifiers_are_not_sent_to_nmt_and_rank_above_close_spelling(self):
        long_text=("Пояснение к заявке. "*36)+" В заявке заполните OperationDate."
        build(self.root/"annex",[
            ("cbr","Официальная схема","9"*64,markdown("9"*64,[long_text,
             "Уведомление NoticeRecDepCash по сообщению."]), "https://cbr.ru/", "annex"),
        ])
        build(self.root/"updates",[
            ("cbr","Сходный термин","8"*64,markdown("8"*64,
                ["Дата операции с полем OperationData. "+"Дополнительная информация. "*7]*67+[
                 "Образец сообщения NoticeRecDepChange. "+"Дополнительная информация. "*7])),
        ])
        with patch("dataguard.translation.translate_many",side_effect=AssertionError):
            for label in ("OperationDate","NoticeRecDepCash","формат OperationDate"):
                with self.subTest(label):
                    result=discover(self.root,label,authority="cbr",limit=4)
                    best=result["items"][0]
                    self.assertEqual(best["digest"],"9"*64)
                    self.assertIn(label.split()[-1],best["text"])
                    self.assertEqual(best["quality"],"review")
                    self.assertFalse({"id","parallel_key"} & best.keys())
                    self.assertEqual(result["counts"]["source"],0)
                    self.assertEqual(result["items"][1:],discover(self.root,label,"cbr",limit=3,offset=1)["items"])
            self.assertGreater(discover(self.root,"OperationDate")["total"],50)
            self.assertFalse(discover(self.root,"OperationDate","basel")["items"])

    def test_explicit_financial_codes_never_need_a_cold_translation_model(self):
        from dataguard.language_search import expansion
        with patch("dataguard.translation.translate_many",side_effect=AssertionError):
            for label in ("Н6 и LEX","N6 and LEX","CET1","Tier1","LCR","NSFR","R1600 R1700","H1.0 vs CET1"):
                with self.subTest(label):
                    self.assertEqual(expansion(label),[])
        with patch("dataguard.translation.translate_many",return_value=["невзвешенные требования"]) as engine:
            self.assertIn("требования",expansion("LEX unsecured exposures"))
            engine.assert_called_once()

    def test_explicit_references_cross_alphabets_without_inventing_a_new_version(self):
        for question,digest,page in [
            ("PBU 23/2011 clause 22","d",2),("FSBU 6/2020","e",1),("KVR and KOSGU 2026","f",1),
            ("220- I","a",1),("5 96-P","b",1),("596-PНачало другого предложения","b",1),
            ("5 96-П","b",1),("220- И","a",1),
        ]:
            with self.subTest(question):
                item=discover(self.root,question)["items"][0]
                self.assertEqual((item["digest"],item["page"],item["status"]),(digest*64,page,"review"))
        self.assertNotEqual(discover(self.root,"FSBU 6/2036")["items"][0]["match"],"source")
        self.assertFalse(discover(self.root,"220-P")["items"])
        self.assertFalse(discover(self.root,"220-I",authority="basel")["items"])

    def test_bidirectional_terms_work_without_weights_keep_source_text_and_filters(self):
        for text,origin,digest in [
            ("liquidity coverage ratio","basel","c"),("коэффициент покрытия ликвидности","basel","c"),
            ("bank capital adequacy","cbr","a"),("cash and cash equivalents","minfin","d"),
            ("depreciation of fixed assets","minfin","e"),("impairment","cbr","7")
        ]:
            with self.subTest(text):
                data=discover(self.root,text,authority=origin)
                self.assertEqual(data["items"][0]["digest"],digest*64)
                self.assertTrue(all(x["authority"]==origin and x["status"]=="review" for x in data["items"]))
                self.assertTrue(all("id" not in x for x in data["items"]))
        self.assertFalse(discover(self.root,"impairment",authority="basel")["items"])
        result=discover(self.root,"impairment")
        self.assertEqual(result["counts"]["example"],1)
        self.assertEqual([x["page"] for x in result["items"]],[1,2])
        self.assertIn("обесценение",result["items"][0]["text"].lower())
        self.assertEqual(result["items"][1:],discover(self.root,"impairment",offset=1)["items"])

    def test_neural_search_never_translates_into_an_executable_id_or_an_exact_source(self):
        with patch("dataguard.translation.translate_many",return_value=["220-И Резервирование"]) as model:
            data=discover(self.root,"unseen term for provisioning",authority="cbr")
            self.assertTrue(model.called)
            self.assertEqual([x["digest"] for x in data["items"]],["7"*64])
            self.assertEqual(data["counts"]["source"],0)
            self.assertFalse(search(self.root,"unseen term for provisioning"))
            model.reset_mock()
            self.assertFalse(discover(self.root,"596-P",only_mentions=True)["items"])
            model.assert_not_called()

    def test_reference_aliases_do_not_parse_dates_ranges_or_english_words_as_acts(self):
        from dataguard.language_search import canonical
        for messy,expected in [("PBU23/2011 para. 22","ПБУ23/2011 п. 22"),
                               ("220- I","220- И"),("596-P","596-П"),("2025-01-01","2025-01-01"),
                               ("365-Period","365-Period"),("90-days","90-days"),("220-items","220-items"),
                               ("2010-IFRS","2010-IFRS"),("2025-2026","2025-2026"),("CBR 220-U","CBR 220-У")]:
            self.assertEqual(canonical(messy),expected)

    def test_english_vocabulary_does_not_turn_context_or_a_private_label_into_an_act(self):
        from dataguard.agent_graph import route
        for query,want in [({"question":"FSBU 6/2020"},"library"),
                           ({"question":"Bank of Russia 220-I"},"library"),
                           ({"question":"Basel liquidity coverage ratio"},"library"),
                           ({"question":"Basel data", "project":"Archive"},"projects"),
                           ({"question":"Project 365-Period"},"projects"),
                           ({"question":'Find "FSBU 6/2020"'},"sheet")]:
            self.assertEqual(route({"query":query}),want)
