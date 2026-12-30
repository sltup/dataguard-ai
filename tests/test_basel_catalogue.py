"""Search the fixed public maths sources locally without confusing examples and requirements."""
import json
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from dataguard import basel, regulations

URL="rules/basel-formulas"


class Catalogue(unittest.TestCase):
    def test_paginated_full_catalogue_includes_every_occurrence_once_and_no_private_text(self):
        from dataguard.basel_catalogue import search
        data=search(limit=30)
        self.assertEqual(data["pdf"],basel.PINNED)
        self.assertEqual(data["pages"],1430)
        self.assertEqual(data["signs"],315)
        self.assertEqual(data["graphics"],495)
        self.assertGreaterEqual(data["total"],820)
        self.assertEqual(sum(data["groups"].values()),data["total"])
        ids=[r["id"] for n in range(0,data["total"],30) for r in search(limit=30,offset=n)["items"]]
        self.assertEqual(len(set(ids)),data["total"])
        self.assertTrue(all(not r["automatic"] for r in data["items"]))
        self.assertNotIn("tree",str(data["items"]))
        self.assertIn("mr2-cap",{x["id"] for x in data["cases"]})
        self.assertEqual(search(section="CRE31",group="example")["items"],[])
        self.assertEqual(search(query="CRE31.9999")["items"],[])
        self.assertEqual(search(query="CRE31.5",section="OPE25")["items"],[])
        self.assertEqual(search(query="qzvvvfoo private-test")["items"],[])
        for payload in [dict(limit=51),dict(limit=True),dict(offset=-1),dict(query="test\x00"),
                        dict(query="z"*241),dict(section="mar55"),dict(group="unbounded")]:
            with self.assertRaises(ValueError):
                search(**payload)

    def test_bilingual_local_ranking_preserves_exact_locators_and_exposes_uncertainty(self):
        from dataguard.basel_catalogue import search
        with patch("httpx.Client.send",side_effect=AssertionError):
            for query,match in [("CRE31.5","CRE31-003"),("cre 31 . 5 капитал","CRE31-003"),
                                ("expected shortfall","MAR33-001"),("горизонты ликвидности","MAR33-001"),
                                ("погашение кредитов CPR","SRP31-013"),("OV1 22/c","DIS50-B00109"),
                                ("MR2 12","DIS50-B00103"),("корреляця PD","CRE31-001"),
                                ("CRE99.19(3)","CRE99-B00172"),("ILDC","OPE25-003"),
                                ("досрочное изъятие вкладов","SRP31-019")]:
                with self.subTest(query=query):
                    hits=search(query=query)["items"]
                    self.assertIn(match,[r["id"] for r in hits[:6]])
            self.assertEqual({r["reference"] for r in search(query="CRE31.5")["items"]},{"CRE31.5"})
            self.assertEqual([x["id"] for x in search(query="CRE31-003")["items"]],["CRE31-003"])
            for hit in search(query="CRE99.19(3)")["items"]:
                self.assertEqual(hit["reference"],"CRE99.19(3)")
            hits=search(query="MR2 12",group="example")["items"]
            self.assertTrue(hits and all(r["kind"]=="illustration" for r in hits))

    def test_detail_by_id_reconstructs_both_sources_and_controlled_relationships(self):
        from dataguard.basel_catalogue import detail
        x=detail("CRE31-003")
        self.assertIn("G(0.999)",x["expressions"][0]["text"])
        self.assertEqual(x["page"],265)
        self.assertTrue(x["url"].endswith("#31.5"))
        self.assertEqual(x["effective"],"2023-01-01")
        self.assertTrue({"CRE31-001","CRE31-002","CRE31-004"}<={r["id"] for r in x["related"]})
        self.assertNotIn("CRE31-010",{r["id"] for r in x["related"]})
        y=detail("DIS20-B00205")
        self.assertTrue(y["url"].endswith("#TABLE.4"))
        self.assertTrue(y["review"])
        self.assertIn("DIS50-B00109",{r["id"] for r in y["related"]})
        self.assertEqual(y["cases"][0]["id"],"mr2-cap")
        self.assertIn("OPE25-005",{r["id"] for r in detail("DIS60-B00085")["related"]})
        self.assertEqual(detail("CRE99-013")["reconstruction"]["arithmetic"]["status"],"rounded")
        x["expressions"][0]["text"]="private-test"
        self.assertNotIn("private-test",str(detail("CRE31-003")))
        for key in ["../secret","https://example.test","CRE31-999","CRE31.5"]:
            with self.assertRaises(ValueError):
                detail(key)

    def test_agent_keeps_examples_and_disagreement_out_of_automatic_answers(self):
        with patch("dataguard.regulations.search_basel",side_effect=AssertionError):
            samples=[]
            rows,hint=regulations.lookup_with_hint("Формула CRE31.5 для капитала",examples=samples)
            self.assertIn("CRE31-003",[r["formula_id"] for r in rows])
            self.assertTrue(all(r["local_pdf"] and r["sha256"]==basel.PINNED for r in rows))
            self.assertIn("G(0.999)",rows[0]["summary"])
            self.assertFalse(samples)
            rows,hint=regulations.lookup_with_hint("Формула CRE99.40",examples=samples)
            self.assertEqual(rows,[])
            self.assertEqual(samples[0]["kind"],"illustration")
            self.assertIn("569",samples[0]["summary"])
            results=regulations.lookup("Basel формула OV1 22/c")
            self.assertTrue({"DIS20-B00205","DIS50-B00109"}<={r["formula_id"] for r in results})
            self.assertIn("свер",results[0]["summary"].lower())
            self.assertFalse(regulations.lookup("Basel формула CRE31.999"))
        with patch("dataguard.basel_catalogue.search",side_effect=AssertionError):
            self.assertFalse(any(f.get("formula_id") for f in regulations.lookup("ЦБ РФ формула LCR")))
            self.assertEqual(regulations.lookup("Basel CET1")[0]["code"],"CET1")


class FormulaAPI(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def test_authentication_validation_revocation_and_no_outbound_language_model_call(self):
        self.assertEqual(self.call(URL,{})[0],401)
        with patch("dataguard.agent_graph.external_selection",side_effect=AssertionError):
            status,headers,data=self.call(URL,{"query":"CRE31.5"},self.owner)
            self.assertEqual(status,200)
            self.assertIn("no-store",headers.get("Cache-Control",headers.get("cache-control","")))
            self.assertEqual(data["total"],4)
            self.assertEqual(self.call(URL,{"key":"CRE31-003"},self.other)[2]["page"],265)
            for bad in [{"key":"nonexistent-private-test"},{"query":"private-test","key":"CRE31-003"},
                        {"query":"private-test","url":"https://example.test"},{"query":"x"*241},
                        {"limit":0},{"offset":True},{"query":1}]:
                status,_,data=self.call(URL,bad,self.owner)
                self.assertIn(status,(400,404,422))
                self.assertNotIn("private-test",str(data))
            with patch("dataguard.discovery.discover",side_effect=AssertionError):
                status,_,answer=self.call("agent/search",{"question":"Basel формула OV1 22/c","provider":"external",
                                                        "regulation":"library"},self.owner)
            self.assertEqual(status,200)
            self.assertEqual(answer["mode"],"regulations")
            self.assertEqual(answer["examples"][0]["kind"],"illustration")
            self.assertTrue(all(x["kind"]=="publication" for x in answer["evidence"]))
            self.assertIn("свер",answer["answer"].lower())
            self.assertNotIn("discovery",answer)
        def revoke(**kwargs):
            with self.server.state.transaction() as db:
                db.execute("DELETE FROM sessions")
            return {"private-test":True}
        with patch("dataguard.basel_catalogue.search",side_effect=revoke):
            status,_,body=self.call(URL,{},self.owner)
            self.assertIn(status,(401,403))
            self.assertNotIn("private-test",str(body))
