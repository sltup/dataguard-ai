"""The preview, create and normal profile workflow run against a temporary FastAPI workspace."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_live_monitoring as live
from test_report_workspace import book
from dataguard import mart_join
from dataguard.excel_source import open_sandbox

PREVIEW="marts/preview"
CREATE="marts/create"
DEMO="marts/example"


def ref(profile,table=0):
    return {"id":profile["id"], "table":profile["sheets"][table]["table"],"revision":profile["revision"]}


def plan(sources):
    return {"sources":sources,"links":[dict(parent=0,child=1,keys=[dict(left="contract_id",right="ref")])]}


class Studio(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def prepare(self):
        state=self.server.state
        self.one=book([("Реестр",["contract_id","amount","date"],[["C-001",120,"2025-12-31"],["C-002",500,"2025-12-31"]])])
        self.two=book([("Оплаты",["ref","paid","internal"],[["C-001",12.34,"sensitive-test-only"],["C-001",9.01,"sensitive-test-only"]])])
        self.a=state.import_excel(1,"a.xlsx",self.one,project="Демонстрация")
        self.b=state.import_excel(1,"b.xlsx",self.two,project="Демонстрация")
        return plan([ref(self.a),ref(self.b)])

    def preview(self,q,details=False,**args):
        return self.call(PREVIEW,dict(plan=q,details=details,**args),self.owner)

    def publish(self,q,token,**args):
        return self.call(CREATE,dict(plan=q,snapshot=token,name="Остатки",**args),self.owner)

    def test_preview_scoped_values_and_explicit_repetition_confirmation_then_profile(self):
        q=self.prepare()
        self.assertEqual(self.call(PREVIEW,dict(plan=q))[0],401)
        self.assertEqual(self.call(PREVIEW,dict(plan=q),self.other)[0],404)
        status,headers,meta=self.preview(q)
        self.assertEqual(status,200)
        self.assertEqual({k.lower():v for k,v in headers.items()}["cache-control"],"no-store")
        self.assertEqual(meta["rows"],[])
        self.assertTrue(meta["repeats"])
        self.assertEqual(meta["row_count"],3)
        for private in ["sensitive-test-only","C-001","12.34","a.xlsx","_sandbox","500"]:
            self.assertNotIn(private,json.dumps({k:v for k,v in meta.items() if k!="snapshot"}))
        token=meta["snapshot"]
        detail=self.preview(q,True,limit=1,snapshot=token)[2]
        self.assertEqual(detail["rows"][0][-1],"sensitive-test-only")
        self.assertEqual(self.preview(q,True,offset=1,limit=1,snapshot=token)[2]["rows"][0][-2],"9.01")
        self.assertEqual(self.preview(q,True,offset=1)[0],400)
        self.assertEqual(self.publish(q,token)[0],409)
        self.assertEqual(len(self.call("connections",cookie=self.owner)[2]),2)
        status,_,profile=self.publish(q,token,acknowledge_repeats=True)
        self.assertEqual(status,201)
        self.assertTrue(profile["derived"])
        self.assertEqual(profile["project"],"Демонстрация")
        self.assertEqual(profile["sheets"][0]["rows"],3)
        self.assertFalse(any(k.startswith("_") for k in profile))
        self.assertNotIn("sensitive-test-only",json.dumps(profile))
        request=dict(id=profile["id"],table=profile["sheets"][0]["table"])
        self.assertEqual(self.call("profile",request,self.owner)[0],200)
        self.assertEqual(self.call("profile",request,self.other)[0],404)
        self.assertFalse(self.call("monitors",cookie=self.owner)[2])
        self.assertEqual(self.publish(q,token,acknowledge_repeats=True)[0],409)
        self.assertEqual(len(self.call("connections",cookie=self.owner)[2]),3)
        with self.server.state.transaction() as db:
            events=db.execute("SELECT kind,resource FROM workspace_audit WHERE kind='mart'").fetchall()
            self.assertEqual(len(events),1)
            for s in ["sensitive-test-only","C-001","Остатки","Реестр","a.xlsx"]:
                self.assertNotIn(s,str(events))

    def test_review_needs_acknowledgement_even_without_repeated_join_rows(self):
        q=self.prepare()
        q["links"][0]["aggregate"]=[dict(field="paid",op="sum")]
        # A payments key exists only for the contract with a matching payment.
        q["grain"]={"date":"date","keys":["ref"]}
        status,_,meta=self.preview(q)
        self.assertEqual(status,200)
        self.assertFalse(meta["repeats"])
        self.assertEqual(meta["standard"]["status"],"review")
        self.assertEqual(meta["standard"]["incomplete_keys"],1)
        self.assertEqual(self.publish(q,meta["snapshot"])[0],409)
        self.assertEqual(len(self.call("connections",cookie=self.owner)[2]),2)
        self.assertEqual(self.publish(q,meta["snapshot"],acknowledge_repeats=True)[0],201)

    def test_project_ownership_source_allowlist_and_strict_plan_rejected_without_reading(self):
        q=self.prepare()
        state=self.server.state
        mixed=state.import_excel(1,"c.xlsx",self.two,project="Другой")
        foreign=state.import_excel(2,"c.xlsx",self.two,project="Демонстрация")
        samples=[(dict(q,host="https://invalid"),400),
                 (plan([ref(self.a),ref(mixed)]),400),(plan([ref(self.a),ref(foreign)]),404),
                 (plan([ref(self.b)]*2),400),(plan([dict(ref(self.a),table="sensitive-test-only"),ref(self.b)]),400),
                 (plan([dict(ref(self.a),revision="0"*64),ref(self.b)]),409),
                 (dict(q,links=[dict(q["links"][0],kind="cross")]),400),
                 (dict(q,links=[dict(q["links"][0],sql="sensitive-test-only")]),400)]
        with patch.object(mart_join,"combine",side_effect=AssertionError):
            for bad,expected in samples:
                with self.subTest(expected=expected):
                    status,_,error=self.preview(bad)
                    self.assertEqual(status,expected)
                    self.assertNotIn("sensitive-test-only",str(error))
        right=state.connection(1,self.b["id"])
        with self.server.jobs.monitor_slot(1,right,right["id"]) as ok:
            self.assertTrue(ok)
            self.assertEqual(self.preview(q)[0],409)

    def test_per_session_snapshot_binds_output_revisions_aggregations_and_projection(self):
        q=self.prepare()
        q["links"][0]["aggregate"]=[dict(field="paid",op="sum")]
        q["sources"][0]["select"]=["contract_id","amount"]
        q["sources"][1]["rename"]={"paid_sum":"Поступило"}
        status,_,meta=self.preview(q,True)
        self.assertEqual(status,200)
        self.assertEqual(meta["rows"],[["C-001","120","C-001","21.35"],["C-002","500",None,None]])
        self.assertFalse(meta["repeats"])
        self.assertEqual(meta["blocked"],"standard")
        self.assertIsNone(meta["snapshot"])
        q["sources"][0]["select"].append("date")
        status,_,meta=self.preview(q)
        self.assertEqual(status,200)
        self.assertEqual(meta["standard"]["status"],"ready")
        token=meta["snapshot"]
        altered=deepcopy(q)
        altered["links"][0]["aggregate"][0]["op"]="max"
        altered["sources"][1]["rename"]={}
        self.assertEqual(self.publish(altered,token)[0],409)
        self.assertEqual(self.preview(altered,True,snapshot=token)[0],409)
        login=self.call("login",{"username":"monitor_demo","password":"test-monitor-passphrase"})[1]["Set-Cookie"].split(";",1)[0]
        self.assertEqual(self.call(CREATE,dict(plan=q,name="Итог",snapshot=token),login)[0],409)
        status,_,p=self.publish(q,token)
        self.assertEqual(status,201)
        self.assertEqual(p["sheets"][0]["headers"],["contract_id","amount","date","ref","Поступило"])
        profile=self.server.state.connection(1,p["id"])
        self.assertEqual(Path(profile["_sandbox_path"]).stat().st_mode & 0o077,0)
        db=open_sandbox(profile["_sandbox_path"],read_only=True)
        try:
            self.assertEqual(str(db.execute('SELECT max("Поступило") FROM "Остатки"').fetchone()[0]),"21.35")
        finally:
            db.close()
        self.assertEqual(self.server.state.connection(1,self.a["id"])["sheets"][0]["rows"],2)

    def test_replacement_during_preview_or_after_preview_drops_context(self):
        q=self.prepare()
        before=self.preview(q)[2]["snapshot"]
        original=mart_join.combine
        state=self.server.state
        def change(*a,**kw):
            out=original(*a,**kw)
            state.import_excel(1,"b.xlsx",self.two,replace=str(self.b["id"])+":"+self.b["revision"])
            return out
        with patch.object(mart_join,"combine",side_effect=change):
            status,_,error=self.preview(q,True)
        self.assertEqual(status,409)
        self.assertNotIn("sensitive-test-only",str(error))
        self.assertEqual(self.publish(q,before,acknowledge_repeats=True)[0],409)
        self.assertEqual(self.preview(q)[0],409)

    def test_output_limits_and_failed_write_never_leave_temporary_files_or_echo_driver_errors(self):
        q=self.prepare()
        token=self.preview(q)[2]["snapshot"]
        from dataguard import mart_api
        root=Path(self.server.state.connection(1,self.a["id"])["_sandbox_path"]).parent
        files=set(root.iterdir())
        with patch.object(mart_api,"insert_sheet",side_effect=ValueError("sensitive-test-only")):
            status,_,error=self.publish(q,token,acknowledge_repeats=True)
        self.assertEqual(status,400)
        self.assertNotIn("sensitive-test-only",str(error))
        self.assertEqual(files,set(root.iterdir()))
        with patch.object(mart_join,"MAX_INPUT_CELLS",5),patch.object(mart_api,"read_tables",side_effect=AssertionError):
            self.assertEqual(self.preview(q)[0],400)
        with patch.object(mart_join,"MAX_ROWS",2):
            status,_,result=self.preview(q,True)
            self.assertEqual(status,200)
            self.assertEqual(result["blocked"],"rows")
            self.assertIsNone(result["snapshot"])
            self.assertEqual(self.publish(q,token,acknowledge_repeats=True)[0],409)
        with patch.object(mart_join,"MAX_INPUT_BYTES",8):
            self.assertEqual(self.preview(q)[0],400)

    def test_logout_after_staging_prevents_publication_and_removes_temporary_data(self):
        q=self.prepare()
        snapshot=self.preview(q)[2]["snapshot"]
        from dataguard import mart_api
        state=self.server.state
        root=Path(state.connection(1,self.a["id"])["_sandbox_path"]).parent
        files=set(root.iterdir())
        original=mart_api.write_result
        def revoke(*args,**kwargs):
            result=original(*args,**kwargs)
            state.logout(self.owner.split("=",1)[1])
            return result
        with patch.object(mart_api,"write_result",side_effect=revoke):
            status,_,error=self.publish(q,snapshot,acknowledge_repeats=True)
        self.assertEqual(status,401)
        self.assertNotIn("sensitive-test-only",str(error))
        self.assertEqual(files,set(root.iterdir()))
        with state.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM connections").fetchone()[0],2)

    def test_missing_date_or_key_keeps_draft_available_but_no_ready_mart_until_hand_mapped(self):
        state=self.server.state
        data=book([("События",["ref","stamp","amount"],[["C-001","31.12.2025",30]]),
                   ("Каталог",["id","unit"],[["C-001","units"]])])
        p=state.import_excel(1,"dataset.xlsx",data)
        q=plan([ref(p),ref(p,1)])
        q["links"][0]["keys"]=[dict(left="ref",right="id")]
        status,_,meta=self.preview(q)
        self.assertEqual(status,200)
        self.assertEqual(meta["standard"]["status"],"missing")
        self.assertEqual(meta["blocked"],"standard")
        self.assertIsNone(meta["snapshot"])
        self.assertTrue(self.preview(q,True)[2]["rows"])
        q["grain"]={"date":"stamp","keys":["ref"]}
        status,_,ready=self.preview(q)
        self.assertEqual(status,200)
        self.assertEqual(ready["standard"]["status"],"ready")
        self.assertFalse(ready["standard"]["history"])
        status,_,created=self.publish(q,ready["snapshot"])
        self.assertEqual(status,201)
        self.assertEqual(created.get("grain"),q["grain"])
        q["grain"]["keys"]=["stamp"]
        self.assertEqual(self.preview(q)[0],400)

    def test_aggregate_orphans_and_demo_are_synthetic_and_disabled_until_preview(self):
        self.assertEqual(self.call(DEMO)[0],401)
        status,_,demo=self.call(DEMO,cookie=self.owner)
        self.assertEqual(status,200)
        self.assertTrue(demo["synthetic"])
        self.assertFalse(self.call("connections",cookie=self.owner)[2])
        p=self.server.state.import_excel(1,"join.xlsx",base64.b64decode(demo["xlsx"],validate=True))
        self.assertEqual([s["table"] for s in p["sheets"]],["Договоры","Платежи","Подразделения"])
        q=plan([ref(p,i) for i in range(3)])
        q["links"]=demo["links"]
        status,_,shown=self.preview(q,True)
        self.assertEqual(status,200)
        self.assertEqual(shown["links"][0]["cardinality"],"1:N")
        self.assertEqual(shown["links"][0]["only_right"],1)
        self.assertTrue(shown["repeats"])
        q["links"][0]["aggregate"]=[dict(field="Оплата",op="sum")]
        status,_,summed=self.preview(q,True)
        self.assertEqual(status,200)
        self.assertFalse(summed["repeats"])
        self.assertEqual(summed["row_count"],6)
        self.assertEqual(self.publish(q,summed["snapshot"])[0],201)
