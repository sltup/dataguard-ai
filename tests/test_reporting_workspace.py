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

    def test_one_calculation_failure_does_not_invalidate_the_other_basis_or_expose_raw_details(self):
        self.ready(self.mixed_inventory())
        for standard in ("rsbu","ifrs_ru"):
            query={**self.source,"form":"reporting","link":standard+".inventory",
                   "organization":"commercial","day":DAY,"standard":standard}
            draft=self.call("rules/finance",query,self.owner)[2]
            body=dict(token=draft["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
            self.assertEqual(self.call("rules/confirm",body,self.owner)[0],200)
        real=finance.run
        def selective(profile,table,spec):
            if spec["standard"]=="rsbu":
                raise ValueError("private-message")
            return real(profile,table,spec)
        with patch.object(finance,"run",side_effect=selective):
            self.server.rule_worker.check_due()
        data=self.call("rules",cookie=self.owner)[2]
        self.assertEqual({row["standard"]:row["status"] for row in data},{"rsbu":"error","ifrs_ru":"breach"})
        self.assertNotIn("private-message",str(data))
        events=self.call("monitor/incidents",cookie=self.owner)[2]
        self.assertNotIn("private-message",str(events))
        self.assertCountEqual([e["code"].split(":")[0] for e in events],["rule_unavailable","report_difference"])

    @staticmethod
    def mixed_inventory():
        return ("entity_id;item_id;reporting_standard;date;period_start;unit;perimeter;measurement;cost;nrv;carrying_amount\n"
                "demo-x;sku-001;РСБУ;2025-12-31;2025-01-01;thousands;separate;lower_cost_nrv;900;890;891\n"
                "demo-x;sku-001;МСФО РФ;2025-12-31;2025-01-01;thousands;consolidated;lower_cost_nrv;920;895;900\n")

    def test_commercial_dual_ledger_requires_two_consents_and_two_histories(self):
        from dataguard.workspace import file_revision
        from dataguard.reporting_rules import RULES
        head,_,raw=self.mixed_inventory().partition("\n")
        head+="\n"
        self.ready(head+raw)
        cards_api="rules/reporting"
        self.assertEqual(self.call(cards_api)[0],401)
        status,_,cards=self.call(cards_api,cookie=self.owner)
        self.assertEqual(status,200)
        self.assertEqual({c["key"] for c in cards},set(RULES))
        for card in cards:
            self.assertEqual(card["standard"],card["key"].split(".")[0])
            self.assertEqual(card["days"],[DAY,"2026-12-31"])
            self.assertIn("Минфина",card["order"])
            self.assertIn("reporting_standard",card["example"])
            self.assertIn("https://",card["reference"])
            self.assertIn("clause",card)
        def preview(standard,**updates):
            body={**self.source,"form":"reporting","link":standard+".inventory",
                  "organization":"commercial","day":DAY,"standard":standard}
            return self.call("rules/finance",{**body,**updates},self.owner)
        for change in (dict(link="rsbu.inventory"),dict(organization="budget"),dict(day="2027-12-31"),
                       dict(fields={"cost":"nrv"}),dict(link=""),dict(form="vat")):
            self.assertEqual(preview("ifrs_ru",**change)[0],400)
        drafts=[preview(s)[2] for s in ("rsbu","ifrs_ru")]
        self.assertNotEqual(drafts[0]["token"],drafts[1]["token"])
        self.assertIn("РСБУ",drafts[0]["summary"])
        self.assertIn("МСФО",drafts[1]["summary"])
        self.assertEqual(drafts[0]["result"]["rounding"],1)
        self.assertEqual(drafts[1]["result"]["differences"],1)
        self.assertEqual(drafts[1]["result"]["rounding"],0)
        self.assertNotIn("sku-001",str(drafts))
        events=lambda:self.call("monitor/incidents",cookie=self.owner)[2]
        monitors=lambda:self.call("rules",cookie=self.owner)[2]
        history=lambda:self.call("rules/history",cookie=self.owner)[2]["items"]
        def apply(i):
            body=dict(token=drafts[i]["token"],boundary_ok=True,interval_seconds=60+i,confirmed=True)
            self.assertEqual(self.call("rules/confirm",body,self.owner)[0],200)
            self.server.rule_worker.check_due()
        self.assertEqual(events()+monitors()+history(),[])
        apply(0)
        self.assertEqual([x["standard"] for x in monitors()],["rsbu"])
        self.assertEqual([x["standard"] for x in history()],["rsbu"])
        self.assertEqual([x["code"].split(":")[0] for x in events()],["report_rounding"])
        apply(1)
        self.assertEqual({x["standard"] for x in monitors()},{"rsbu","ifrs_ru"})
        self.assertEqual({x["standard"] for x in history()},{"rsbu","ifrs_ru"})
        self.assertEqual({x["code"].split(":")[0] for x in events()},{"report_rounding","report_difference"})
        for x in history():
            self.assertEqual((x["valid_from"],x["valid_to"]),("2025-01-01","2026-01-01"))
        self.assertEqual(self.call("rules",cookie=self.other)[2],[])
        def reload(text):
            state=self.server.state
            key=self.source["id"]
            state.import_excel(1,"reports.csv",text.encode(),replace=f"{key}:{file_revision(state.connection(1,key))}")
            with state.transaction() as db:
                db.execute("UPDATE custom_rules SET next_at=0")
            self.server.rule_worker.check_due()
        reload((head+raw).replace(";891\n",";890\n"))
        self.assertEqual([x["code"].split(":")[0] for x in events() if x["status"]=="resolved"],
                         ["report_rounding"])
        from dataguard.workspace import RequestError
        with self.assertRaises(RequestError):
            reload((head+raw).replace("reporting_standard","scenario"))
        reload((head+raw).replace("РСБУ;",";").replace("МСФО РФ;",";"))
        self.assertEqual(sum(x["code"].startswith("rule_unavailable:") for x in events()),2)
        self.assertEqual(sum(x["status"]=="resolved" for x in events()),1)
        self.assertFalse(any("sku-001" in str(x) or "demo-x" in str(x) for x in events()+monitors()+history()))

    def test_mixed_annual_rows_do_not_pair_prior_ifrs_with_current_rsbu(self):
        text=("entity_id;date;unit;gaap;r4450;r4500\n"
              "demo;2024-12-31;thousands;IFRS;100;121\n"
              "demo;2025-12-31;thousands;РСБУ;121;175\n")
        self.ready(text)
        body=dict(**self.source,organization="commercial",day=DAY,form="links",link="cash.continuity",standard="rsbu")
        status,_,reply=self.call("rules/finance",body,self.owner)
        self.assertEqual(status,200)
        self.assertTrue(reply["result"]["incomplete"])
        self.assertFalse(reply["token"])
        self.assertFalse(self.call("rules",cookie=self.owner)[2])
