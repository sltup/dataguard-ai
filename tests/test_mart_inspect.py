"""Private file diagnosis uses the real loader without publishing a sandbox dataset."""
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import quote

import test_agent_rag as rag
from test_report_workspace import book
from dataguard.excel_source import EXCEL_MIME


class FileReadiness(unittest.TestCase):
    setUp=rag.AgentRagTest.setUp
    account=rag.AgentRagTest.account

    def inspect(self, data, mime=EXCEL_MIME, name="demo.xlsx", **headers):
        return self.client.post("/api/excel/inspect",content=data,headers={
            "Content-Type":mime,"X-DataGuard-Filename":quote(name),**headers})

    def test_check_workbook_has_per_sheet_status_no_rows_no_audit_no_persistence(self):
        state=self.server.state
        x=book([("Реестр",["date","contract_id","amount"],
                 [["2026-03-01","example-private",1207.11],["2026-03-01","example-private",300]]),
                ("Справочник",["ref","team"],[["k","hidden-only"]]),
                ("Продажи",["Дата","Договор"],[["2026-03-02","b"]])])
        resp=self.inspect(x)
        self.assertEqual(resp.status_code,200)
        sheets=resp.json()["sheets"]
        self.assertEqual([s["standard"]["status"] for s in sheets],["review","missing","ready"])
        self.assertEqual(sheets[0]["standard"]["duplicates"],1)
        self.assertEqual(sheets[0]["rows"],2)
        self.assertEqual(sheets[2]["standard"]["date"],"Дата")
        self.assertTrue(resp.json()["temporary"])
        for value in ["example-private","2026-03-02","1207.11","hidden-only","demo.xlsx","sandbox"]:
            self.assertNotIn(value,resp.text)
        self.assertFalse(self.client.get("/api/connections").json())
        self.assertFalse(self.client.get("/api/import-log").json())
        self.assertFalse(list(Path(state.path).parent.rglob("*.duckdb*")))
        self.assertEqual(self.inspect(x,**{"X-DataGuard-Replace":"x"}).status_code,400)
        self.assertEqual(self.inspect(x,Origin="https://invalid").status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.inspect(x).status_code,401)

    def test_all_formats_use_same_rules_without_creating_a_connection(self):
        for kind,mime,data in [
                ("csv","text/csv",b"date,client_id\n2026-03-01,01\n"),
                ("json","application/json",b'[{"date":"2026-03-01","client_id":"01"}]'),
                ("jsonl","application/jsonl",b'{"date":"2026-03-01","client_id":"01"}\n'),
                ("ndjson","application/x-ndjson",b'{"date":"2026-03-01","client_id":"01"}\n'),
                ("xml","application/xml",b'<root><row date="2026-03-01" client_id="01"/></root>')]:
            with self.subTest(kind=kind):
                r=self.inspect(data,mime,"private-label."+kind)
                self.assertEqual(r.status_code,200)
                self.assertEqual(r.json()["sheets"][0]["standard"]["status"],"ready")
                self.assertNotIn("private-label",r.text)
        self.assertFalse(self.client.get("/api/connections").json())

    def test_unsupported_records_rejected_and_revocation_removes_temporary_file(self):
        bad=self.inspect(b'[{"private-test":[1,2]}]',"application/json","form.json")
        self.assertEqual(bad.status_code,400)
        self.assertNotIn("private-test",bad.text)
        self.assertEqual(self.inspect(b"wrong","application/pdf","wrong.pdf").status_code,415)
        from dataguard import mart_standard
        state=self.server.state
        fn=mart_standard.assess
        def revoke(*args,**kwargs):
            with state.transaction() as db:
                db.execute("DELETE FROM sessions")
            return fn(*args,**kwargs)
        with patch.object(mart_standard,"assess",side_effect=revoke):
            result=self.inspect(b"date,contract_id\n2026-03-02,private\n","text/csv","sample.csv")
        self.assertEqual(result.status_code,401)
        self.assertNotIn("contract_id",result.text)
        self.assertFalse(list(Path(state.path).parent.rglob("*.duckdb*")))
