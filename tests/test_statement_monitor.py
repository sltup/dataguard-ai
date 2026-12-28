"""Edition, linkage, monitoring, evidence and isolation of the statement comparison UI."""
import json
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from dataguard import statement_links as spec


def wide(subject="private-X",day="2025-12-31",**fields):
    return dict(entity_id=subject,date=day,unit="thousands",**fields)


def narrow(row):
    fields={k:v for k,v in row.items() if not k.startswith("r")}
    return [dict(fields,code=k[1:],amount=v) for k,v in row.items() if k.startswith("r")]


class Compare(unittest.TestCase):
    def setUp(self):
        from dataguard import statement_monitor
        self.module=statement_monitor

    def compare(self,rows,key="cash.composition",*,org="commercial",day="2025-12-31",baseline=None):
        data=self.module.evaluate(rows,org,key,day,baseline=baseline)
        self.assertNotIn("private-",str(data))
        return data

    def test_examples_all_appear_with_realistic_full_reports_and_in_both_shapes(self):
        cases=self.module.catalog()
        self.assertEqual(len(cases),len(spec.LINKS))
        for card in cases:
            key=card["key"]
            rows=card["example"]
            org=card["organization"]
            with self.subTest(key=key):
                self.assertEqual(card["title"],spec.LINKS[key].title)
                self.assertIn("unit",rows[0])
                self.assertEqual(self.compare(rows,key,org=org,day=rows[0]["date"])["status"],"pass")
                flat=[r for row in rows for r in narrow(row)]
                self.assertEqual(self.compare(flat,key,org=org,day=rows[0]["date"])["status"],"pass")
                left="r"+spec.LINKS[key].left
                rows[0][left]+=2
                self.assertEqual(self.compare(rows,key,org=org,day=rows[0]["date"])["differences"],1)
                if key.startswith("funds."):
                    self.assertEqual(org,"nonprofit")

    def test_provider_adjustments_and_old_equity_meanings_do_not_certify_regulatory_signals(self):
        equity=wide(r3200=960,r3210=45,r3220=-15,r3201=960)
        for flag in (1,"1",None,"",0,"0"):
            result=self.compare([dict(equity,totals_adjustment=flag)],"equity.restated")
            self.assertEqual(result["status"],"unknown")
            self.assertEqual(result["breaches"],0)
            self.assertIn("3210",result["detail"])
            self.assertIn("3220",result["detail"])
        self.assertEqual(self.compare([equity],"equity.restated")["status"],"breach")
        for flag in (1,True,"1",None,"unknown"):
            result=self.compare([wide(r1250=120,r4500=121,totals_adjustment=flag)])
            self.assertTrue(result["incomplete"])
            self.assertNotIn("округлен",result["detail"])
        self.assertEqual(self.compare([wide(r1250=120,r4500=120,totals_adjustment=0)])["status"],"pass")

    def test_exact_unit_is_a_distinct_signal_and_offsets_never_cancel_between_organizations(self):
        items=[wide(r1250=112,r4500=111),wide("private-B",r1250=100,r4500=101),
               wide("private-C",r1250=104,r4500=100),wide("private-D",r1250=0,r4500=0)]
        result=self.compare(items)
        self.assertEqual(result["status"],"breach")
        self.assertEqual((result["rounding"],result["differences"],result["breaches"]),(2,1,3))
        self.assertEqual(result["checks"][0]["passed"],1)
        self.assertEqual(result["checks"][0]["zero"],1)
        self.assertIn("округлен",result["detail"].lower())
        updated=[dict(row,r1250=row["r4500"]) for row in items]
        self.assertEqual(self.compare(updated,baseline=result["baseline"])["status"],"pass")
        self.assertTrue(self.compare(updated[:-1],baseline=result["baseline"])["incomplete"])
        self.assertTrue(self.compare([dict(row,unit="rubles") for row in updated],baseline=result["baseline"])["incomplete"])

    def test_no_invented_matches_between_versions_dates_currency_scope_or_layouts(self):
        ok=wide(r4500=200,r1250=200)
        a,b=narrow(ok)
        for items in ([ok,ok],[dict(ok,unit="")],[dict(ok,currency=None)],
                      [dict(ok,entity_id=None)],[dict(ok,entity_id=True)],
                      [dict(ok,date="2025-12-32")],[dict(ok,simplified=1)],[dict(ok,imputed=True)],
                      [dict(ok,code="1250",amount=200)],[dict(ok,line_1250=200)],
                      [a,a,b],[dict(a,version="q"),dict(b,version="r")],
                      [dict(a,currency="RUB"),dict(b,currency="EUR")],
                      [dict(a,perimeter="q"),dict(b,perimeter="r")],
                      [dict(a,form="balance"),dict(b,form="flow")],
                      [dict(a,entity_id="private-B"),b],[dict(a,amount=None),b],
                      [dict(a,amount="inf"),b],[dict(ok,column="branch")]):
            with self.subTest(index=len(items)):
                data=self.compare(items)
                self.assertEqual(data["status"],"unknown")
                self.assertEqual(data["breaches"],0)
                self.assertTrue(data["incomplete"])
        self.assertEqual(self.compare([dict(a,form="flow"),dict(b,form="balance")])["status"],"pass")

    def test_previous_is_strictly_adjacent_and_one_measurement_per_comparable_scope(self):
        current=wide(r4450=100,version="current")
        prior=wide(day="2024-12-31",r4500=100,version="filed")
        key="cash.continuity"
        data=self.compare([current,prior],key)
        self.assertEqual(data["status"],"pass")
        self.assertEqual(self.compare([current,dict(prior,r4500=99)],key,baseline=data["baseline"])["rounding"],1)
        for change in (dict(day="2023-12-31"),dict(day="2024-12-30"),dict(subject="private-Y"),
                       dict(unit="rubles"),dict(perimeter="other"),dict(currency="EUR")):
            item=prior.copy()
            item.update({{"day":"date","subject":"entity_id"}.get(k,k):v for k,v in change.items()})
            answer=self.compare([current,item],key)
            self.assertTrue(answer["incomplete"])
            self.assertEqual(answer["breaches"],0)
        self.assertTrue(self.compare([current,prior,prior],key)["incomplete"])

    def test_unavailable_edition_and_organization_never_select_a_new_case_implicitly(self):
        for key,day,organization in [
                ("profit.signed","2024-12-31","commercial"),("profit.increase","2025-12-31","commercial"),
                ("funds.movement","2025-12-31","commercial"),("equity.composition","2025-12-31","nonprofit"),
                ("cash.composition","2025-12-31","budget"),("cash.movement","2025-06-30","commercial"),
                ("unknown","2025-12-31","commercial")]:
            with self.assertRaises(ValueError):
                self.compare([],key,org=organization,day=day)


class Monitoring(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def ready(self):
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:
            thread.join()
        self.server.monitor_worker.join()
        self.header=b"entity_id;date;unit;r1250;r4500\n"
        self.body=b"private-X;2025-12-31;thousands;100;101\nprivate-Y;2025-12-31;thousands;210;201\n"
        book=self.server.state.import_excel(1,"cash.csv",self.header+self.body)
        self.source=dict(id=book["id"],table=book["sheets"][0]["table"],organization="commercial",
                         day="2025-12-31",form="links",link="cash.composition")

    def test_only_confirmed_links_trigger_independent_incidents_no_cross_account_or_partial_resolution(self):
        from dataguard.workspace import file_revision
        self.ready()
        self.assertEqual(self.call("rules/statement-links")[0],401)
        catalog=self.call("rules/statement-links",cookie=self.owner)[2]
        self.assertEqual({i["key"] for i in catalog},set(spec.LINKS))
        self.assertEqual(self.call("rules/finance",self.source,self.other)[0],404)
        for bad in (dict(link="private-X"),dict(organization="nonprofit"),dict(form="balance"),
                    dict(link=None),dict(fields={"unknown":"private-X"})):
            reply=self.call("rules/finance",{**self.source,**bad},self.owner)
            self.assertEqual(reply[0],400)
            self.assertNotIn("private-X",str(reply))
        status,_,draft=self.call("rules/finance",self.source,self.owner)
        self.assertEqual(status,200)
        self.assertTrue(draft["token"])
        self.assertEqual(draft["reference"],spec.CASH_NOTE)
        self.assertEqual(draft["result"]["rounding"],1)
        self.assertNotIn("private-X",str(draft))
        incidents=lambda:self.call("monitor/incidents",cookie=self.owner)[2]
        self.server.rule_worker.check_due()
        self.assertEqual(incidents(),[])
        approve=dict(token=draft["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
        self.assertEqual(self.call("rules/confirm",approve,self.other)[0],404)
        self.assertEqual(self.call("rules/confirm",approve,self.owner)[0],200)
        self.server.rule_worker.check_due()
        events=incidents()
        self.assertEqual({e["code"].split(":")[0] for e in events},{"report_rounding","report_difference"})
        for event in events:
            detail=self.call("monitor/incidents/"+str(event["id"]),cookie=self.owner)[2]
            self.assertNotIn("private-",str(detail))
            self.assertEqual(detail["status"],"opened")
        self.assertEqual(self.call("monitor/incidents",cookie=self.other)[2],[])
        def tick(body=None):
            state=self.server.state
            key=self.source["id"]
            if body is not None:
                state.import_excel(1,"cash.csv",self.header+body,replace=f"{key}:{file_revision(state.connection(1,key))}")
            with state.transaction() as db:
                db.execute("UPDATE custom_rules SET next_at=0")
            self.server.rule_worker.check_due()
        with patch("dataguard.statement_monitor.evaluate",side_effect=AssertionError):
            tick()
        self.assertEqual(len(incidents()),2)
        tick(self.body.replace(b";100;",b";101;").replace(b";210;",b";;"))
        self.assertFalse([e for e in incidents() if e["status"]=="resolved"])
        self.assertEqual(len(incidents()),3)
        tick(self.body.replace(b";210;",b";201;"))
        self.assertEqual({e["code"].split(":")[0] for e in incidents() if e["status"]=="resolved"},
                         {"rule_unavailable","report_difference"})
        tick(self.body.replace(b";210;",b";201;").replace(b";100;",b";101;"))
        self.assertEqual(len(incidents()),6)
        self.assertEqual(sum(e["status"]=="resolved" for e in incidents()),3)

    def test_access_revocation_while_computing_discards_preview_and_any_draft(self):
        self.ready()
        with patch.object(self.server.state,"user",side_effect=[(1,"owner"),None]):
            denied=self.call("rules/finance",self.source,self.owner)
        self.assertIn(denied[0],(401,403))
        self.assertNotIn("rounding",str(denied))
        with self.server.state.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM custom_rules").fetchone()[0],0)
