"""Approval, rechecks, change control and isolation of live regulatory monitors."""
import json
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from dataguard import regulatory_monitor as monitor
from dataguard.control_examples import spreadsheet
from dataguard.workspace import file_revision

CBR = "cbr:universal:Н6"
BIS = "basel:basel:CET1"
DAY = "2026-03-31"


class RegulatoryApi(unittest.TestCase):
    signup = live.LiveMonitoringTest.signup
    call = live.LiveMonitoringTest.call

    def setUp(self):
        live.LiveMonitoringTest.setUp(self)
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:
            thread.join()
        self.server.monitor_worker.join()
        self.state = self.server.state
        self.row = dict(date=DAY, entity_id="private_entity", unit="pct", Н6="26.7315", CET1="3.3977")
        self.cid = self.load(self.row)["id"]

    def load(self, row, replace=None, *, preview=False):
        params = dict(replace=f"{replace}:{file_revision(self.state.connection(1,replace))}") if replace else {}
        return self.state.import_excel(1, "ratios.csv", spreadsheet([row]), preview=preview, **params)

    def preview(self, key, **params):
        body = dict(id=self.cid, table="ratios", key=key, day=DAY)
        return self.call("rules/regulatory", {**body, **params}, self.owner)

    def prepare(self, key, **params):
        code, _, data = self.preview(key, **params)
        self.assertEqual(code, 200, data)
        self.assertTrue(data["token"], data)
        return data, dict(token=data["token"], confirmed=True, boundary_ok=True, interval_seconds=60)

    def changes(self):
        return self.call("monitor/incidents", cookie=self.owner)[2]

    def tick(self):
        with self.state.transaction() as db:
            db.execute("UPDATE custom_rules SET next_at=0 WHERE enabled=1")
        self.server.rule_worker.check_due()

    def history(self):
        return self.call("rules/history", cookie=self.owner)[2]["items"]

    def test_owner_consent_separate_incidents_hold_and_recovery(self):
        self.assertEqual(self.call("rules/regulatory")[0],401)
        self.assertEqual(self.call("rules/regulatory",cookie=self.owner)[0],200)
        request = dict(id=self.cid,table="ratios",key=CBR,day=DAY)
        self.assertEqual(self.call("rules/regulatory",request,self.other)[0],404)
        for override in [dict(url="invalid"),dict(limit=27),dict(key="unknown"),dict(day="2027-01-01"),
                         dict(table="absent"),dict(organization="budget")]:
            self.assertEqual(self.call("rules/regulatory",{**request,**override},self.owner)[0],400)
        for key in (CBR,BIS):
            data, approval = self.prepare(key)
            self.assertEqual(data["result"]["status"],"breach")
            self.assertEqual(self.changes(),[])
            self.assertEqual(self.call("rules/confirm",approval,self.other)[0],404)
            self.assertEqual(self.call("rules/confirm",dict(approval,confirmed=False),self.owner)[0],400)
            self.assertEqual(self.call("rules/confirm",approval,self.owner)[0],200)
        self.tick()
        self.assertCountEqual([e["code"].split(":")[0] for e in self.changes()],["cbr_threshold","basel_advisory"])
        self.assertFalse(self.call("monitor/incidents",cookie=self.other)[2])
        self.assertFalse(self.call("rules/history",cookie=self.other)[2]["items"])
        self.tick()
        self.assertEqual(len(self.history()),2)
        self.load(dict(self.row,Н6="",CET1="4.5"),self.cid)
        self.tick()
        latest={e["code"].split(":")[0]:e["status"] for e in sorted(self.changes(),key=lambda x:x["id"])}
        self.assertEqual(latest,{"cbr_threshold":"opened","basel_advisory":"resolved","rule_unavailable":"opened"})
        self.load(dict(self.row,Н6="25",CET1="4.50"),self.cid)
        self.tick()
        self.assertEqual(sum(r["status"]=="resolved" for r in self.changes()),3)
        for page in [self.changes(),self.history(),self.call("rules",cookie=self.owner)[2]]:
            for marker in ["private_entity","26.7315","3.3977"]:
                self.assertNotIn(marker,json.dumps(page))

    def test_stale_preview_and_unavailable_input_cannot_be_approved(self):
        _, approval = self.prepare(CBR)
        self.load(dict(self.row,Н6=None),self.cid)
        # Replacement deletes all unapproved drafts in the same transaction.
        self.assertEqual(self.call("rules/confirm",approval,self.owner)[0],404)
        self.assertIsNone(self.preview(CBR)[2]["token"])
        self.assertFalse(self.history())

    def test_policy_change_needs_new_approval_even_for_unchanged_data(self):
        _, approval = self.prepare(CBR)
        self.assertEqual(self.call("rules/confirm",approval,self.owner)[0],200)
        self.tick()
        old = self.history()[0]["method"]
        with patch.object(monitor,"REVISION","changed"):
            self.tick()
            self.assertEqual(self.history()[0]["status"],"unknown")
            draft, replacement = self.prepare(CBR)
            self.assertEqual(draft["replacement"]["method"],old)
            self.assertEqual(self.call("rules/confirm",replacement,self.owner)[0],409)
            self.assertEqual(self.call("rules/confirm",dict(replacement,replace_method=True),self.owner)[0],200)
            self.tick()
            current, *former = self.history()
            self.assertEqual(current["method"]["engine_revision"],"changed")
            self.assertEqual(current["status"],"breach")
            self.assertTrue(all(x["method"]==old and x["archive_reason"]=="amended" for x in former))
            self.assertNotIn("resolved",[x["status"] for x in self.changes()])

    def test_budget_uncertain_pair_is_review_and_malformed_code_is_quality(self):
        row = dict(date=DAY,entity_id="X",line_id="private_line",year="2026",kvr="111",kosgu="211")
        source = self.load(row)["id"]
        _, approval = self.prepare("minfin:budget:operations-2026", id=source)
        self.assertEqual(self.call("rules/confirm",approval,self.owner)[0],200)
        self.tick()
        self.load(dict(row,kosgu="999"),source)
        self.tick()
        self.assertEqual(self.history()[0]["status"],"review")
        self.assertEqual(self.changes(),[])
        self.load(dict(row,kosgu="xx"),source)
        self.tick()
        self.assertEqual(self.history()[0]["status"],"unknown")
        self.assertEqual(len(self.changes()),1)
        self.assertNotIn("private_line",str(self.history()))
