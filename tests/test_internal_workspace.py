"""Run every downloaded workbook through the real sandbox, FastAPI consent and live incident store."""
import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook
import test_live_monitoring as live
from dataguard import internal_calculations as ic, internal_examples as demo
from dataguard.workspace import file_revision


class ExcelInputs(unittest.TestCase):
    def test_offline_bundle_has_twelve_independent_workbooks_and_no_other_local_files(self):
        with TemporaryDirectory() as temp:
            dest=Path(temp)
            (dest/"private").write_text("never copy")
            output=demo.export(dest)
            self.assertEqual(output,dest/"internal-examples.zip")
            self.assertEqual(len(list((dest/"internal-examples").glob("*.xlsx"))),12)
            with ZipFile(output) as archive:
                self.assertEqual(set(archive.namelist()),
                                 {f"{c}-{v}.xlsx" for c in ic.SOURCES for v in demo.VERSIONS})
                for name in archive.namelist():
                    self.assertEqual(archive.read(name),(dest/"internal-examples"/name).read_bytes())

    def test_examples_are_regular_workbooks_without_macros_external_links_formula_caches_or_hidden_data(self):
        for case in ic.SOURCES:
            for version in demo.VERSIONS:
                data=demo.workbook(case,version)
                with ZipFile(BytesIO(data)) as book:
                    self.assertFalse(any("externalLink" in name or "vba" in name for name in book.namelist()))
                xlsx=load_workbook(BytesIO(data),read_only=True,data_only=False,keep_links=False)
                try:
                    self.assertEqual(list(xlsx.sheetnames),list(ic.SOURCES[case]))
                    for sheet in xlsx.worksheets:
                        self.assertEqual(sheet.sheet_state,"visible")
                        self.assertFalse(any(c.data_type=="f" for row in sheet for c in row))
                finally:xlsx.close()


class InternalApi(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def stop(self):
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:thread.join()
        self.server.monitor_worker.join()

    def load(self,case,version="fault",replace=None):
        state=self.server.state
        status,_,data=self.call("rules/internal-demo",dict(case=case,version=version),self.owner)
        self.assertEqual(status,200)
        self.assertTrue(data["synthetic"])
        self.assertEqual(data["policy"]["summary"],ic.TITLES[case])
        self.assertEqual(data["result"]["status"],{"normal":"pass","fault":"breach","partial":"unknown"}[version])
        self.assertEqual(data["day"],"2025-06-30" if case=="ov1" else demo.DAY)
        self.assertGreaterEqual(len(data["policy"]["limits"]),2)
        self.assertEqual([x["table"] for x in data["sources"]],list(ic.SOURCES[case]))
        params={"replace":f"{replace}:{file_revision(state.connection(1,replace))}"} if replace else {}
        book=state.import_excel(1,case+".xlsx",base64.b64decode(data["xlsx"],validate=True),**params)
        return dict(id=book["id"],table=ic.SOURCES[case][-1],day=data["day"],case=case)

    def test_demo_requires_login_and_has_no_side_effects_or_arbitrary_upload_target(self):
        demo_url="rules/internal-demo"
        body=dict(case="credit",version="fault")
        self.assertEqual(self.call(demo_url,body)[0],401)
        self.assertEqual(self.call(demo_url,body,self.owner)[0],200)
        for changes in (dict(case="../"),dict(version="private"),dict(id=4),dict(url="http://example.invalid"),
                        dict(payload="unsafe-input")):
            code,_,data=self.call(demo_url,{**body,**changes},self.owner)
            self.assertEqual(code,400)
            self.assertNotIn("unsafe-input",str(data))
        for path in ("connections","rules","monitor/incidents"):
            self.assertEqual(self.call(path,cookie=self.owner)[2],[])

    def test_ov1_mapping_source_and_unconfirmed_dates_cannot_be_submitted_by_the_browser(self):
        source=self.load("ov1")
        status,_,data=self.call("rules/internal",source,self.owner)
        self.assertEqual(status,200)
        self.assertIn("EBA",data["scope"])
        self.assertIn("C 02.00.a",data["scope"])
        self.assertTrue(data["policy"]["source"]["url"].startswith("https://www.eba.europa.eu/assets/TE2025/"))
        self.assertEqual(self.call("rules/internal",{**source,"source":"unknown"},self.owner)[0],400)
        status,_,missing=self.call("rules/internal",{**source,"day":"2025-12-31"},self.owner)
        self.assertEqual(status,200)
        self.assertIsNone(missing["token"])
        self.assertEqual(missing["result"]["status"],"unknown")
        self.assertFalse(missing["result"]["rows"])
        partial=self.load("ov1","partial")
        body=self.call("rules/internal",partial,self.owner)[2]
        self.assertIsNone(body["token"])
        self.assertIn("0770",body["result"]["detail"])

    def test_four_workbook_previews_require_consent_and_do_not_leak_into_the_monitor_history(self):
        self.stop()
        seen=lambda:self.call("monitor/incidents",cookie=self.owner)[2]
        sources=[]
        for case in ic.SOURCES:
            request=self.load(case)
            sources.append(request)
            url="rules/internal"
            self.assertEqual(self.call(url,request)[0],401)
            self.assertEqual(self.call(url,request,self.other)[0],404)
            self.assertEqual(self.call(url,{**request,"table":ic.SOURCES[case][0]},self.owner)[0],400)
            code,_,draft=self.call(url,request,self.owner)
            self.assertEqual(code,200,draft.get("error"))
            self.assertTrue(draft["token"])
            self.assertEqual(draft["result"]["status"],"breach")
            self.assertEqual(draft["result"]["visible_totals"],"match")
            self.assertTrue(draft["result"]["rows"])
            self.assertEqual(len(seen()),len(sources)-1)
            apply=dict(token=draft["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
            self.assertEqual(self.call("rules/confirm",apply,self.other)[0],404)
            self.assertEqual(self.call("rules/confirm",apply,self.owner)[0],200)
            self.server.rule_worker.check_due()
            self.assertEqual(len(seen()),len(sources))
        self.assertTrue(all(x["status"]=="opened" for x in seen()))
        self.assertTrue(all(x["code"].startswith("report_difference:") for x in seen()))
        self.assertFalse(self.call("monitor/incidents",cookie=self.other)[2])
        for path in ("monitor/incidents","rules","rules/history"):
            text=json.dumps(self.call(path,cookie=self.owner)[2])
            for marker in ["M-01","F-01","T-01","OV-01","90000000.00","1500.00","3200.00","26200.00","3650000"]:
                self.assertNotIn(marker,text)
        def run(book,version):
            self.load(book["case"],version,book["id"])
            with self.server.state.transaction() as db:
                db.execute("UPDATE custom_rules SET next_at=0 WHERE connection_id=?",(book["id"],))
            self.server.rule_worker.check_due()
        run(sources[0],"partial")
        self.assertEqual(sum(x["status"]=="resolved" for x in seen()),0)
        self.assertTrue(any(x["code"].startswith("rule_unavailable:") for x in seen()))
        for i,book in enumerate(sources):
            run(book,"normal")
            latest={x["code"]:x["status"] for x in sorted(seen(),key=lambda x:x["id"])}
            self.assertEqual(sum(status=="opened" for status in latest.values()),3-i)
        self.assertEqual(len(seen()),10)
        for key in latest:
            self.assertEqual([x["status"] for x in sorted(seen(),key=lambda x:x["id"]) if x["code"]==key],
                             ["opened","resolved"])

    def test_reload_invalidates_preview_and_unchanged_input_skips_new_reconstruction(self):
        self.stop()
        book=self.load("margin")
        def consent():
            return dict(token=self.call("rules/internal",book,self.owner)[2]["token"],
                        boundary_ok=True,interval_seconds=60,confirmed=True)
        old=consent()
        self.load("margin","normal",book["id"])
        self.assertIn(self.call("rules/confirm",old,self.owner)[0],(404,409))
        signed=consent()
        self.assertEqual(self.call("rules/confirm",signed,self.owner)[0],200)
        self.assertEqual(self.call("rules/confirm",signed,self.owner)[0],409)
        self.server.rule_worker.check_due()
        with self.server.state.transaction() as db:
            db.execute("UPDATE custom_rules SET next_at=0")
        with patch.object(ic,"run",wraps=ic.run) as called:
            self.server.rule_worker.check_due()
            called.assert_not_called()
        self.assertFalse(self.call("monitor/incidents",cookie=self.owner)[2])

    def test_duplicate_monitor_is_rejected_even_with_two_separate_previews(self):
        self.stop()
        source=self.load("treasury")
        for expected in [200,409]:
            preview=self.call("rules/internal",source,self.owner)[2]
            body=dict(token=preview["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
            self.assertEqual(self.call("rules/confirm",body,self.owner)[0],expected)
        self.assertEqual(len(self.call("rules",cookie=self.owner)[2]),1)

    def test_refuse_new_rule_and_suppress_rows_if_access_is_lost_while_reading(self):
        self.stop()
        request=self.load("margin")
        with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
            code,_,response=self.call("rules/internal",request,self.owner)
        self.assertIn(code,(401,403))
        self.assertNotIn("M-01",str(response))
        with self.server.state.transaction() as db:
            self.assertFalse(db.execute("SELECT COUNT(*) FROM custom_rules").fetchone()[0])
        request=self.load("treasury","partial")
        result=self.call("rules/internal",request,self.owner)[2]
        self.assertIsNone(result["token"])
        self.assertTrue(result["result"]["incomplete"])

    def test_partial_inputs_keep_independent_credit_objects_visible(self):
        request=self.load("credit","partial")
        code,_,body=self.call("rules/internal",request,self.owner)
        self.assertEqual(code,200)
        self.assertIsNone(body["token"])
        self.assertEqual({row["object"] for row in body["result"]["rows"]},{"F-02","F-03"})
        self.assertIn("вероятност",body["result"]["detail"].lower())
