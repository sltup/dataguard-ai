import http.client
import json
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from dataguard.analytics import build_report
from dataguard.workspace import State, create_server


class AnalyticsTest(unittest.TestCase):
    def test_generic_profiles_unknown_table_without_returning_values(self):
        columns = [("note", "text"), ("weight", "integer"), ("created_at", "date")]
        report = build_report(columns, [
            ("private note", 1, date(2026, 12, 1)),
            (None, 3, date(2026, 12, 2)),
        ], 100, "events")
        self.assertEqual(report["product"]["id"], "unknown")
        note, numeric, temporal = report["columns"]
        self.assertEqual(note["null_count"], 1)
        self.assertEqual(numeric["mean"], "2")
        self.assertEqual(temporal["min"], "2026-12-01")
        self.assertNotIn("private note", json.dumps(report))

    def test_identifies_credit_and_checks_product_fields(self):
        report = build_report([
            ("loan_id", "text"), ("outstanding_principal", "numeric"),
            ("opened_at", "date"), ("maturity_date", "date"),
        ], [
            ("L-1", -10, date(2026, 12, 1), date(2026, 11, 1)),
            ("L-1", 25, date(2026, 12, 1), date(2027, 1, 1)),
        ], 100, "positions")
        self.assertEqual(report["product"]["id"], "loans")
        checks = {item["id"]: item for item in report["checks"]}
        self.assertEqual(checks["negative_principal"]["violations"], 1)
        self.assertEqual(checks["contract_dates"]["violations"], 1)
        self.assertNotIn("L-1", json.dumps(report))

    def test_classifies_from_sample_values_and_marks_mixed_data(self):
        columns = [("product_type", "text"), ("amount", "numeric")]
        deposits = build_report(columns, [("term deposit", 100), ("TERM_DEPOSIT", 200)], 100, "warehouse")
        self.assertEqual(deposits["product"]["id"], "deposits")
        mixed = build_report(columns, [("loan", 100), ("deposit", 100)], 1, "warehouse")
        self.assertTrue(mixed["sample"]["limited"])
        self.assertEqual(mixed["product"]["id"], "loans")
        mixed = build_report(columns, [("loan", 100), ("deposit", 100)], 100, "warehouse")
        self.assertEqual(mixed["product"]["id"], "mixed")
        self.assertEqual(mixed["checks"], [])

    def test_single_mortgage_mart_uses_loan_checks(self):
        report = build_report([
            ("product_type", "text"), ("outstanding_principal", "numeric"),
        ], [("mortgage", -12), ("ипотека", 120)], 100, "retail_positions")
        self.assertEqual(report["product"]["id"], "loans")
        self.assertEqual(report["product"]["product_id"], "mortgage")
        self.assertEqual(report["product"]["label"], "Ипотека")
        self.assertEqual(report["checks"][0]["violations"], 1)

    def test_mart_with_distinct_credit_products_only_has_a_general_profile(self):
        columns = [("product_type", "text"), ("outstanding_principal", "numeric")]
        report = build_report(columns, [("mortgage", -12), ("consumer loan", 120)], 100, "retail_positions")
        self.assertEqual(report["product"]["id"], "mixed")
        self.assertEqual(report["checks"], [])
        self.assertEqual(report["columns"][1]["mean"], "54")

    def test_internal_product_codes_can_reveal_a_mixed_mart_without_leaking_values(self):
        columns = [("product_code", "integer"), ("loan_id", "text"), ("outstanding_principal", "numeric")]
        report = build_report(columns, [(49261, "L1", -12), (49262, "L2", 120)], 100, "loan_daily")
        self.assertEqual(report["product"]["id"], "mixed")
        self.assertEqual(report["product"]["evidence"], ["product_code"])
        self.assertNotIn("49261", json.dumps(report["product"]))
        self.assertEqual(report["checks"], [])

    def test_binary_or_complex_columns_report_nulls_only(self):
        result = build_report([("payload", "bytea")], [(1,), (None,)], 100, "events")
        column = result["columns"][0]
        self.assertEqual(column["null_count"], 1)
        self.assertIsNone(column["distinct_count"])


class WorkspaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        place = TemporaryDirectory()
        cls.addClassCleanup(place.cleanup)
        cls.state = Path(place.name) / "app.sqlite3"
        cls.server = create_server(0, cls.state)
        cls.addClassCleanup(cls.server.server_close)
        cls.port = cls.server.server_port
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.addClassCleanup(cls.server.shutdown)

    def call(self, method, path, body=None, cookie=None, origin=None):
        headers = {}
        if method != "GET":
            headers["Origin"] = origin or f"http://127.0.0.1:{self.port}"
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as connection:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, dict(response.getheaders()), json.loads(raw) if raw else None

    def sign_up(self, name):
        status, headers, _ = self.call("POST", "/api/signup", {"username": name, "password": "test-passphrase-2026"})
        self.assertEqual(status, 201)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertNotIn("Secure", headers["Set-Cookie"])
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_monthly_reporting_uses_only_owned_connections_and_explicit_cutoff(self):
        owner = self.sign_up("monthly_owner")
        outsider = self.sign_up("monthly_outsider")
        status, _, entry = self.call("POST", "/api/connections", {
            "label": "Warehouse", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "public", "username": "reader",
        }, owner)
        self.assertEqual(status, 201)
        body = {
            "id": entry["id"], "table": "reporting", "date": "2026-09-30", "metric": "revenue",
            "client_id": "opaque-client", "as_of": "2026-10-15T12:00:00+03:00", "password": "transient",
        }
        with patch("dataguard.workspace.profile_monthly_reporting", create=True) as analyze:
            analyze.return_value = {"status": "anomaly"}
            self.assertEqual(self.call("POST", "/api/monthly-reporting", body, outsider)[0], 404)
            self.assertEqual(self.call("POST", "/api/monthly-reporting", {
                **body, "as_of": "2026-10-15T12:00:00",
            }, owner)[0], 400)
            analyze.assert_not_called()
            status, _, result = self.call("POST", "/api/monthly-reporting", body, owner)
            self.assertEqual(status, 200)
            self.assertEqual(result["status"], "anomaly")
            self.assertEqual(analyze.call_args.args[1], "transient")
            arguments = analyze.call_args.kwargs
            self.assertEqual(arguments["as_of"].isoformat(), body["as_of"])
            self.assertEqual(arguments["target"], date(2026, 9, 30))
            self.assertEqual(arguments["client_id"], "opaque-client")

    def test_cohort_route_accepts_a_metric_without_client_selection(self):
        owner = self.sign_up("cohort_owner")
        outsider = self.sign_up("cohort_outsider")
        _, _, connection = self.call("POST", "/api/connections", {
            "label": "Warehouse", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "public", "username": "reader",
        }, owner)
        body = {"id": connection["id"], "table": "reporting", "date": "2026-09-30",
                "metric": "revenue", "as_of": "2026-10-15T12:00:00+03:00", "password": "transient"}
        with patch("dataguard.workspace.profile_monthly_cohort", create=True) as analyze:
            analyze.return_value = {"signals": []}
            self.assertEqual(self.call("POST", "/api/monthly-cohort", body, outsider)[0], 404)
            analyze.assert_not_called()
            status, _, report = self.call("POST", "/api/monthly-cohort", body, owner)
            self.assertEqual(status, 200)
            self.assertEqual(report, {"signals": []})
            self.assertNotIn("client_id", analyze.call_args.kwargs)
            self.assertEqual(analyze.call_args.kwargs["metric"], "revenue")

    def background_request(self, cookie):
        _, _, connection = self.call("POST", "/api/connections", {
            "label": "Warehouse", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "public", "username": "reader",
        }, cookie)
        return {
            "id": connection["id"], "table": "reporting", "date": "2026-09-30",
            "metric": "revenue", "as_of": "2026-10-15T12:00:00+03:00",
            "request_id": str(uuid4()), "password": "transient-background-secret",
        }

    def wait_for_job(self, cookie, job_id, status):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            response, _, job = self.call("GET", f"/api/jobs/{job_id}", cookie=cookie)
            self.assertEqual(response, 200)
            if job["status"] == status:
                return job
            time.sleep(0.02)
        self.fail(f"Expected {status}, got {job['status']}")

    def test_background_result_survives_navigation_and_is_owned(self):
        cookie = self.sign_up("jobs_owner")
        outsider = self.sign_up("jobs_other")
        body = self.background_request(cookie)
        entered, unblock = threading.Event(), threading.Event()

        def analyze(profile, password, **kwargs):
            entered.set()
            if not unblock.wait(5):
                raise RuntimeError("test worker timed out")
            return {"signals": [], "metric": kwargs["metric"]}

        with patch("dataguard.workspace.profile_monthly_cohort", side_effect=analyze) as work:
            try:
                status, _, first = self.call("POST", "/api/jobs/monthly-cohort", body, cookie)
                self.assertEqual(status, 202)
                self.assertTrue(entered.wait(4))
                job_path = f"/api/jobs/{first['id']}"
                self.assertEqual(self.call("GET", "/api/session", cookie=cookie)[0], 200)
                self.assertEqual(self.call("GET", job_path, cookie=outsider)[0], 404)
                self.assertEqual(self.call("GET", "/api/jobs", cookie=outsider)[2], [])
                self.assertEqual(self.call("POST", job_path + "/cancel", {}, cookie)[0], 409)
                self.assertEqual(self.call("POST", "/api/jobs/monthly-cohort", body, cookie)[2]["id"], first["id"])
                self.assertEqual(self.call("POST", "/api/jobs/monthly-cohort", {**body, "metric": "other"}, cookie)[0], 409)
                self.assertEqual(work.call_count, 1)
                self.assertTrue(work.call_args.kwargs["background"])
                self.assertNotIn(body["password"].encode(), self.state.read_bytes())
                status, _, second = self.call("POST", "/api/jobs/monthly-cohort", {
                    **body, "request_id": str(uuid4()),
                }, cookie)
                self.assertEqual(status, 202)
                self.assertEqual(second["status"], "queued")
                path = f"/api/jobs/{second['id']}"
                self.assertEqual(self.call("POST", path + "/cancel", {}, outsider)[0], 404)
                self.assertEqual(self.call("POST", path + "/cancel", {}, cookie)[2]["status"], "cancelled")
                self.assertEqual(work.call_count, 1)
            finally:
                unblock.set()
            result = self.wait_for_job(cookie, first["id"], "succeeded")
            self.assertEqual(result["result"], {"signals": [], "metric": "revenue"})
            self.assertEqual(self.call("GET", "/api/jobs", cookie=cookie)[2][1]["id"], first["id"])
            self.assertNotIn(body["password"].encode(), self.state.read_bytes())

    def test_background_failure_is_sanitized_and_retry_reuses_job_id(self):
        cookie = self.sign_up("jobs_retry")
        body = self.background_request(cookie)
        secret = body["password"]
        with patch("dataguard.workspace.profile_monthly_cohort", side_effect=[
            RuntimeError(secret), {"signals": []},
        ]) as work:
            status, _, job = self.call("POST", "/api/jobs/monthly-cohort", body, cookie)
            self.assertEqual(status, 202)
            failed = self.wait_for_job(cookie, job["id"], "failed")
            self.assertNotIn(secret, json.dumps(failed))
            retry_path = f"/api/jobs/{job['id']}/retry"
            status, _, retry = self.call("POST", retry_path, {"password": "fresh-pass"}, cookie)
            self.assertEqual(status, 202)
            self.assertEqual(retry["id"], job["id"])
            self.wait_for_job(cookie, job["id"], "succeeded")
            self.assertEqual(work.call_args.args[1], "fresh-pass")
            self.assertEqual(self.call("POST", retry_path, {"password": "fresh-pass"}, cookie)[0], 409)

    def test_portfolio_risk_queues_daily_snapshot_for_owner(self):
        cookie = self.sign_up("risk_job_owner")
        outsider = self.sign_up("risk_job_other")
        body = self.background_request(cookie)
        body["date"] = "2026-09-29"
        del body["metric"]
        path = "/api/jobs/portfolio-risk"
        with patch("dataguard.workspace.profile_portfolio_risk", create=True,
                   return_value={"kind": "portfolio-risk", "positions": 5}) as check:
            self.assertEqual(self.call("POST", path, body, outsider)[0], 404)
            self.assertEqual(self.call("POST", path, {**body, "as_of": "2026-09-28T12:00:00Z"}, cookie)[0], 400)
            status, _, entry = self.call("POST", path, body, cookie)
            self.assertEqual(status, 202)
            self.assertEqual(entry["kind"], "portfolio-risk")
            self.assertEqual(entry["version"], "portfolio-risk-v1")
            saved = self.wait_for_job(cookie, entry["id"], "succeeded")
            self.assertEqual(saved["result"]["positions"], 5)
            self.assertEqual(check.call_args.kwargs["target"], date(2026, 9, 29))
            self.assertEqual(self.call("GET", f"/api/jobs/{entry['id']}", cookie=outsider)[0], 404)

    def test_workspace_restart_distinguishes_interrupted_jobs_from_saved_results(self):
        with TemporaryDirectory() as place:
            path = Path(place) / "restart.sqlite3"
            with create_server(0, path) as first:
                _, token = first.state.authenticate({"username": "restart", "password": "long-test-password"}, True)
                owner = first.state.user(token)[0]
                with self.assertRaisesRegex(OSError, "уже запущено"):
                    create_server(0, path)
            job_id, saved_id = uuid4().hex, uuid4().hex
            with closing(sqlite3.connect(path)) as db, db:
                for key, status, result in ((job_id, "running", None), (saved_id, "succeeded", '{"signals": []}')):
                    db.execute("""
                        INSERT INTO analysis_jobs (
                            id, user_id, connection_label, request_key, request, version, status, created_at, updated_at, result
                        ) VALUES (?, ?, 'QA', ?, '{}', 'monthly-cohort-v1', ?, 0, 0, ?)
                    """, (key, owner, key, status, result))
            with create_server(0, path) as restarted:
                self.assertEqual(restarted.jobs.get(owner, job_id)["status"], "interrupted")
                self.assertEqual(restarted.jobs.get(owner, saved_id)["result"], {"signals": []})

    def test_accounts_own_connections_and_passwords_never_persist(self):
        owner = self.sign_up("owner")
        outsider = self.sign_up("outsider")
        profile = {
            "label": "Warehouse", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "public", "username": "reader",
            "port": 5432, "password": "test-cluster-secret",
        }
        status, _, entry = self.call("POST", "/api/connections", profile, owner)
        self.assertEqual(status, 201)
        self.assertNotIn("password", entry)
        self.assertEqual(self.call("GET", "/api/connections", cookie=outsider)[2], [])
        self.assertEqual(self.call("GET", "/api/connections", cookie=owner)[2], [entry])
        with patch("dataguard.workspace.list_tables") as read:
            self.assertEqual(self.call("POST", "/api/tables", {"id": entry["id"]}, outsider)[0], 404)
            read.assert_not_called()
        self.assertNotIn(b"test-cluster-secret", self.state.read_bytes())

    def test_login_logout_and_origin_protection(self):
        self.sign_up("operator")
        self.assertEqual(self.call("GET", "/api/connections")[0], 401)
        self.assertEqual(self.call("POST", "/api/login", {
            "username": "operator", "password": "wrong",
        })[0], 401)
        self.assertEqual(self.call("POST", "/api/login", {
            "username": "operator", "password": "test-passphrase-2026",
        }, origin="https://elsewhere.example")[0], 403)
        status, headers, _ = self.call("POST", "/api/login", {
            "username": "operator", "password": "test-passphrase-2026",
        })
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(self.call("POST", "/api/logout", {}, cookie)[0], 200)
        self.assertEqual(self.call("GET", "/api/connections", cookie=cookie)[0], 401)

    def test_mart_history_uses_the_owned_connection_and_validated_operating_date(self):
        owner = self.sign_up("historyowner")
        outsider = self.sign_up("historyother")
        status, _, entry = self.call("POST", "/api/connections", {
            "label": "Warehouse", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "retail", "username": "reader",
        }, owner)
        self.assertEqual(status, 201)
        selection = {
            "id": entry["id"], "table": "Credit Mart", "day_column": "Business Date",
            "date": "2026-12-04", "history_days": 45, "mean_column": "Balance", "password": "transient",
        }
        with patch("dataguard.workspace.profile_mart_history", create=True, return_value={"status": "ok"}) as check:
            self.assertEqual(self.call("POST", "/api/mart-history", selection, outsider)[0], 404)
            self.assertEqual(self.call("POST", "/api/mart-history", selection | {"date": "invalid"}, owner)[0], 400)
            check.assert_not_called()
            self.assertEqual(self.call("POST", "/api/mart-history", selection, owner)[2], {"status": "ok"})
        check.assert_called_once_with(
            entry, "transient", table="Credit Mart", day_column="Business Date",
            target=date(2026, 12, 4), history_days=45, null_column=None, mean_column="Balance",
        )

    def test_sqlite_source_uses_signed_in_account_not_request_owner(self):
        owner = self.sign_up("sqliteowner")
        outsider = self.sign_up("sqliteother")
        root = self.state.parent / "sources"
        folder = root / "sqliteowner"
        folder.mkdir(parents=True)
        with closing(sqlite3.connect(folder / "workspace.db")) as db, db:
            db.execute("CREATE TABLE loan_daily (loan_id TEXT, outstanding_principal INTEGER)")
            db.execute("INSERT INTO loan_daily VALUES ('synthetic', 100)")
        setup = {"label": "Local", "engine": "sqlite", "database": "workspace.db", "_owner": "sqliteowner"}
        _, _, owner_entry = self.call("POST", "/api/connections", setup, owner)
        _, _, outsider_entry = self.call("POST", "/api/connections", setup, outsider)
        self.assertNotIn("_owner", outsider_entry)
        with patch.dict("os.environ", {"DATAGUARD_SQLITE_ROOT": str(root)}):
            status, _, catalogue = self.call("POST", "/api/tables", {"id": owner_entry["id"]}, owner)
            self.assertEqual((status, catalogue["tables"]), (200, ["loan_daily"]))
            status, _, _ = self.call("POST", "/api/tables", {"id": outsider_entry["id"]}, outsider)
            self.assertEqual(status, 400)
            status, _, _ = self.call("POST", "/api/tables", {"id": owner_entry["id"]}, outsider)
            self.assertEqual(status, 404)

    def test_driver_error_cannot_echo_a_cluster_secret(self):
        cookie = self.sign_up("failurecase")
        _, _, connection = self.call("POST", "/api/connections", {
            "label": "DB", "engine": "postgres", "host": "db.example",
            "database": "bank", "schema": "public", "username": "reader",
        }, cookie)
        with patch("dataguard.table_source.open_source", side_effect=ValueError("driver exposed test-secret")):
            status, _, error = self.call("POST", "/api/tables", {
                "id": connection["id"], "password": "test-secret",
            }, cookie)
        self.assertEqual(status, 502)
        self.assertNotIn("test-secret", json.dumps(error))

    def test_table_profile_uses_owned_connection_and_one_time_password(self):
        cookie = self.sign_up("analyst")
        _, _, connection = self.call("POST", "/api/connections", {
            "label": "Bank", "engine": "greenplum", "host": "warehouse.example",
            "database": "bank", "schema": "loans", "username": "reader",
            "port": 5432,
        }, cookie)
        with patch("dataguard.workspace.profile_table", return_value={"sample": {"rows": 20}}) as check:
            status, _, result = self.call("POST", "/api/profile", {
                "id": connection["id"], "password": "request-only", "table": "Loan Positions", "limit": 200,
            }, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(result["sample"]["rows"], 20)
            check.assert_called_once_with(connection, "request-only", "Loan Positions", 200)
            body = {"id": connection["id"], "table": "Loan Positions", "limit": 200}
            status, _, _ = self.call("POST", "/api/profile", {**body, "use_model": "yes"}, cookie)
            self.assertEqual(status, 400)
            with patch.dict("os.environ", {"DATAGUARD_OLLAMA_MODEL": "test-model"}), \
                    patch("dataguard.workspace.ask_column_roles", return_value={"c0": "unknown"}) as advise:
                status, _, _ = self.call("POST", "/api/profile", {**body, "use_model": True}, cookie)
                self.assertEqual(status, 200)
                resolver = check.call_args.kwargs["role_advisor"]
                self.assertEqual(resolver({}, {"c0": ["unknown"]}), {"c0": "unknown"})
                advise.assert_called_once_with("test-model", {}, {"c0": ["unknown"]})

    def test_unknown_mart_can_be_monitored_without_a_business_date(self):
        owner = self.sign_up("monitorowner")
        outsider = self.sign_up("monitorother")
        root = self.state.parent / "monitor_sources"
        folder = root / "monitorowner"
        folder.mkdir(parents=True)
        path = folder / "base.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE opaque_mart (x INTEGER, y TEXT)")
            db.execute("INSERT INTO opaque_mart VALUES (1, 'sample-identifier')")
        _, _, source = self.call("POST", "/api/connections", {
            "label": "Local", "engine": "sqlite", "database": path.name,
        }, owner)
        body = {"id": source["id"], "table": "opaque_mart", "limit": 20}
        with patch.dict("os.environ", {"DATAGUARD_SQLITE_ROOT": str(root)}):
            status, _, first = self.call("POST", "/api/profile", body, owner)
            self.assertEqual(status, 200)
            self.assertEqual(first["product"]["id"], "unknown")
            self.assertIsNone(first.get("monitoring"))
            status, _, tracked = self.call("POST", "/api/profile", {**body, "monitor": True}, owner)
            self.assertEqual(status, 200)
            self.assertEqual(tracked["monitoring"]["observations"], 1)
            self.assertEqual(tracked["monitoring"]["changes"], [])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("ALTER TABLE opaque_mart ADD COLUMN z NUMERIC")
                db.execute("INSERT INTO opaque_mart VALUES (2, NULL, 42)")
            _, _, repeated = self.call("POST", "/api/profile", body, owner)
            state = repeated["monitoring"]
            self.assertEqual(state["observations"], 2)
            self.assertEqual(state["changes"], ["schema_changed", "row_count_changed"])
            self.assertEqual(self.call("POST", "/api/profile", {**body, "monitor": True}, outsider)[0], 404)
            _, _, capped = self.call("POST", "/api/profile", {**body, "limit": 1}, owner)
            self.assertNotIn("row_count_changed", capped["monitoring"]["changes"])
            self.assertNotIn("sample-identifier", json.dumps(state))
            args = [sys.executable, "-m", "dataguard.mart_monitor", "--state", str(self.state),
                    "--owner", "monitorowner", "--connection-id", str(source["id"]), "--table", "opaque_mart"]
            result = subprocess.run(args, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["observations"], 4)


class PublicWorkspaceTest(unittest.TestCase):
    origin = "https://workspace.example:8443"
    host = "workspace.example:8443"
    account = {"username": "pilot", "password": "test-passphrase-2026"}

    def setUp(self):
        place = TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.state = Path(place.name) / "app.sqlite3"

    def start(self, **options):
        server = create_server(0, self.state, **options)
        self.addCleanup(server.server_close)
        self.port = server.server_port
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.shutdown)

    def call(self, method, path, body=None, cookie=None, headers=None):
        request_headers = {"Host": self.host, "Content-Type": "application/json"}
        if method == "POST":
            request_headers["Origin"] = self.origin
        if cookie:
            request_headers["Cookie"] = cookie
        request_headers.update(headers or {})
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as connection:
            connection.request(method, path, json.dumps(body) if body is not None else None, request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())

    def test_https_origin_invite_health_and_session_cookie(self):
        self.start(public_origin="https://WORKSPACE.example:8443/", signup_code="example-invite")
        status, _, health = self.call("GET", "/healthz")
        self.assertEqual((status, health), (200, {"status": "ok"}))
        self.assertEqual(self.call("GET", "/api/session")[2], {"signup": "invite"})
        for invite in (None, 42, "wrong-code"):
            status, headers, _ = self.call("POST", "/api/signup", {**self.account, "signup_code": invite})
            self.assertEqual(status, 403)
            self.assertNotIn("Set-Cookie", headers)
        status, headers, _ = self.call("POST", "/api/signup", {**self.account, "signup_code": "example-invite"})
        self.assertEqual(status, 201)
        self.assertIn("; Secure", headers["Set-Cookie"])
        self.assertIn("; HttpOnly", headers["Set-Cookie"])
        self.assertIn("; SameSite=Strict", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertEqual(self.call("GET", "/api/session", cookie=cookie)[2]["username"], "pilot")
        self.assertEqual(self.call("GET", "/api/connections")[0], 401)
        self.assertEqual(self.call("GET", "/api/connections", cookie=cookie)[2], [])
        self.assertEqual(self.call("GET", "/api/session", cookie=cookie, headers={
            "Host": "invalid.example", "X-Forwarded-Host": self.host,
        })[0], 403)
        self.assertEqual(self.call("POST", "/api/logout", {}, cookie=cookie, headers={
            "Origin": "http://" + self.host, "X-Forwarded-Proto": "https",
        })[0], 403)
        self.assertEqual(self.call("GET", "/api/session", cookie=cookie)[2]["username"], "pilot")
        status, headers, _ = self.call("POST", "/api/logout", {}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("; Max-Age=0; Secure", headers["Set-Cookie"])
        self.assertEqual(self.call("GET", "/api/session", cookie=cookie)[2], {"signup": "invite"})

    def test_public_registrations_closed_without_invite_accept_existing_login(self):
        State(self.state).authenticate(self.account, signup=True)
        self.start(public_origin=self.origin)
        self.assertEqual(self.call("GET", "/api/session")[2], {"signup": "closed"})
        self.assertEqual(self.call("POST", "/api/signup", {**self.account, "username": "new-analyst"})[0], 403)
        self.assertEqual(self.call("POST", "/api/login", self.account)[0], 200)

    def test_invalid_public_origins_are_rejected_before_startup(self):
        for origin in (
            "", "http://workspace.example", "https://", "https://ops@workspace.example",
            "https://workspace.example/workspace", "https://workspace.example?",
            "https://workspace.example#section", "https://workspace.example:99999",
            "https://workspace.example:", "https://workspace.example:0",
            "https://workspace.example\n", "https://*.example", "https://[::1]suffix",
        ):
            with self.subTest(origin=origin):
                with self.assertRaisesRegex(ValueError, "HTTPS"):
                    create_server(0, self.state, public_origin=origin).server_close()
        self.assertFalse(self.state.exists())
