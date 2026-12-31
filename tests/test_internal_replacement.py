"""A replacement forecast never acknowledges an incident or commits an upload."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from dataguard import internal_calculations as ic, internal_examples as demo, workspace, file_preview
from dataguard.excel_source import EXCEL_MIME
from test_agent_rag import AgentRagTest as _Fixture


class Replacement(unittest.TestCase):
    setUp=_Fixture.setUp
    account=_Fixture.account
    upload=_Fixture.upload

    def prepare(self,case,confirmed=True):
        self.server.monitor_stop.set()
        for thread in self.server.rule_worker.threads:thread.join()
        self.server.monitor_worker.join()
        book=self.upload(demo.workbook(case,"fault"),label="private-identity.xlsx")
        self.request=dict(id=book["id"],case=case,day=demo.day_for(case),table=ic.SOURCES[case][-1])
        self.headers={"Content-Type":EXCEL_MIME,"X-DataGuard-Filename":"do-not-log.xlsx",
                      "X-DataGuard-Replace":f'{book["id"]}:{book["revision"]}'}
        draft=self.client.post("/api/rules/internal",json=self.request).json()
        if confirmed:
            consent=dict(token=draft["token"],boundary_ok=True,interval_seconds=60,confirmed=True)
            self.assertEqual(self.client.post("/api/rules/confirm",json=consent).status_code,200)
            self.server.rule_worker.check_due()
        return book

    def preview(self,case,version,client=None):
        return (client or self.client).post("/api/excel/preview",headers=self.headers,
                                            content=demo.workbook(case,version))

    def test_trial_rebuilds_are_private_do_not_resolve_and_distinguish_incomplete_from_clean(self):
        for case in ic.SOURCES:
            with self.subTest(case=case):
                book=self.prepare(case)
                before=self.client.get("/api/monitor/incidents").json()
                checks=self.client.get("/api/rules/history").json()
                for version,status in [("fault","breach"),("partial","unknown"),("normal","pass")]:
                    trial=self.preview(case,version)
                    self.assertEqual(trial.status_code,200)
                    predictions=trial.json()["internal"]
                    self.assertEqual(len(predictions),1)
                    forecast=predictions[0]
                    self.assertEqual((forecast["case"],forecast["day"]),(case,self.request["day"]))
                    self.assertEqual(forecast["status"],status)
                    self.assertEqual(forecast["incomplete"],version=="partial")
                    self.assertEqual(forecast["differences"],(2 if case=="margin" else 1) if version=="fault" else 0)
                    self.assertNotIn("rows",forecast)
                    for text in ["M-01","F-01","allowance_open","T-01","OV-01","90000000.00","3200.00","3650000",
                                 "private-identity","do-not-log","_sandbox","token","baseline"]:
                        self.assertNotIn(text,trial.text)
                    self.assertEqual(self.client.get("/api/monitor/incidents").json(),before)
                    self.assertEqual(self.client.get("/api/rules/history").json(),checks)
                    self.assertEqual(len(self.server.state.connection(1,book["id"])["versions"]),1)

    def test_drafts_do_not_request_rebuild_and_foreign_preview_cannot_invoke_calculation(self):
        self.prepare("credit",False)
        other=self.account("other_account")
        with patch.object(ic,"run",wraps=ic.run) as called:
            self.assertNotIn("internal",self.preview("credit","normal").json())
            self.assertEqual(self.preview("credit","normal",other).status_code,404)
            called.assert_not_called()

    def test_revoke_session_or_source_during_preview_discards_all_results_and_scratch_databases(self):
        self.prepare("credit")
        state=self.server.state
        original=file_preview.compare_files
        def drop(*args):
            result=original(*args)
            state.logout(self.client.cookies[workspace.SESSION_COOKIE])
            return result
        with patch.object(file_preview,"compare_files",side_effect=drop):
            response=self.preview("credit","normal")
        self.assertIn(response.status_code,(401,403))
        self.assertNotIn("sheets",response.text)
        self.assertEqual(len(list(state.path.parent.rglob("*.duckdb"))),1)

    def test_remove_connection_during_preview_does_not_publish_cached_comparison(self):
        book=self.prepare("credit")
        state=self.server.state
        original=file_preview.compare_files
        def remove(*args):
            result=original(*args)
            state.connection(1,book["id"],remove=True)
            return result
        with patch.object(file_preview,"compare_files",side_effect=remove):
            response=self.preview("credit","normal")
        self.assertIn(response.status_code,(404,409))
        self.assertNotIn("sheets",response.text)
        self.assertEqual(len(list(state.path.parent.rglob("*.duckdb"))),0)

    def test_revocation_before_write_keeps_previous_file_and_omits_private_names_in_audit(self):
        book=self.prepare("margin")
        state=self.server.state
        original=workspace.import_workbook
        def logout(*args):
            result=original(*args)
            state.logout(self.client.cookies[workspace.SESSION_COOKIE])
            return result
        with patch.object(workspace,"import_workbook",side_effect=logout):
            response=self.client.post("/api/excel",headers=self.headers,content=demo.workbook("margin","normal"))
        self.assertIn(response.status_code,(401,403))
        self.assertNotIn("sheets",response.text)
        profile=state.connection(1,book["id"])
        self.assertEqual(workspace.file_revision(profile),book["revision"])
        self.assertTrue(Path(profile["_sandbox_path"]).is_file())
        self.assertEqual(len(list(state.path.parent.rglob("*.duckdb"))),1)
        with state.transaction() as db:
            audit=json.dumps(db.execute("SELECT * FROM workspace_audit").fetchall())
        self.assertNotIn("private-identity",audit)
        self.assertNotIn("do-not-log",audit)

    def test_import_history_uses_file_type_and_connection_number_instead_of_filename(self):
        book=self.prepare("credit")
        self.assertEqual(self.client.post("/api/excel",headers=self.headers,content=b"invalid").status_code,400)
        self.server.state.connection(1,book["id"],remove=True)
        events=self.client.get("/api/import-log").json()
        self.assertEqual([x["status"] for x in events],["removed","rejected","imported"])
        self.assertEqual(events[0]["resource"],f'XLSX №{book["id"]}')
        self.assertNotIn("private-identity",str(events))
        self.assertNotIn("do-not-log",str(events))

    def test_failed_or_revised_calculation_does_not_publish_a_false_recovery(self):
        self.prepare("credit")
        with patch.object(ic,"run",side_effect=ValueError("private-message")):
            trial=self.preview("credit","normal")
        self.assertEqual(trial.status_code,200)
        self.assertNotIn("private-message",trial.text)
        self.assertEqual(trial.json()["internal"][0]["status"],"unknown")
        self.assertTrue(trial.json()["internal"][0]["incomplete"])
        original=ic.run
        def pause(*args,**kwargs):
            with self.server.state.transaction() as con:
                con.execute("UPDATE custom_rules SET enabled=0")
            return original(*args,**kwargs)
        with patch.object(ic,"run",side_effect=pause):
            response=self.preview("credit","normal")
        self.assertEqual(response.status_code,409)
        self.assertNotIn("sheets",response.text)

del _Fixture
