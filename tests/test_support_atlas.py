"""An operator can navigate the built-in graph and synthetic cases without opening a client's workspace."""
import json
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from dataguard import rule_graph, support

URL="support/atlas"
RUN="support/atlas/probe"
KEY="cbr:basic:Н1.0"


class AtlasApi(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def grant(self):
        with self.server.state.transaction() as db:
            db.execute("INSERT INTO support_staff VALUES(2)")

    def test_every_example_executes_under_the_displayed_revision_with_a_single_changed_cell(self):
        from dataguard.support_atlas import atlas, probe
        book=atlas()
        total=0
        for key,rule in book["rules"].items():
            for sample in rule["examples"]:
                with self.subTest(key=key,number=sample["number"]):
                    result=probe(key,sample["number"])
                    self.assertEqual(result["day"],sample["day"])
                    self.assertEqual(result["before"]["status"],"within")
                    self.assertEqual(result["after"]["status"],result["expected"])
                    self.assertEqual(result["after"]["revision"],rule["revision"])
                    self.assertEqual(sum(r["before"]!=r["after"] for r in result["columns"]),1)
                    total+=1
        self.assertEqual(total,222)

    def test_staff_only_even_after_owner_delegates_workspace_and_no_per_customer_graph_data(self):
        self.server.state.import_excel(1,"private-owner.csv",
            b"date,client_id,confidential_field\n2026-03-31,private-test,5\n")
        self.server.state.import_excel(2,"private-operator.csv",b"date,client_id\n2026-03-31,secret-operator\n")
        self.assertEqual(self.call(URL)[0],401)
        self.assertEqual(self.call(URL,cookie=self.owner)[0],403)
        self.assertEqual(self.call(URL,cookie=self.other)[0],403)
        self.grant()
        status,headers,data=self.call(URL,cookie=self.other)
        self.assertEqual(status,200)
        self.assertEqual({k.lower():v for k,v in headers.items()}["cache-control"],"no-store")
        self.assertEqual(set(data["rules"]),set(rule_graph.catalog()))
        self.assertEqual(set(data["properties"]),{s["property_id"] for s in rule_graph.catalog().values()})
        self.assertEqual(sum(len(s["examples"]) for s in data["rules"].values()),222)
        self.assertEqual({s["authority"] for s in data["rules"].values()},{"fns","cbr","minfin","basel"})
        encoded=json.dumps(data,ensure_ascii=False)
        for t in ["private-owner","private-operator","secret-operator","private-test","confidential_field",
                  "connection_id","token_hash","sandbox","custom_rules"]:
            self.assertNotIn(t,encoded)
        self.assertEqual(len(data["properties"]),72)
        self.assertEqual(data["rules"][KEY]["period_kind"],"configuration")
        self.assertEqual(data["rules"][KEY]["signals"],"regulatory_threshold")
        for key,s in data["rules"].items():
            self.assertEqual(s["revision"],rule_graph.catalog()[key]["revision"])
            self.assertIn(s["property_id"],data["properties"])
            self.assertIn("completeness",s["checks"])
            self.assertTrue(s["fields"] and s["mapping"] and s["examples"])
            self.assertTrue(s["url"].startswith("https://"))
            for thumb in s["examples"]:
                self.assertNotIn("normal",thumb)
            if s["authority"]=="basel":
                self.assertEqual(s["signals"],"benchmark")

    def test_slice_matches_existing_engine_including_calendar_gaps_and_exclusive_end(self):
        self.grant()
        all_rules=rule_graph.catalog()
        for day in ("2024-12-31","2025-12-31","2026-01-02","2026-03-31","2026-12-18","2026-12-19","2099-12-31"):
            with self.subTest(day=day):
                status,_,doc=self.call(URL+"?day="+day,cookie=self.other)
                self.assertEqual(status,200)
                eligible={n["id"] for n in rule_graph.graph(day=day)["nodes"]} & set(all_rules)
                self.assertEqual(set(doc["rules"]),eligible)
                self.assertEqual({all_rules[k]["property_id"] for k in eligible},set(doc["properties"]))
                for row in doc["rules"].values():
                    self.assertTrue(set(row["before"]+row["after"])<=eligible)
                if day=="2026-12-19":
                    self.assertNotIn(KEY,doc["rules"])
        self.assertEqual(self.call(URL+"?day=private-invalid",cookie=self.other)[0],400)

    def test_formula_paths_are_directed_and_scoped_never_derive_from_an_example_or_same_named_metric(self):
        self.grant()
        status,_,doc=self.call(URL,cookie=self.other)
        self.assertEqual(status,200)
        r=doc["rules"]
        profit={v["fields"][0]:k for k,v in r.items() if v["scope"]=="profits"}
        self.assertEqual(r[profit["2100"]]["after"],[profit["2200"]])
        self.assertEqual(r[profit["2200"]]["before"],[profit["2100"]])
        self.assertEqual(set(r[profit["2400"]]["before"]),{profit["2300"],profit["2410"]})
        balance=next(k for k,v in r.items() if v["property_id"]=="balance.identity")
        self.assertEqual({r[k]["fields"][0] for k in r[balance]["before"]},{"1600","1700"})
        self.assertFalse(r[balance]["after"])
        self.assertNotIn("1600",doc["properties"]["balance.identity"]["statement"])
        for k,v in r.items():
            for child in v["after"]:
                self.assertNotEqual(child,k)
                self.assertEqual(v["scope"],r[child]["scope"])
                self.assertEqual(v["authority"],r[child]["authority"])
                self.assertEqual(v.get("standard"),r[child].get("standard"))
                self.assertIn(k,r[child]["before"])
            if v["kind"]!="formula":
                self.assertEqual(v["before"]+v["after"],[])

    def test_revocation_while_rendering_graph_or_running_case_discards_output(self):
        self.grant()
        from dataguard import support_atlas
        def revoke(*args,**kwargs):
            with self.server.state.transaction() as db:
                db.execute("DELETE FROM support_staff")
            return {"labels":["private-test"]}
        for endpoint,payload,target in [(URL,None,"atlas"),(RUN,dict(key=KEY,number="41.01",revision=rule_graph.catalog()[KEY]["revision"]),"probe")]:
            with patch.object(support_atlas,target,side_effect=revoke):
                status,_,body=self.call(endpoint,payload,self.other)
                self.assertEqual(status,403)
                self.assertNotIn("private-test",str(body))
            self.grant()

    def test_rerun_existing_example_with_expected_signal_and_refuse_arbitrary_rows_or_stale_revision(self):
        self.grant()
        status,_,data=self.call(URL,cookie=self.other)
        self.assertEqual(status,200)
        for key in [KEY]+[next(k for k,v in data["rules"].items() if v["authority"]==a) for a in ("minfin","basel","fns")]:
            spec=data["rules"][key]
            case=spec["examples"][0]
            args=dict(key=key,number=case["number"],revision=spec["revision"])
            self.assertEqual(self.call(RUN,args,self.owner)[0],403)
            status,_,result=self.call(RUN,args,self.other)
            self.assertEqual(status,200)
            self.assertTrue(result["synthetic"])
            self.assertEqual(result["before"]["status"],"within")
            self.assertEqual(result["after"]["status"],result["expected"])
            self.assertEqual(result["after"]["revision"],spec["revision"])
            self.assertEqual(sum(x["before"]!=x["after"] for x in result["columns"]),1)
            self.assertEqual(self.call(RUN,{**args,"revision":"b"*64},self.other)[0],409)
            self.assertEqual(self.call(RUN,{**args,"number":"99999"},self.other)[0],400)
            self.assertEqual(self.call(RUN,{**args,"payload":[{"x":"private-test"}]},self.other)[0],400)
        self.assertFalse(self.call("rules",cookie=self.other)[2])
        self.assertFalse(self.call("monitor/incidents",cookie=self.other)[2])

    def test_ticket_whitelist_ignores_unknown_future_fields_and_disallows_untrusted_free_text(self):
        self.grant()
        state=self.server.state
        p=state.import_excel(1,"work.csv",b"x,y\n1,2\n")
        details=dict(kind="combined",day="2025-12-31",conditions=["X1 + X2 <= порог скрыт","private-test narrative"],
                     valid_from="2025-01-01",valid_to="∞",reason="joint_conflict",
                     rules=["9999"],private_note="private-test",document="private-test")
        with state.transaction() as db:
            support.ticket(db,p["id"],["synthetic"],details)
        status,_,reply=self.call("support/tickets",cookie=self.other)
        self.assertEqual(status,200)
        row=reply["items"][0]
        self.assertNotIn("private-test",str(reply))
        self.assertNotIn("rules",row)
        self.assertEqual(row["conditions"],["X1 + X2 <= порог скрыт","Условие скрыто"])

    def test_bad_legacy_ticket_cannot_leak_values_or_break_the_rest_of_the_queue(self):
        private="private-synthetic"
        for bad in (None, [], private, {"kind":[private]}, {"conditions":[None,private], "kind":"unexpected",
                   "day":"2025-02-31", "reason":"incompatible_bounds"}):
            with self.subTest(payload=type(bad)):
                info=support._operator_view(bad)
                self.assertEqual(info["kind"],"unknown")
                self.assertNotIn(private,str(info))
                self.assertIsNone(info["day"])
                self.assertEqual(info["reason"],"review")
        for kind in ["rows","null_share"]:
            info=support._operator_view(dict(kind=kind,conditions=[">= 99999999999999","< 10",
                    ">= 50.01","<= 0.0001","<= 0.00","> 101"]))
            self.assertEqual(info["conditions"][1],"< 10")
            if kind=="null_share":
                self.assertEqual(info["conditions"][0],"Условие скрыто")
                self.assertEqual(info["conditions"][-1],"Условие скрыто")
                self.assertEqual(info["conditions"][2],">= 50.01")

    def test_bad_legacy_json_hides_only_affected_ticket_and_marks_for_review(self):
        self.grant()
        state=self.server.state
        p=state.import_excel(1,"work.csv",b"x,y\n1,2\n")
        with state.transaction() as db:
            support.ticket(db,p["id"],["damaged"],{})
            db.execute("UPDATE conflict_tickets SET payload='malformed-private-json'")
            support.ticket(db,p["id"],["intact"],dict(kind="rows",reason="incompatible_bounds",
                          conditions=[">= 12","< 10"],rules=[4,5]))
        status,_,data=self.call("support/tickets",cookie=self.other)
        self.assertEqual(status,200)
        self.assertNotIn("malformed-private-json",str(data))
        self.assertEqual({i["reason"] for i in data["items"]},{"review","incompatible_bounds"})
        status,_,personal=self.call("rules/conflicts",cookie=self.owner)
        self.assertEqual(status,200)
        self.assertEqual(len(personal["items"]),2)
        self.assertNotIn("malformed-private-json",str(personal))
        self.assertTrue(all(isinstance(t["rules"],list) for t in personal["items"]))
