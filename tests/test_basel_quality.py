"""SRP36 controls test the quality and presence of evidence, not legal conclusions."""
from decimal import Decimal
import json
import unittest

from dataguard import basel_edition, basel_examples, basel_lineage, basel_quality as dq, regulatory_monitor


class EvidenceContracts(unittest.TestCase):
    def result(self,name,**changes):
        item=dq.catalogue()[dq.PREFIX+name]
        row=dict(basel_examples.sample(item),**changes)
        return dq.evaluate(item,[row],row["date"])

    def test_examples_are_executable_and_missing_inputs_never_clear_signals(self):
        principles=set()
        for key,control in dq.catalogue().items():
            with self.subTest(key=key):
                principles.add(control["principle"])
                row=basel_examples.sample(control)
                plan=regulatory_monitor.plan(key,row["date"])
                self.assertEqual(list(row),control["fields"])
                self.assertEqual(plan["method"]["source"]["url"],basel_edition.locator(control["clause"]))
                self.assertEqual(plan["method"]["source"]["digest"],basel_edition.PDF)
                self.assertTrue(regulatory_monitor.current(plan))
                outcome=dq.evaluate(control,[row],row["date"])
                self.assertEqual(outcome["status"],"pass")
                changed=basel_examples.changed(control,row)
                broken=dq.evaluate(control,[changed],row["date"])
                self.assertEqual(broken["status"],"breach")
                self.assertEqual(broken["signals"],["regulatory_quality"])
                self.assertEqual(outcome["baseline"],broken["baseline"])
                for col in ("complete","policy_id","applicable","object_id"):
                    result=dq.evaluate(control,[dict(row,**{col:None})],row["date"])
                    self.assertTrue(result["incomplete"])
                    self.assertEqual(result["status"],"unknown")
                if control["principle"]>=12:
                    self.assertTrue(self.result(control["code"],supervisory_process=0)["incomplete"])
        self.assertEqual(principles,set(range(1,15)))

    def test_different_roles_duplicate_keys_and_invalid_inputs(self):
        self.assertEqual(self.result("distribution",delivered_roles='["risk","secret"]')["status"],"breach")
        self.assertEqual(self.result("distribution",delivered_roles="[]")["status"],"breach")
        self.assertEqual(self.result("distribution",required_roles='["risk","risk"]')["status"],"unknown")
        self.assertEqual(self.result("scope",aggregated_slices='["entity1.market","entity2.credit","entity2.credit"]')["status"],"breach")
        self.assertEqual(self.result("completeness",received_sources='["loans","deposits","ledger"]')["status"],"pass")
        self.assertEqual(self.result("completeness",received_sources='["loans","deposits","ledger","loan2"]')["status"],"breach")
        for bad in (None,"",["A"],'[""]','[null]', '[true]', '["a b"]', '[1]', "[[]]", "{}"):
            self.assertEqual(self.result("scope",material_slices=bad)["status"],"unknown")
        self.assertEqual(self.result("independent",validator_unit="risk")["status"],"breach")
        self.assertEqual(self.result("escalation",raised=5)["status"],"unknown")
        self.assertEqual(self.result("approval",board_on="2030-01-01")["status"],"unknown")

    def test_private_context_policy_controls_and_mixed_batches(self):
        a=self.result("timely",elapsed_minutes=15)
        self.assertEqual(a["status"],"pass")
        self.assertEqual(self.result("timely",elapsed_minutes=16)["status"],"breach")
        self.assertEqual(self.result("timely",elapsed_minutes=16,mode="normal")["status"],"pass")
        self.assertNotEqual(a["baseline"],self.result("timely",stress_minutes=16)["baseline"])
        self.assertNotEqual(a["baseline"],self.result("timely",policy_id="DQ.v2")["baseline"])
        self.assertEqual(self.result("reconcile",result_total="249.99")["status"],"pass")
        self.assertEqual(self.result("reconcile",result_total="249.98999")["status"],"breach")
        self.assertEqual(self.result("reconcile",approved_tolerance="-0.1")["status"],"unknown")
        item=dq.catalogue()[dq.PREFIX+"scope"]
        row=dq.sample(item,"2026-03-31")
        self.assertEqual(dq.evaluate(item,[row,row],row["date"])["status"],"unknown")
        result=dq.evaluate(item,[dq.changed(item,row),dict(row,object_id="PRIVATE_ID",applicable=0)],row["date"])
        self.assertEqual(result["status"],"breach")
        self.assertTrue(result["incomplete"])
        self.assertNotIn("PRIVATE_ID",json.dumps(result))

    def test_all_expressions_have_traceable_dispositions(self):
        rows=basel_lineage.matrix()
        self.assertEqual(len(rows),408)
        self.assertEqual(len({(r["id"],r["position"]) for r in rows}),len(rows))
        self.assertEqual({r["reason"] for r in rows if not r["keys"]},
                         {"conflicting_sources","post_transition_only","reference_only"})
        self.assertEqual(sum(r["reason"]=="conflicting_sources" for r in rows),4)
        self.assertEqual(sum(bool(r["keys"]) for r in rows),401)
        exact,related=basel_lineage.mapping()
        self.assertIn("basel:bis_mar:curvature_choice",exact["MAR21.5"])
        self.assertIn("basel:bis_srp36:distribution",exact["SRP36.62"])
        self.assertIn("basel:bis_rbc:RBC20-B00053-1",related["MAR50.9"])
        for row in rows:
            for key in row["keys"]:
                self.assertEqual(regulatory_monitor.definition(key)["authority"],"basel")
