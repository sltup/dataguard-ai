"""Cross-workbook reconstruction is opt-in. Test owner, project and snapshot boundaries on FastAPI."""
import json
import unittest
from unittest.mock import patch
from io import BytesIO

from openpyxl import Workbook
import test_live_monitoring as live
from dataguard import report_map as mapping
from dataguard.workspace import file_revision

URL="rules/finance-map"
DAY="2025-12-31"
CONTEXT=["entity_id","date","unit","currency","reporting_standard","version"]
BASE=["study-x",DAY,"thousands","RUB","РСБУ","close-1"]


def book(rows):
    x=Workbook()
    x.remove(x.active)
    for name,header,body in rows:
        t=x.create_sheet(name)
        t.append(header)
        for row in body:t.append(row)
    data=BytesIO()
    x.save(data)
    return data.getvalue()


def source(profile,index=0):
    return {"id":profile["id"],"table":profile["sheets"][index]["table"]}


class ReportAccess(unittest.TestCase):
    setUp=live.LiveMonitoringTest.setUp
    call=live.LiveMonitoringTest.call
    signup=live.LiveMonitoringTest.signup

    def test_synthetic_discovery_book_can_be_reproduced_with_different_sources_and_no_autostart(self):
        import base64
        url="rules/finance-map-example"
        self.assertEqual(self.call(url)[0],401)
        status,_,data=self.call(url,cookie=self.owner)
        self.assertEqual(status,200)
        self.assertTrue(data["synthetic"])
        self.assertEqual(list(data["sheets"]),["Отчёт","Продажи","Прочие"])
        self.assertFalse(self.call("connections",cookie=self.owner)[2])
        content=base64.b64decode(data["xlsx"],validate=True)
        profile=self.server.state.import_excel(1,"example.xlsx",content)
        request=dict(standard="rsbu",day=data["day"],organization="commercial",
                     sources=[source(profile,i) for i in range(3)])
        status,_,body=self.call(URL,request,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(body["coverage"]["joined"],120)
        offset=next(v for v in body["insights"] if v["kind"]=="offset")
        self.assertEqual(offset["observations"],1)
        self.assertGreaterEqual(len(offset["sources"]),3)
        learned=next(v for v in body["insights"] if v["kind"]=="discovered" and v["target"]=="s1:Комиссия")
        self.assertEqual(learned["models"][0]["family"],"discounted")
        self.assertGreaterEqual(learned["validation"],16)
        self.assertEqual(learned["exceptions"],1)
        self.assertFalse(learned["automatic"])
        self.assertFalse(self.call("rules",cookie=self.owner)[2])
        self.assertEqual(body["coverage"]["different"],2)
        query={**request,"include_rows":True,"limit":1,"as_of":body["as_of"],"snapshot":body["snapshot"]}
        status,_,detail=self.call(URL,query,self.owner)
        self.assertEqual(status,200)
        self.assertEqual(detail["rows"][0]["evidence"][offset["id"]]["cancelled"],"40")
        proof=detail["rows"][0]["evidence"][learned["id"]]
        self.assertEqual(proof["alternatives"][0]["residual"],"7")
        self.assertFalse(proof["alternatives"][0]["matches"])
        self.assertIn(proof["cohort"],{"fit","holdout"})
        self.assertNotIn("alternatives",learned)
        self.assertNotIn("demo-001",json.dumps(body))
        self.assertEqual(detail["next_offset"],1)

    def test_allowed_field_catalog_never_reads_an_owners_headers_and_bounds_projection(self):
        url="rules/finance-map-fields"
        self.assertEqual(self.call(url)[0],401)
        self.prepare()
        status,_,data=self.call(url,cookie=self.owner)
        self.assertEqual(status,200)
        self.assertIn("entity_id",data["fields"])
        self.assertIn("valid_from",data["fields"])
        self.assertIn("recorded_at",data["fields"])
        self.assertIn("r2110",data["fields"])
        self.assertIn("nrv",data["fields"])
        self.assertNotIn("sensitive-test-only",str(data))
        self.assertNotIn("sales.xlsx",str(data))
        self.assertNotIn("details",data["fields"])
        self.assertEqual(self.call(url,cookie=self.other)[2],data)

    def prepare(self):
        state=self.server.state
        self.left_bytes=book([("Результат",CONTEXT+["r2300","r2200","r2100","r2210","r2220"],
                               [BASE+[83,70,160,-15,-35],BASE[:4]+["МСФО РФ","close-1",9,10,11,0,0]]),
                             ("Прочие",CONTEXT+["code","amount"],
                              [BASE+[k,v] for k,v in zip(["2310","2320","2330","2340","2350"],[4,1,-7,35,-20])])])
        data=book([("Sales",CONTEXT+["Продажи","r2120","details"],[BASE+[340,-220,"sensitive-test-only"]])])
        self.left=state.import_excel(1,"reports.xlsx",self.left_bytes,project="Проект А")
        self.right=state.import_excel(1,"sales.xlsx",data,project="Проект А")
        self.inputs=[source(self.left),source(self.left,1),dict(source(self.right),aliases={"Продажи":"r2110"})]
        return dict(sources=self.inputs,standard="rsbu",day=DAY,organization="commercial")

    def test_scoped_insight_is_private_by_default_and_rows_are_returned_only_to_the_owner(self):
        query=self.prepare()
        self.assertEqual(self.call(URL,query)[0],401)
        self.assertEqual(self.call(URL,query,self.other)[0],404)
        code,_,data=self.call(URL,query,self.owner)
        self.assertEqual(code,200,data.get("error"))
        self.assertEqual(data["coverage"]["joined"],1)
        self.assertEqual(data["rows"],[])
        self.assertEqual(data["sources"][0]["other_standard"],1)
        self.assertEqual(data["insights"][0]["kind"],"offset")
        self.assertEqual(data["insights"][0]["sources"],[1,2,3])
        self.assertEqual(data["insights"][0]["levels"],3)
        for value in ("sensitive-test-only","study-x","sales.xlsx","close-1","_sandbox"):
            self.assertNotIn(value,json.dumps(data))
        detailed={**query,"include_rows":True,"limit":1}
        status,_,body=self.call(URL,detailed,self.owner)
        self.assertEqual(status,200)
        row=body["rows"][0]
        self.assertEqual(row["dimensions"]["entity_id"],"study-x")
        self.assertEqual(row["values"]["s3:details"],"sensitive-test-only")
        self.assertEqual(row["origins"]["r2110"],3)
        proof=row["evidence"][body["insights"][0]["id"]]
        self.assertEqual(proof["cancelled"],"40")
        self.assertEqual(self.call(URL,detailed,self.other)[0],404)
        self.assertFalse(self.call("rules",cookie=self.owner)[2])
        self.assertFalse(self.call("monitor/incidents",cookie=self.owner)[2])
        with self.server.state.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM custom_rules").fetchone()[0],0)

    def test_unknown_projects_sql_fragments_hidden_sheets_and_malformed_requests_fail_closed(self):
        q=self.prepare()
        other=self.server.state.import_excel(1,"other.xlsx",self.left_bytes,project="Б")
        for extra in [dict(sources=[]),dict(sources=self.inputs*3),dict(sources=[*self.inputs,source(other)]),
                      dict(sources=[self.inputs[0]]*2),dict(sources=[dict(self.inputs[0],table="Sales")]),
                      dict(sources=[dict(self.inputs[0],table='wrong"; SELECT secret')]),
                      dict(sources=[dict(self.inputs[0],aliases={"r2300":"date"})]),
                      dict(sources=[dict(self.inputs[0],aliases={"no-value":"unsafe-request"})]),
                      dict(standard="iasb"),dict(day="private"),dict(offset=-1),dict(limit=26),
                      dict(include_rows=1),dict(organization="university"),dict(url="https://invalid")]:
            with self.subTest(key=next(iter(extra))):
                code,_,error=self.call(URL,{**q,**extra},self.owner)
                self.assertEqual(code,400)
                self.assertNotIn("sensitive-test-only",str(error))
                self.assertNotIn("unsafe-request",str(error))
        state=self.server.state
        alien=state.import_excel(2,"alien.xlsx",self.left_bytes,project="Проект А")
        self.assertEqual(self.call(URL,{**q,"sources":[q["sources"][0],source(alien)]},self.owner)[0],404)
        remote=state.add_connection(1,dict(engine="greenplum",host="invalid",port=5432,project="Проект А",label="test",
                                           database="demo",schema="study"))
        with patch("dataguard.rule_api.source_cursor",side_effect=AssertionError("network not allowed")):
            self.assertEqual(self.call(URL,{**q,"sources":[dict(id=remote["id"],table="source")]},self.owner)[0],400)

    def test_revocation_or_change_in_any_input_forbids_disclosure_of_the_entire_map(self):
        q=dict(self.prepare(),include_rows=True)
        state=self.server.state
        build=mapping.combine
        def replace(*args,**kwargs):
            result=build(*args,**kwargs)
            p=state.connection(1,self.left["id"])
            state.import_excel(1,"new.xlsx",self.left_bytes,replace=f'{p["id"]}:{file_revision(p)}')
            return result
        with patch.object(mapping,"combine",side_effect=replace):
            code,_,body=self.call(URL,q,self.owner)
        self.assertEqual(code,409)
        self.assertNotIn("rows",body)
        def revoke(*args,**kwargs):
            result=build(*args,**kwargs)
            state.logout(self.owner.split("=",1)[1])
            return result
        with patch.object(mapping,"combine",side_effect=revoke):
            code,_,body=self.call(URL,q,self.owner)
        self.assertIn(code,(401,403))
        self.assertNotIn("rows",body)
        self.assertNotIn("sensitive-test-only",str(body))

    def test_load_is_bounded_and_shared_with_the_existing_coordinator(self):
        q=self.prepare()
        right=self.server.state.connection(1,self.right["id"])
        with self.server.jobs.monitor_slot(1,right,right["id"]) as ok:
            self.assertTrue(ok)
            self.assertEqual(self.call(URL,q,self.owner)[0],409)
        with patch.object(mapping,"MAX_CELLS",20):
            self.assertEqual(self.call(URL,q,self.owner)[0],400)
        real=mapping.combine
        reservations=[]
        def capture(*args,**kwargs):
            reservations.extend(self.server.jobs.active_scopes)
            return real(*args,**kwargs)
        with patch.object(mapping,"combine",side_effect=capture):
            self.assertEqual(self.call(URL,q,self.owner)[0],200)
        self.assertCountEqual(reservations,[("owner",1),("source",self.left["id"]),("source",right["id"])])
        self.assertFalse(self.server.jobs.active_scopes)

    def test_pagination_requires_same_snapshot_and_never_switches_a_source_under_the_owner(self):
        q={**self.prepare(),"as_of":"2026-03-01T10:00:00+03:00"}
        first=self.call(URL,q,self.owner)[2]
        self.assertEqual(first["as_of"],"2026-03-01T07:00:00+00:00")
        self.assertRegex(first["snapshot"],"^[a-f0-9]{64}$")
        detailed=dict(q,include_rows=True,snapshot=first["snapshot"])
        self.assertEqual(self.call(URL,detailed,self.owner)[0],200)
        for change in (dict(standard="ifrs_ru"),dict(day="2026-12-31"),
                       dict(as_of="2026-03-01T11:00:00+03:00"),dict(sources=list(reversed(self.inputs)))):
            self.assertEqual(self.call(URL,{**detailed,**change},self.owner)[0],409)
        self.assertEqual(self.call(URL,dict(q,include_rows=True,offset=1),self.owner)[0],400)
        state=self.server.state
        p=state.connection(1,self.left["id"])
        state.import_excel(1,"new.xlsx",self.left_bytes,replace=f'{p["id"]}:{file_revision(p)}')
        status,_,data=self.call(URL,detailed,self.owner)
        self.assertEqual(status,409)
        self.assertNotIn("sensitive-test-only",str(data))
        self.assertNotEqual(first["snapshot"],self.call(URL,q,self.owner)[2]["snapshot"])

    def test_one_file_can_have_more_than_64_fields_and_exact_values_in_owned_view(self):
        names=[f"x{i}" for i in range(900)]+["r2100","r2110","r2120"]
        body=[BASE+[str(i) for i in range(900)]+["234.000001","630.000002","-396.000001"]]
        ref=self.server.state.import_excel(1,"wide.xlsx",book([("Wide",CONTEXT+names,body)]))
        q=dict(sources=[source(ref)],day=DAY,standard="rsbu",organization="commercial",include_rows=True)
        code,_,response=self.call(URL,q,self.owner)
        self.assertEqual(code,200)
        self.assertEqual(len(response["metrics"]),903)
        self.assertEqual(response["rows"][0]["values"]["s1:x899"],"899")
        self.assertEqual(response["coverage"]["within"],1)
        self.assertTrue(response["skipped"])
        self.assertNotIn("token",response)
