import http.client
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dataguard.monitoring import migrate_incidents, observation_conditions, profile_table
from dataguard.workspace import State, create_server


class LiveMonitoringTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = create_server(0, Path(folder.name) / "workspace.sqlite3")
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.owner = self.signup("monitor_demo")
        self.other = self.signup("other_analyst")

    def call(self, endpoint, body=None, cookie=None):
        port = self.server.server_port
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
        if cookie:
            headers["Cookie"] = cookie
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
            connection.request("POST" if body is not None else "GET", "/api/" + endpoint,
                               json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())

    def signup(self, username):
        status, headers, _ = self.call("signup", {"username": username, "password": "test-monitor-passphrase"})
        self.assertEqual(status, 201)
        return headers["Set-Cookie"].split(";", 1)[0]

    def schema_source(self):
        import os
        root = Path(self.server.state.path).parent
        directory = root / "monitor_demo"
        directory.mkdir()
        self.source = directory / "test.sqlite3"
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript("""
                CREATE TABLE raw (product_type TEXT, outstanding_principal NUMERIC, client TEXT);
                INSERT INTO raw VALUES ('mortgage', -5, 'private-name'), ('mortgage', 4, 'private-name');
                CREATE VIEW credit AS SELECT * FROM raw;
                CREATE TABLE other (x TEXT);
            """)
        env = patch.dict(os.environ, {"DATAGUARD_SQLITE_ROOT": str(root)})
        env.start()
        self.addCleanup(env.stop)
        status, _, info = self.call("connections", {"label": "Test", "engine": "sqlite",
                                                    "database": self.source.name}, self.owner)
        self.assertEqual(status, 201)
        return {"id": info["id"]}

    def schema_post(self, part, values, status=200, cookie=None):
        code, _, data = self.call("monitor/schema/" + part, values, cookie or self.owner)
        self.assertEqual(code, status, data)
        return data

    def test_schema_review_and_apply_with_per_mart_controls(self):
        source = self.schema_source()
        catalog = self.schema_post("catalog", source)
        items = {i["table"]: i for i in catalog["items"]}
        self.assertEqual(set(items), {"credit", "raw", "other"})
        self.assertFalse(catalog["limited"])
        plans = {}
        for name, item in items.items():
            body = {**source, "table": name, "ticket": item["ticket"]}
            plan = self.schema_post("preview", body)
            self.assertNotIn("private-name", str(plan))
            plans[name] = {**body, "plan": plan["plan"], "interval_seconds": 7200, "mode": "auto"}
            if name == "other":
                self.assertEqual(plan["product"], "Тип не определён")
                self.assertEqual(plan["checks"], [])
            else:
                self.assertIn("Отрицательный основной долг", plan["checks"])
        self.assertEqual(self.call("monitors", cookie=self.owner)[2], [])
        self.schema_post("apply", plans["credit"])
        self.schema_post("apply", dict(plans["raw"], mode="basic"))
        watches = {i["table"]: i for i in self.call("monitors", cookie=self.owner)[2]}
        self.assertEqual(set(watches), {"credit", "raw"})
        self.assertEqual(watches["credit"]["interval_seconds"], 7200)
        self.assertEqual(len(watches["credit"]["issues"]), 1)
        self.assertFalse(watches["raw"]["issues"])
        for table in watches:
            self.call("profile", dict(source, table=table), self.owner)
        refreshed = {i["table"]: i for i in self.call("monitors", cookie=self.owner)[2]}
        self.assertFalse(refreshed["raw"]["issues"])
        self.assertEqual(len(refreshed["credit"]["issues"]), 1)
        self.call("monitor/settings", dict(source, table="credit", enabled=False), self.owner)
        self.schema_post("apply", plans["credit"], 409)
        updated = self.schema_post("catalog", source)
        existing = next(i["existing"] for i in updated["items"] if i["table"] == "credit")
        self.assertFalse(existing["enabled"])
        self.assertEqual(existing["interval_seconds"], 7200)
        self.assertFalse(self.call("monitors", cookie=self.other)[2])

    def test_schema_rejects_foreign_tampered_expired_changed_and_busy_requests(self):
        source = self.schema_source()
        self.schema_post("catalog", source, 404, self.other)
        item = self.schema_post("catalog", source)["items"][0]
        body = dict(source, table=item["table"], ticket=item["ticket"])
        self.schema_post("preview", body, 404, self.other)
        self.schema_post("preview", dict(body, table="raw; DROP TABLE other"), 409)
        self.schema_post("preview", dict(body, ticket="invalid"), 409)
        plan = self.schema_post("preview", body)
        apply = dict(body, plan=plan["plan"], mode="auto", interval_seconds=3600)
        self.schema_post("apply", apply, 404, self.other)
        for key, value in (("mode", "execute"), ("interval_seconds", True), ("sql", "select *")):
            self.schema_post("apply", dict(apply, **{key: value}), 400)
        self.schema_post("apply", dict(apply, plan="wrong"), 409)
        with patch("dataguard.schema_monitor.now", return_value=2**40):
            self.schema_post("apply", apply, 409)
        with self.server.jobs.monitor_slot(1, self.server.state.connection(1, source["id"]), source["id"]):
            self.schema_post("preview", body, 429)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("ALTER TABLE raw ADD COLUMN new_field TEXT")
        self.schema_post("apply", apply, 409)
        self.assertEqual(self.call("monitors", cookie=self.owner)[2], [])

    def test_schema_large_catalog_does_not_stop_at_picker_limit_or_query_rows(self):
        source = self.schema_source()
        with closing(sqlite3.connect(self.source)) as db, db:
            for index in range(250):
                db.execute(f"CREATE TABLE t{index} (x TEXT)")
        with patch("dataguard.table_source.NativeReader.sample", side_effect=AssertionError):
            data = self.schema_post("catalog", source)
        self.assertEqual(len(data["items"]), 253)
        self.assertFalse(data["limited"])

    def test_schema_edit_policy_stale_write_and_unresolved_incident(self):
        source = self.schema_source()
        item = self.schema_post("catalog", source)["items"][0]
        body = dict(source, table=item["table"], ticket=item["ticket"])
        plan = self.schema_post("preview", body)
        self.schema_post("apply", dict(body, plan=plan["plan"], mode="basic", interval_seconds=3600))
        watch = self.schema_post("catalog", source)["items"][0]["existing"]
        self.assertIn("Отрицательный основной долг", watch["checks"])
        request = dict(source, table=item["table"], mode="auto", revision=watch["revision"])
        status, _, changed = self.call("monitor/settings", request, self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(changed["mode"], "auto")
        self.assertEqual(self.call("monitor/settings", dict(request, enabled=False), self.owner)[0], 409)
        self.assertEqual(self.call("profile", dict(source, table=item["table"]), self.owner)[0], 200)
        self.assertEqual(self.call("monitor/settings", dict(request, mode="basic",
                         revision=changed["revision"]), self.owner)[0], 409)
        self.assertTrue(self.call("monitors", cookie=self.owner)[2][0]["issues"])

    def test_schema_logout_during_read_cancels_registration_and_session_reuse(self):
        source = self.schema_source()
        item = self.schema_post("catalog", source)["items"][0]
        body = dict(source, table=item["table"], ticket=item["ticket"])
        plan = self.schema_post("preview", body)
        apply = dict(body, plan=plan["plan"], mode="auto", interval_seconds=3600)

        def logout_after_read(*args):
            result = profile_table(*args)
            self.server.state.logout(self.owner.split("=", 1)[1])
            return result

        with patch("dataguard.schema_monitor.profile_table", side_effect=logout_after_read):
            self.schema_post("apply", apply, 401)
        _, headers, _ = self.call("login", {"username": "monitor_demo", "password": "test-monitor-passphrase"})
        fresh = headers["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(self.call("monitors", cookie=fresh)[2], [])
        self.schema_post("apply", apply, 409, fresh)

    def test_schema_remote_sources_require_tls_and_use_small_samples_without_an_advisor(self):
        for engine in ("impala", "greenplum"):
            config = dict(label=engine, engine=engine, host="warehouse.example", database="db",
                          schema="sales", username="reader")
            unsafe = self.call("connections", dict(config, tls=False), self.owner)[2]
            self.schema_post("catalog", {"id": unsafe["id"]}, 400)
            saved = self.call("connections", dict(config, tls=True), self.owner)[2]
            source = {"id": saved["id"], "password": "synthetic-only"}
            with patch("dataguard.schema_monitor.source_reader") as reader:
                reader.return_value.__enter__.return_value.tables.return_value = [("daily",)]
                catalog = self.schema_post("catalog", source)
            self.assertEqual(catalog["interval_seconds"], 3600)
            item = catalog["items"][0]
            report = dict(product={"id": "unknown"}, columns=[], columns_limited=False,
                          sample={"limited": True}, checks=[])
            with patch("dataguard.schema_monitor.profile_table", return_value=report) as read:
                result = self.schema_post("preview", dict(source, **item))
                self.assertEqual(read.call_args.args[2:], ("daily", 300))
                self.assertEqual(read.call_args.kwargs, {})
            self.assertNotIn("synthetic-only", str((catalog, result)))

    def test_schema_product_signal_does_not_close_on_incomplete_or_unmeasured_data(self):
        check = {"id": "zero_payment", "evaluated": 10, "violations": 0}
        before = {"active_issues": ["product_findings"], "product_open_checks": {"zero_payment": 10}}
        for count, measured, expected in [(None, 10, None), (1, 1, None), (10, 0, None), (10, 10, False)]:
            snapshot = dict(schema=[], row_count=count, sample_has_rows=True,
                            product_checks=[dict(check, evaluated=measured)])
            self.assertIs(observation_conditions(snapshot, before).get("product_findings"), expected)

    def test_workspace_is_one_fastapi_application_including_stream_files_and_jobs(self):
        from fastapi import FastAPI
        import asyncio
        import httpx

        app = self.server.app
        self.assertIsInstance(app, FastAPI)
        self.assertIs(app, self.server.agent_app)
        paths = {route.path for route in app.routes}
        for path in ("/", "/workspace.mjs", "/finance.mjs", "/internal_reports.mjs", "/api/rules/internal",
                     "/api/rules/internal-demo", "/healthz", "/api/signup", "/api/monitor/events",
                     "/api/monitor/overview", "/api/agent/search", "/api/jobs", "/api/v1/lineage",
                     "/api/excel", "/api/dbt/import", "/api/investigations/runs"):
            self.assertIn(path, paths)
        async def verify():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.server.origin) as client:
                self.assertEqual((await client.get("/api/monitor/overview")).status_code, 401)
                self.assertEqual((await client.get("/healthz", headers={"Host": "invalid"})).status_code, 403)
                self.assertEqual((await client.post("/api/login", json={})).status_code, 403)
                client.headers["origin"] = self.server.origin
                self.assertEqual((await client.post("/api/agent/search", json={"question": "x"*17000})).status_code, 413)
                response = await client.get("/api/monitor/overview", headers={"cookie": self.owner})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(response.json()["monitors"], [])
        asyncio.run(verify())

    def test_overview_retains_real_checks_and_separates_incident_transitions_from_current_state(self):
        _, _, book = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        source = {"id": book["id"], "table": book["table"]}
        self.assertEqual(self.call("profile", {**source, "monitor": True, "interval_seconds": 7200}, self.owner)[0], 200)
        for stage in ("fault", "recover"):
            self.call("monitor-demo/stage", {"id": book["id"], "stage": stage}, self.owner)
            self.call("profile", source, self.owner)
        status, _, overview = self.call("monitor/overview", cookie=self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(len(overview["hours"]), 24)
        self.assertEqual(sum(h["opened"] for h in overview["hours"]), 1)
        self.assertEqual(sum(h["resolved"] for h in overview["hours"]), 1)
        watch, = overview["monitors"]
        self.assertEqual(watch["issues"], [])
        self.assertEqual([p["issues"] for p in watch["history"]], [0, 1, 0])
        self.assertEqual(watch["history"][0]["rows"], 2)
        self.assertNotIn("_sandbox", json.dumps(overview))
        self.assertEqual(self.call("monitor/overview", cookie=self.other)[2]["monitors"], [])
        self.assertFalse(any(h["opened"] for h in self.call("monitor/overview", cookie=self.other)[2]["hours"]))
        opened = self.call("monitor/incidents", cookie=self.owner)[2][0]
        self.assertEqual(opened["source_id"], book["id"])
        self.assertIn(book["label"], opened["source_label"])
        with self.server.state.transaction() as db:
            for n in range(40):
                self.server.state.record_point(db, book["id"], book["table"], "2026-12-01T10:00:00+00:00", n, [])
        points = self.call("monitor/overview", cookie=self.owner)[2]["monitors"][0]["history"]
        self.assertEqual([p["rows"] for p in points], list(range(4, 40)))
        self.call("connections/delete", {"id": book["id"]}, self.owner)
        self.call("monitor-demo", {"scenario": "journal"}, self.owner)
        archived = self.call("monitor/incidents", cookie=self.owner)[2][0]
        self.assertIsNone(archived["source_id"])
        detail = self.call(f"monitor/incidents/{opened['id']}", cookie=self.owner)[2]
        self.assertIsNone(detail["source_id"])
        self.assertEqual(detail["source_label"], opened["source_label"])
        self.assertEqual(archived["source_label"], opened["source_label"])
        self.assertEqual(self.call("monitor/overview", cookie=self.owner)[2]["monitors"], [])

    def test_schedule_detects_a_fault_and_sends_recovery_over_the_same_stream(self):
        status, _, fixture = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        self.assertEqual(status, 201)
        body = {"id": fixture["id"], "table": fixture["table"], "monitor": True}
        self.assertEqual(self.call("profile", {**body, "interval_seconds": 0}, self.owner)[0], 400)
        status, _, report = self.call("profile", {**body, "interval_seconds": 5}, self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(report["monitoring"]["interval_seconds"], 5)
        self.assertEqual(self.call("monitor/incidents", cookie=self.owner)[2], [])
        self.assertEqual(self.call("monitor-demo/stage", {"id": fixture["id"], "stage": "fault"}, self.other)[0], 404)

        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=9)) as stream:
            stream.request("GET", "/api/monitor/events?after=0", headers={"Cookie": self.owner})
            events = stream.getresponse()
            self.assertEqual(events.status, 200)
            self.assertEqual(events.getheader("Content-Type"), "text/event-stream; charset=utf-8")
            for stage, expected in (("fault", "opened"), ("recover", "resolved")):
                status, _, _ = self.call("monitor-demo/stage", {"id": fixture["id"], "stage": stage}, self.owner)
                self.assertEqual(status, 200)
                while True:
                    line = events.readline()
                    self.assertTrue(line, "event stream closed without an incident")
                    if line.startswith(b"data: "):
                        payload = json.loads(line[6:])
                        break
                self.assertEqual(payload["status"], expected)
                self.assertEqual(payload["code"], "accounting_findings")
                if stage == "fault":
                    incident_id = payload["incident_id"]
                    self.assertEqual(incident_id, payload["id"])
                    status, _, details = self.call(f"monitor/incidents/{incident_id}", cookie=self.owner)
                    self.assertEqual(status, 200)
                    self.assertEqual(details["status"], "opened")
                    checks = details["timeline"][0]["evidence"]["checks"]
                    self.assertEqual([(c["id"], c["evaluated"], c["violations"]) for c in checks],
                                     [("cashflow_balance", 2, 1)])
                    self.assertEqual(self.call(f"monitor/incidents/{incident_id}", cookie=self.other)[0], 404)
                    self.call("profile", {"id": fixture["id"], "table": fixture["table"]}, self.owner)
                    self.assertEqual(len(self.call("monitor/incidents", cookie=self.owner)[2]), 1)
                else:
                    self.assertEqual(payload["incident_id"], incident_id)
                    status, _, details = self.call(f"monitor/incidents/{payload['id']}", cookie=self.owner)
                    self.assertEqual(status, 200)
                    self.assertEqual(details["id"], incident_id)
                    self.assertEqual(details["status"], "resolved")
                    self.assertEqual([item["status"] for item in details["timeline"]], ["opened", "resolved"])
                    self.assertEqual(details["timeline"][0]["evidence"]["checks"][0]["violations"], 1)
                    check = details["timeline"][1]["evidence"]["checks"][0]
                    self.assertEqual((check["id"], check["evaluated"], check["violations"]), ("cashflow_balance", 2, 0))
        self.assertEqual(self.call("monitor/incidents", cookie=self.other)[2], [])
        history = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([item["status"] for item in history], ["opened", "resolved"])
        self.assertEqual(self.call(f"monitor/incidents?after={history[0]['id']}", cookie=self.owner)[2], history[1:])
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)) as stream:
            stream.request("GET", "/api/monitor/events?after=0",
                           headers={"Cookie": self.owner, "Last-Event-ID": str(history[0]["id"])})
            events = stream.getresponse()
            self.assertEqual(events.status, 200)
            for line in events:
                if line.startswith(b"data: "):
                    self.assertEqual(json.loads(line[6:]), history[1])
                    break
            else:
                self.fail("Recovery event was not replayed.")
        self.assertEqual(self.call("monitor/pause", {"id": fixture["id"], "table": fixture["table"]}, self.owner)[0], 200)
        self.assertEqual(self.call("monitor-demo/stage", {"id": fixture["id"], "stage": "fault"}, self.owner)[0], 409)

    def test_sales_demo_profit_mismatch_and_recovery(self):
        status, _, fixture = self.call("monitor-demo", {"scenario": "sales"}, self.owner)
        self.assertEqual(status, 201)
        req = {"id": fixture["id"], "table": fixture["table"]}
        _, _, original = self.call("profile", {**req, "monitor": True, "interval_seconds": 30}, self.owner)
        self.assertEqual(original["sales"]["periods"][0]["profit_delta"], "-60000")
        for stage in ("fault", "recover"):
            self.assertEqual(self.call("monitor-demo/stage", {"id": fixture["id"], "stage": stage}, self.owner)[0], 200)
            _, _, report = self.call("profile", req, self.owner)
            if stage == "fault":
                self.assertEqual(report["sales"]["periods"], [])
                self.assertEqual(next(x for x in report["checks"] if x["id"] == "sales_profit")["violations"], 1)
            else:
                self.assertEqual(report["sales"], original["sales"])
        events = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([x["status"] for x in events], ["opened", "resolved"])
        self.assertEqual(events[0]["id"], events[1]["incident_id"])

    def test_debt_demo_withholds_totals_on_duplicate_and_restores_after_correction(self):
        status, _, fixture = self.call("monitor-demo", {"scenario": "debt"}, self.owner)
        self.assertEqual(status, 201)
        req = {"id": fixture["id"], "table": fixture["table"]}
        _, _, original = self.call("profile", {**req, "monitor": True, "interval_seconds": 30}, self.owner)
        self.assertEqual(original["product"]["id"], "finance_debt")
        self.assertTrue(original["debt"]["groups"])
        self.assertEqual(self.call("monitor/incidents", cookie=self.owner)[2], [])
        self.assertEqual(self.call("monitor-demo/stage", {"id":fixture["id"],"stage":"fault"}, self.owner)[0], 200)
        _, _, faulty = self.call("profile", req, self.owner)
        self.assertEqual(faulty["debt"]["groups"], [])
        self.assertEqual({x["id"]:x["violations"] for x in faulty["checks"]}["debt_duplicate"], 1)
        self.assertEqual(self.call("monitor-demo/stage", {"id":fixture["id"],"stage":"recover"}, self.owner)[0], 200)
        _, _, fixed = self.call("profile", req, self.owner)
        self.assertEqual(fixed["debt"], original["debt"])
        history = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([(i["code"],i["status"]) for i in history],
                         [("accounting_findings","opened"), ("accounting_findings","resolved")])
        self.assertEqual(history[0]["id"], history[1]["incident_id"])
        self.assertEqual(self.call("profile", req, self.other)[0], 404)

    def test_budget_demo_detects_hidden_overspend_and_confirms_same_line_recovery(self):
        status, _, fixture = self.call("monitor-demo", {"scenario": "budget"}, self.owner)
        self.assertEqual(status, 201)
        req = {"id": fixture["id"], "table": fixture["table"], "limit": 1}
        _, _, original = self.call("profile", {**req, "monitor": True, "interval_seconds": 30}, self.owner)
        self.assertEqual(original["budget"]["breaches"], 0)
        for stage, expected in (("fault", 1), ("recover", 0)):
            status, _, _ = self.call("monitor-demo/stage", {"id": fixture["id"], "stage": stage}, self.owner)
            self.assertEqual(status, 200)
            for _ in range(2):
                _, _, report = self.call("profile", req, self.owner)
                self.assertEqual(report["budget"]["breaches"], expected)
                self.assertEqual(report["budget"]["totals"][0]["variance"], "0")
                self.assertNotIn("_budget_coverage", report)
        history = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([(i["code"], i["status"]) for i in history],
                         [("budget_variance", "opened"), ("budget_variance", "resolved")])
        key = history[0]["id"]
        self.assertEqual(history[1]["incident_id"], key)
        self.assertEqual(self.call(f"monitor/incidents/{key}", cookie=self.other)[0], 404)
        details = self.call(f"monitor/incidents/{key}", cookie=self.owner)[2]
        opened = " ".join(details["timeline"][0]["summary"])
        for word in ("Маркетинг", "Реклама", "120000", "RUB"):
            self.assertIn(word, opened)

    def test_budget_missing_scope_is_not_recovery(self):
        before = {"active_issues": ["budget_variance"], "budget_open": ["nov-north"]}
        base = {"schema": [], "sample_has_rows": True, "row_count": 1}
        for coverage in ({}, {"dec-north": False}, {"nov-north": True}):
            snapshot = {**base, "budget_coverage": coverage}
            self.assertIsNot(observation_conditions(snapshot, before).get("budget_variance"), False)
            self.assertEqual(snapshot["budget_open"], ["nov-north"])
        self.assertIs(observation_conditions({**base, "budget_coverage": {"nov-north": False}}, before)["budget_variance"], False)

    def test_journal_demo_produces_an_incident_for_a_repeated_posting(self):
        status, _, fixture = self.call("monitor-demo", {"scenario": "journal"}, self.owner)
        self.assertEqual(status, 201)
        request = {"id": fixture["id"], "table": fixture["table"]}
        self.assertEqual(self.call("profile", {**request, "monitor": True, "interval_seconds": 30}, self.owner)[0], 200)
        self.assertEqual(self.call("monitor-demo/stage", {"id": fixture["id"], "stage": "fault"}, self.owner)[0], 200)
        _, _, report = self.call("profile", request, self.owner)
        checks = {item["id"]: item["violations"] for item in report["checks"]}
        self.assertEqual(checks["journal_duplicate_line"], 1)
        self.assertEqual(checks["journal_balance"], 1)
        incidents = self.call("monitor/incidents", cookie=self.owner)[2]
        self.assertEqual([(event["code"], event["status"]) for event in incidents], [("accounting_findings", "opened")])
        status, _, answer = self.call("agent/search", {
            "incident_id": incidents[0]["id"], "question": "Какой повтор проводки обнаружили при закрытии дня?",
        }, self.owner)
        self.assertEqual((status, answer["decision"]), (200, "select"))
        self.assertIn("нарушений 1", answer["answer"])

    def test_owner_can_list_edit_pause_and_resume_a_saved_monitor(self):
        _, _, fixture = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        watch = {"id": fixture["id"], "table": fixture["table"]}
        self.assertEqual(self.call("profile", {**watch, "monitor": True, "interval_seconds": 55}, self.owner)[0], 200)
        self.assertEqual(self.call("monitors", cookie=self.other)[2], [])
        status, _, listed = self.call("monitors", cookie=self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(len(listed), 1)
        self.assertEqual((listed[0]["id"], listed[0]["table"], listed[0]["interval_seconds"], listed[0]["status"]),
                         (watch["id"], watch["table"], 55, "scheduled"))
        self.assertTrue(listed[0]["last_observed_at"])
        self.assertIsNotNone(listed[0]["next_at"])
        self.assertNotIn("profile", listed[0])

        self.assertEqual(self.call("monitor/settings", {**watch, "interval_seconds": 120}, self.other)[0], 404)
        self.assertEqual(self.call("monitor/settings", {**watch, "interval_seconds": 4}, self.owner)[0], 400)
        status, _, paused = self.call("monitor/settings", {**watch, "interval_seconds": 120, "enabled": False}, self.owner)
        self.assertEqual((status, paused["status"], paused["interval_seconds"]), (200, "paused", 120))
        self.assertIsNone(paused["next_at"])
        self.assertEqual(self.call("monitors", cookie=self.owner)[2], [paused])
        self.assertEqual(self.call("monitor-demo/stage", {"id": watch["id"], "stage": "fault"}, self.owner)[0], 409)

        status, _, resumed = self.call("monitor/settings", {**watch, "enabled": True}, self.owner)
        self.assertEqual((status, resumed["status"], resumed["interval_seconds"]), (200, "scheduled", 120))
        self.assertEqual(resumed["last_observed_at"], paused["last_observed_at"])

    def test_agent_answers_from_owned_monitoring_evidence_without_the_vector_index(self):
        _, _, fixture = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        watch = {"id": fixture["id"], "table": fixture["table"]}
        self.assertEqual(self.call("profile", {**watch, "monitor": True, "interval_seconds": 55}, self.owner)[0], 200)
        self.assertEqual(self.call("monitor-demo/stage", {"id": watch["id"], "stage": "fault"}, self.owner)[0], 200)
        self.assertEqual(self.call("profile", watch, self.owner)[0], 200)
        opened = self.call("monitor/incidents", cookie=self.owner)[2][0]
        query = {"incident_id": opened["incident_id"], "question": "Что произошло?"}
        with patch.object(self.server, "agent_memory", None), \
                patch.dict("os.environ", {"DATAGUARD_OLLAMA_MODEL": "test"}), \
                patch("dataguard.investigations.ask_local_model") as model:
            status, _, answer = self.call("agent/search", query, self.owner)
            self.assertEqual(status, 200)
            self.assertEqual(answer["decision"], "select")
            self.assertIn("Проверено 2, нарушений 1", answer["answer"])
            self.assertEqual([(item["kind"], item["incident_id"], item["ref"]) for item in answer["evidence"]],
                             [("monitor_event", opened["incident_id"], opened["id"])])
            self.assertEqual(self.call("agent/search", query, self.other)[0], 404)
            self.assertEqual(self.call("agent/search", query)[0], 401)
            self.assertEqual(self.call("agent/search", {**query, "incident_id": True}, self.owner)[0], 400)
            for question in ("Какова первопричина инцидента?", "Что подтвердило восстановление?"):
                unknown = self.call("agent/search", {**query, "question": question}, self.owner)[2]
                self.assertEqual((unknown["decision"], unknown["evidence"]), ("unknown", []))

            self.assertEqual(self.call("monitor-demo/stage", {"id": watch["id"], "stage": "recover"}, self.owner)[0], 200)
            self.assertEqual(self.call("profile", watch, self.owner)[0], 200)
            fixed = self.call("monitor/incidents", cookie=self.owner)[2][-1]
            verified = self.call("agent/search", {**query, "question": "Что подтвердило восстановление?"}, self.owner)[2]
            self.assertEqual(verified["decision"], "select")
            self.assertIn("Проверено 2, нарушений 0", verified["answer"])
            self.assertTrue(verified["answer"].startswith("Проверка «"))
            self.assertEqual([item["ref"] for item in verified["evidence"]], [fixed["id"]])
            model.assert_not_called()
            model.return_value = {"decision": "unknown", "evidence_ids": []}
            abstained = self.call("agent/search", {**query, "use_model": True}, self.owner)[2]
            self.assertEqual((abstained["mode"], abstained["decision"]), ("ollama", "unknown"))
            model.assert_called_once()

    def test_schedule_migration_keeps_existing_monitors_enabled(self):
        _, _, fixture = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        watch = {"id": fixture["id"], "table": fixture["table"]}
        self.assertEqual(self.call("profile", {**watch, "monitor": True, "interval_seconds": 55}, self.owner)[0], 200)
        state = self.server.state
        self.server.monitor_stop.set()
        self.server.monitor_worker.join(timeout=3)
        with state.transaction() as db:
            db.execute("ALTER TABLE mart_watch_settings DROP COLUMN enabled")
        State(state.path)
        State(state.path)
        listed = self.call("monitors", cookie=self.owner)[2]
        self.assertEqual([(item["status"], item["interval_seconds"]) for item in listed], [("scheduled", 55)])

    def test_inflight_read_cannot_change_a_resumed_schedule_or_open_an_incident(self):
        _, _, fixture = self.call("monitor-demo", {"scenario": "cashflow"}, self.owner)
        watch = {"id": fixture["id"], "table": fixture["table"]}
        self.assertEqual(self.call("profile", {**watch, "monitor": True, "interval_seconds": 55}, self.owner)[0], 200)
        self.assertEqual(self.call("monitor-demo/stage", {"id": watch["id"], "stage": "fault"}, self.owner)[0], 200)
        self.server.monitor_stop.set()
        self.server.monitor_worker.join(timeout=3)
        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable):
                with self.server.state.transaction() as db:
                    db.execute("UPDATE mart_watch_settings SET next_at = 0")
                before = self.call("monitors", cookie=self.owner)[2][0]
                resumed = None

                def read_after_reschedule(*args):
                    nonlocal resumed
                    self.call("monitor/settings", {**watch, "enabled": False}, self.owner)
                    resumed = self.call("monitor/settings", {**watch, "enabled": True}, self.owner)[2]
                    if unavailable:
                        raise OSError("Unreachable synthetic source")
                    return profile_table(*args)

                with patch("dataguard.monitoring.profile_table", side_effect=read_after_reschedule) as read:
                    self.server.monitor_worker.check_due()
                    read.assert_called_once()
                self.assertEqual(resumed["last_observed_at"], before["last_observed_at"])
                self.assertEqual(self.call("monitors", cookie=self.owner)[2], [resumed])
                self.assertEqual(self.call("monitor/incidents", cookie=self.owner)[2], [])


class ObservationConditionsTest(unittest.TestCase):
    def test_an_empty_view_is_an_incident_even_when_the_earlier_volume_was_capped(self):
        large = {"schema": [], "row_count": None, "sample_has_rows": True, "accounting_findings": None}
        empty = {"schema": [], "row_count": 0, "sample_has_rows": False, "accounting_findings": None}
        observation_conditions(large, {})
        self.assertTrue(observation_conditions(empty, large)["empty_mart"])

    def test_a_missing_accounting_check_cannot_confirm_recovery(self):
        fixed = {"schema": [], "row_count": 1, "sample_has_rows": True,
                 "accounting_findings": {"cashflow_balance": 0},
                 "accounting_checks": [{"id": "cashflow_balance", "evaluated": 0, "violations": 0}]}
        before = {"accounting_open_checks": {"cashflow_balance": 1}, "active_issues": ["accounting_findings"]}
        self.assertNotIn("accounting_findings", observation_conditions(fixed, before))
        self.assertEqual(fixed["accounting_open_checks"], {"cashflow_balance": 1})
        fixed["accounting_checks"][0]["evaluated"] = 1
        self.assertFalse(observation_conditions(fixed, before)["accounting_findings"])

    def test_accounting_checks_must_cover_the_failed_observation_to_close(self):
        broken = {"schema": [], "row_count": 5, "sample_has_rows": True,
                  "accounting_checks": [{"id": "cashflow_balance", "evaluated": 5, "violations": 1}]}
        self.assertTrue(observation_conditions(broken, {})["accounting_findings"])
        broken["active_issues"] = ["accounting_findings"]
        tested_fewer = {"schema": [], "row_count": 5, "sample_has_rows": True,
                        "accounting_checks": [{"id": "cashflow_balance", "evaluated": 3, "violations": 0}]}
        self.assertNotIn("accounting_findings", observation_conditions(tested_fewer, broken))

    def test_existing_openings_and_resolutions_remain_accessible_as_separate_episodes(self):
        with closing(sqlite3.connect(":memory:")) as db, db:
            db.execute("""
                CREATE TABLE monitor_incidents (
                    id INTEGER PRIMARY KEY, user_id INTEGER, connection_id INTEGER,
                    table_name TEXT, code TEXT, status TEXT
                )
            """)
            db.executemany("INSERT INTO monitor_incidents VALUES (?, ?, 1, 'mart', 'empty_mart', ?)", [
                (1, 21, "opened"), (2, 22, "opened"), (3, 21, "resolved"), (4, 21, "opened"),
            ])
            db.commit()
            migrate_incidents(db)
            self.assertEqual(db.execute("SELECT id, incident_id, evidence FROM monitor_incidents ORDER BY id").fetchall(),
                             [(1, 1, None), (2, 2, None), (3, 1, None), (4, 4, None)])
