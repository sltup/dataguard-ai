"""Reporting standard selection must happen before materialising a private ledger."""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import test_live_monitoring as live
from dataguard import finance_controls as finance,reporting_scope as scope
from dataguard.excel_source import open_sandbox,quoted

DAY="2025-12-31"
HEAD="entity_id;date;unit;reporting_standard;r1250;r4500\n"
DATA=("account-alpha;2025-12-31;thousands;РСБУ;100;101\n"
      "account-alpha;2025-12-31;thousands;МСФО;100;500\n")
LINK=dict(organization="commercial",day=DAY,form="links",link="cash.composition")


class Selection(unittest.TestCase):
    def test_duckdb_and_api_agree_on_exact_marker_labels_even_in_quoted_columns(self):
        values=[*scope.LABELS,"  MCФO ","IFRS\u00a0(RU)","\tМСФО  РФ\n","IFrS","МФСО","не РСБУ",
                "Russian   GAAP","IFRS_iasb","I\u200bFRS","IFRſ","US GAAP","",None,"РСБУ" + " "*48]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"scope.duckdb"
            table='safe" ledger'
            with closing(open_sandbox(path,read_only=False)) as db:
                db.execute("CREATE TABLE "+quoted(table)+'("Стандарт отчётности" VARCHAR)')
                db.executemany("INSERT INTO "+quoted(table)+" VALUES (?)",[(v,) for v in values])
            profile=dict(engine="duckdb",sheets=[dict(table=table)],_sandbox_path=path)
            response=finance.standards(profile,table)
            self.assertEqual(response,{**scope.survey(values),"marked":True})
            self.assertNotIn("ledger",str(response))
            with self.assertRaises(ValueError):
                finance.standards(profile,table+'"; drop table ledger')
            with self.assertRaises(ValueError):
                finance.standards({**profile,"engine":"postgres"},table)

    def test_unmarked_legacy_report_cannot_silently_change_its_definition_after_reload(self):
        from dataguard.excel_source import import_csv
        with tempfile.TemporaryDirectory() as tmp:
            def file(name,body):
                path=Path(tmp)/(name+".duckdb")
                sheets=import_csv(body.encode(),path,"demo")
                return dict(engine="duckdb",sheets=sheets,_sandbox_path=path),sheets[0]["table"]
            old=file("before",(HEAD+DATA.splitlines(True)[0]).replace("reporting_standard;","").replace("РСБУ;",""))
            mixed=file("after",HEAD+DATA)
            self.assertFalse(finance.standards(*old)["marked"])
            self.assertFalse(finance.standards(*old)["suggested"])
            result=finance.run(*old,LINK)
            self.assertEqual(result["rounding"],1)
            blocked=finance.run(*mixed,{**LINK,"baseline":result["baseline"]})
            self.assertEqual(blocked["status"],"unknown")
            self.assertFalse(blocked["checks"])
            with self.assertRaises(ValueError):
                finance.run(*mixed,LINK)
            new=finance.run(*mixed,dict(**LINK,standard="rsbu"))
            self.assertNotIn("account-alpha",str(new))
            self.assertEqual(new["rounding"],1)
            self.assertEqual(new["differences"],0)
            self.assertEqual(new["selection"],dict(standard="rsbu",selected=1,other=1,unknown=0))
            lost=finance.run(*old,dict(**LINK,standard="rsbu",binding=new["binding"],baseline=new["baseline"]))
            self.assertEqual(lost["status"],"unknown")


class ReportingWorkspace(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def ready(self,text=HEAD+DATA):
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:
            thread.join()
        self.server.monitor_worker.join()
        book=self.server.state.import_excel(1,"reports.csv",text.encode())
        self.source=dict(id=book["id"],table=book["sheets"][0]["table"])

    def test_scope_is_owner_only_read_only_and_returns_neither_raw_labels_nor_rows(self):
        self.ready(HEAD+DATA+"private-company;2025-12-31;thousands;private-value;86;80\n")
        url="rules/finance-scope"
        self.assertEqual(self.call(url,self.source)[0],401)
        self.assertEqual(self.call(url,self.source,self.other)[0],404)
        status,_,survey=self.call(url,self.source,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(survey["suggested"],["rsbu","ifrs_ru"])
        self.assertTrue(survey["mixed"])
        self.assertEqual(survey["counts"],dict(rsbu=1,ifrs_ru=1,unknown=1))
        self.assertNotIn("private",str(survey))
        self.assertNotIn("account-alpha",str(survey))
        self.assertFalse(self.call("rules",cookie=self.owner)[2])
        reply=self.call("rules/finance",{**self.source,**LINK,"standard":"rsbu"},self.owner)
        self.assertEqual(reply[0],200)
        self.assertFalse(reply[2]["token"])
        self.assertEqual(reply[2]["result"]["selection"]["unknown"],1)
        self.assertNotIn("private-",str(reply))
        self.assertEqual(self.call("monitor/incidents",cookie=self.owner)[2],[])

    def test_owner_gets_a_separate_preview_only_for_the_chosen_basis(self):
        self.ready()
        body={**LINK,**self.source}
        for change in ({},{"standard":"ifrs_ru"},{"standard":"both"},{"standard":"IASB"}):
            self.assertEqual(self.call("rules/finance",{**body,**change},self.owner)[0],400)
        status,_,draft=self.call("rules/finance",{**body,"standard":"rsbu"},self.owner)
        self.assertEqual(status,200)
        self.assertIn("РСБУ",draft["summary"])
        self.assertEqual(draft["result"]["rounding"],1)
        self.assertEqual(draft["result"]["differences"],0)
        self.assertNotIn("binding",draft["result"])
        self.assertNotIn("account-",str(draft))
        self.assertTrue(draft.get("token"))
        self.assertFalse(self.call("rules",cookie=self.owner)[2])
        approve=dict(token=draft["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
        self.assertEqual(self.call("rules/confirm",approve,self.other)[0],404)
        self.assertEqual(self.call("rules/confirm",approve,self.owner)[0],200)
        self.server.rule_worker.check_due()
        active=self.call("rules",cookie=self.owner)[2]
        self.assertEqual([x["standard"] for x in active],["rsbu"])
        events=self.call("monitor/incidents",cookie=self.owner)[2]
        self.assertEqual([e["code"].split(":")[0] for e in events],["report_rounding"])
        self.assertEqual(self.call("rules/history",cookie=self.owner)[2]["items"][0]["standard"],"rsbu")
        graph=self.call("rules/graph?standard=rsbu",cookie=self.owner)[2]
        self.assertTrue([x for x in graph["nodes"] if x.get("standard")=="rsbu"])
        self.assertTrue(all(x.get("standard")=="rsbu" for x in graph["nodes"] if "revision" in x))

    def test_revoking_the_source_during_detection_returns_no_aggregate_either(self):
        self.ready()
        fn=finance.standards
        def revoke(*args):
            result=fn(*args)
            with self.server.state.transaction() as db:
                db.execute("DELETE FROM connections WHERE id=?",(self.source["id"],))
            return result
        with patch.object(finance,"standards",side_effect=revoke):
            status,_,body=self.call("rules/finance-scope",self.source,self.owner)
        self.assertEqual(status,409)
        self.assertNotIn("counts",str(body))
