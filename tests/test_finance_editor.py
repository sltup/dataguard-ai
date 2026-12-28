"""The downloadable exercise must go through the same parser and preview as the user's own report."""
import csv
from io import StringIO
from pathlib import Path
import unittest

import test_live_monitoring as live
from dataguard import reporting_rules as r, reporting_examples as examples


class ReportingExamples(unittest.TestCase):
    def test_examples_are_synthetic_round_trip_and_cover_every_label_and_supported_period(self):
        for card in r.cards():
            rule=r.RULES[card["key"]]
            self.assertEqual(set(card["columns"]),set(card["example"]))
            self.assertTrue(all(v.strip() for v in card["columns"].values()))
            self.assertTrue(card["scenario"])
            self.assertEqual(card["target"],rule.fields[0])
            for day in r.DAYS:
                body=examples.demo_csv(rule.key,day)
                self.assertTrue(body.startswith("\ufeffentity_id;"))
                rows=list(csv.DictReader(StringIO(body.lstrip("\ufeff")),delimiter=";"))
                self.assertEqual({row["entity_id"] for row in rows},{"demo-1","demo-2","demo-3"})
                self.assertEqual([r.assess(rule,row) for row in rows],["within","rounding","outside"])
                self.assertTrue(all(row["date"]==day and row["period_start"]==day[:4]+"-01-01" for row in rows))
                result=r.evaluate(rows,rule,day)
                self.assertFalse(result["incomplete"])
                self.assertEqual((result["rounding"],result["differences"]),(1,1))
                self.assertTrue(all(not v.startswith(("=","+","@")) for row in rows for v in row.values()))
        for key,day in [("mixed","2024-12-31"),("mixed","2026-03-31"),("ifrs_ru.cash_flow","2027-12-31"),
                        ("ifrs","2025-12-31"),("../","2025-12-31")]:
            with self.assertRaises(ValueError):
                examples.demo_csv(key,day)

    def test_readme_csv_stays_in_sync(self):
        self.assertEqual(Path("docs/examples/reporting-mixed.csv").read_bytes(),
                         examples.demo_csv("mixed",r.DAYS[0]).encode())
        guide=Path("docs/REPORTING_STANDARDS.md").read_text()
        for rule in r.RULES.values():
            self.assertIn(rule.source.url,guide)
            self.assertIn(rule.expression,guide)
            self.assertIn(rule.key,guide)


class FinanceEditorAPI(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def test_download_takes_only_catalog_identity_and_date_then_previews_without_consent(self):
        url="rules/reporting-example"
        request=dict(link="mixed",day="2025-12-31")
        self.assertEqual(self.call(url,request)[0],401)
        for changes in (dict(link="unlisted"),dict(day="2027-12-31"),dict(id=1),dict(values={"private":42})):
            status,_,error=self.call(url,{**request,**changes},self.owner)
            self.assertEqual(status,400)
            self.assertNotIn("private",str(error))
        status,_,example=self.call(url,request,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(example["csv"],examples.demo_csv("mixed",request["day"]))
        book=self.server.state.import_excel(1,"demo.csv",example["csv"].encode())
        src=dict(id=book["id"],table=book["sheets"][0]["table"])
        summary=self.call("rules/finance-scope",src,self.owner)[2]
        self.assertTrue(summary["mixed"])
        self.assertEqual(summary["counts"],dict(rsbu=2,ifrs_ru=2,unknown=0))
        for standard,rounding,diff in [("rsbu",1,0),("ifrs_ru",0,1)]:
            data=dict(src,form="reporting",standard=standard,link=standard+".inventory",
                      day=request["day"],organization="commercial")
            code,_,plan=self.call("rules/finance",data,self.owner)
            self.assertEqual(code,200)
            result=plan["result"]
            self.assertEqual(result["checks"][0]["passed"],1)
            self.assertEqual((result["rounding"],result["differences"]),(rounding,diff))
            self.assertEqual(result["selection"]["selected"],2)
            self.assertTrue(plan["token"])
        self.assertFalse(self.call("rules",cookie=self.owner)[2])

    def test_all_downloads_work_after_real_import(self):
        for key,rule in r.RULES.items():
            body=dict(link=key,day="2026-12-31")
            status,_,payload=self.call("rules/reporting-example",body,self.owner)
            self.assertEqual(status,200)
            book=self.server.state.import_excel(1,"demo.csv",payload["csv"].encode())
            src=dict(id=book["id"],table=book["sheets"][0]["table"])
            status,_,plan=self.call("rules/finance",dict(src,**body,form="reporting",
                standard=rule.standard,organization="commercial"),self.owner)
            self.assertEqual(status,200)
            result=plan["result"]
            self.assertEqual((result["rounding"],result["differences"]),(1,1),key)
            self.assertTrue(plan["token"],key)
