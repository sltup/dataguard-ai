import http.client
import importlib.util
import json
import threading
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from dataguard.deposit_delivery_demo import FIXTURE
from dataguard.investigations import demo_benchmark, demo_incident, investigation_answer, normalize_event
from dataguard.reconciliation import reconcile
from dataguard.table_source import capture_portfolio
from dataguard.workspace import create_server
from test_dbt_lineage import INVOCATION, NEXT_INVOCATION, artifacts


DAY = date(2026, 11, 30)
BEFORE = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
AFTER = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)
RUN = "9609246b-ec3b-41fd-9dc8-41cd2abb36bc"
HAS_DUCKDB = importlib.util.find_spec("duckdb") is not None


def event(status, minute, **extra):
    return {
        "eventType": status, "eventTime": f"2026-12-01T06:{minute:02d}:00Z",
        "job": {"namespace": "airflow.local", "name": "risk.publish"},
        "run": {"runId": RUN}, **extra,
    }


class ReconciliationTest(unittest.TestCase):
    @unittest.skipUnless(HAS_DUCKDB, "install the optional DuckDB dependency")
    def test_equal_totals_hide_offsets_and_old_versions_are_reproducible(self):
        import duckdb

        with TemporaryDirectory() as folder:
            path = Path(folder) / "sources.duckdb"
            with duckdb.connect(str(path)) as db:
                for table in ("expected", "mart"):
                    db.execute(f"""
                        CREATE TABLE {table} (
                            contract VARCHAR, currency VARCHAR, amount DECIMAL(18, 2),
                            date DATE, valid_from DATE, valid_to DATE,
                            recorded_at TIMESTAMPTZ, superseded_at TIMESTAMPTZ
                        )
                    """)
                db.execute("""
                    INSERT INTO expected VALUES
                      ('A', 'RUB', 10, '2026-11-30', '2026-11-30', NULL, '2026-12-01 06:00:00+00', NULL),
                      ('B', 'RUB', 20, '2026-11-30', '2026-11-30', NULL, '2026-12-01 06:00:00+00', NULL)
                """)
                db.execute("""
                    INSERT INTO mart SELECT contract, ' rub ', amount + CASE WHEN contract = 'A' THEN 5 ELSE -5 END,
                        date, valid_from, valid_to, recorded_at, TIMESTAMPTZ '2026-12-02 06:00:00+00'
                    FROM expected
                """)
                db.execute("""
                    INSERT INTO mart SELECT contract, currency, amount, date, valid_from, valid_to,
                        TIMESTAMPTZ '2026-12-02 06:00:00+00', NULL FROM expected
                """)
            profile = {"engine": "duckdb", "schema": "main", "auth": "LOCAL", "_sandbox_path": str(path)}
            fields = {"key": "contract", "currency": "currency", "amount": "amount"}
            args = ((profile, "", "expected", fields), (profile, "", "mart", fields))
            before = reconcile(*args, target=DAY, as_of=BEFORE)
            self.assertEqual(before["status"], "differences")
            self.assertEqual(before["totals"], [{"currency": "RUB", "left": "30", "right": "30"}])
            self.assertEqual({row["key"] for row in before["differences"]}, {"A", "B"})
            self.assertEqual(before["detail_rows_read"], 4)
            after = reconcile(*args, target=DAY, as_of=AFTER)
            self.assertEqual(after["status"], "match")
            self.assertEqual(after["detail_rows_read"], 0)
            with duckdb.connect(str(path)) as db:
                db.execute("INSERT INTO expected SELECT * FROM expected WHERE contract = 'A'")
                db.execute("INSERT INTO mart SELECT * FROM mart WHERE contract = 'A' AND superseded_at IS NULL")
            duplicate = reconcile(*args, target=DAY, as_of=AFTER)
            self.assertEqual(duplicate["status"], "invalid_keys")


class IncidentDemoTest(unittest.TestCase):
    def test_demo_cases_have_ground_truth_and_reproducible_evidence(self):
        for scenario, expected in {
            "credit-duplicate": "duplicate_positions",
            "deposit-late": "missing_partition",
            "month-end-normal": "normal",
        }.items():
            with self.subTest(scenario=scenario):
                result = demo_incident(scenario)
                self.assertEqual(result, demo_incident(scenario))
                self.assertEqual(result["finding"], expected)
                self.assertTrue(result["accepted"])
                self.assertTrue(result["evidence"])

    @unittest.skipUnless(HAS_DUCKDB, "install the optional DuckDB dependency")
    def test_deposit_delivery_replays_one_business_partition_and_confirms_recovery(self):
        case = demo_incident("deposit-late")
        delivery = case["delivery"]
        self.assertEqual(delivery["business_date"], "2026-11-30")
        self.assertEqual(delivery["deadline_at"], "2026-12-01T06:00:00Z")
        self.assertEqual((delivery["expected_contracts"], case["expected"]), (2, "1050"))
        timeline = case["timeline"]
        self.assertEqual([
            (row["phase"], row["positions"], row["value"], row["reconciliation"], row["incident_status"])
            for row in timeline
        ], [
            ("on_time", 2, "1050", "match", "none"),
            ("late", 0, "0", "differences", "opened"),
            ("partial", 1, "750", "differences", "open"),
            ("recovered", 2, "1050", "match", "resolved"),
        ])
        self.assertEqual(timeline[2]["differences"], [
            {"currency": "RUB", "key": "D-02", "left": ["300"], "right": []},
        ])
        self.assertEqual(timeline[-1]["differences"], [])
        self.assertIsNone(timeline[1]["version"])
        self.assertNotEqual(timeline[2]["version"], timeline[-1]["version"])
        self.assertEqual(case, demo_incident("deposit-late"))
        self.assertEqual(demo_benchmark([case])["benchmark"]["simulated_recovery_seconds"], {"deposit-late": 900})

        terminal = {event["run"]["runId"]: event for event in case["lineage"] if event["eventType"] != "START"}
        self.assertEqual(len(terminal), 4)
        for row in timeline:
            event = terminal[row["run_id"]]
            self.assertEqual(normalize_event(event)[1]["id"], row["run_ref"])
            self.assertEqual(event["eventTime"], row["at"])
            self.assertEqual(event["inputs"][0]["name"], row["source"])
            self.assertEqual(event["eventType"], "FAIL" if row["phase"] == "late" else "COMPLETE")
            self.assertEqual(bool(event["outputs"]), row["version"] is not None)

    @unittest.skipUnless(HAS_DUCKDB, "install the optional DuckDB dependency")
    def test_deposit_delivery_refuses_recovery_when_the_full_row_count_hides_a_wrong_balance(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "wrong_recovery.sql"
            path.write_text(FIXTURE.read_text() + """
                UPDATE deposit_delivery_demo.deposit_mart SET deposit_balance = 301.00
                WHERE deposit_id = 'D-02' AND date = DATE '2026-11-30';
            """, encoding="utf-8")
            with patch("dataguard.deposit_delivery_demo.FIXTURE", path):
                result = demo_incident("deposit-late")
        final = result["timeline"][-1]
        self.assertEqual((final["positions"], final["value"]), (2, "1051"))
        self.assertEqual((final["reconciliation"], final["incident_status"]), ("differences", "open"))
        self.assertFalse(result["accepted"])
        self.assertEqual(demo_benchmark([result])["benchmark"]["simulated_recovery_seconds"], {})

    def test_agent_rejects_references_outside_current_incident(self):
        report = demo_incident("credit-duplicate")
        with patch("dataguard.investigations.os.environ", {"DATAGUARD_OLLAMA_MODEL": "local"}):
            with patch("dataguard.investigations.ask_local_model", return_value={"decision": "select", "evidence_ids": ["foreign"]}):
                answer = investigation_answer("Что произошло?", report["evidence"])
        self.assertEqual(answer["mode"], "rules")
        self.assertTrue({item["id"] for item in answer["evidence"]} <= {item["id"] for item in report["evidence"]})
        self.assertEqual(investigation_answer("Почему?", [])["action"], "collect_evidence")
        self.assertEqual(investigation_answer("Какой прогноз курса евро?", report["evidence"])["evidence"], [])

    def test_local_model_can_select_only_verifiable_facts(self):
        report = demo_incident("credit-duplicate")
        with patch("dataguard.investigations.os.environ", {"DATAGUARD_OLLAMA_MODEL": "local"}):
            with patch("dataguard.investigations.ask_local_model", return_value={"decision": "select", "evidence_ids": ["versions"]}):
                answer = investigation_answer("Когда изменился RWA?", report["evidence"])
        self.assertEqual(answer["mode"], "ollama")
        self.assertEqual(answer["evidence"], [report["evidence"][1]])
        self.assertEqual(answer["action"], "review_versions")

    def test_explicit_abstention_stays_unknown_even_when_rules_found_evidence(self):
        report = demo_incident("credit-duplicate")
        with patch.dict("os.environ", {"DATAGUARD_OLLAMA_MODEL": "local"}), \
                patch("dataguard.investigations.ask_local_model", return_value={"decision": "unknown", "evidence_ids": []}):
            answer = investigation_answer("Почему был дубль договора?", report["evidence"])
        self.assertEqual(answer["decision"], "unknown")
        self.assertEqual(answer["mode"], "ollama")
        self.assertEqual(answer["evidence"], [])
        self.assertEqual(answer["action"], "collect_evidence")

    @unittest.skipUnless(HAS_DUCKDB, "install the optional DuckDB dependency")
    def test_later_supersession_keeps_the_old_portfolio_fingerprint(self):
        import duckdb

        with TemporaryDirectory() as folder:
            path = Path(folder) / "risk.duckdb"
            with duckdb.connect(str(path)) as db:
                db.execute((Path(__file__).resolve().parents[1] / "configs/portfolio_risk_demo.postgres.sql").read_text())
                db.execute("CREATE TABLE dataguard_risk_demo.frozen AS SELECT * FROM dataguard_risk_demo.mortgage_portfolio")
                db.execute("UPDATE dataguard_risk_demo.frozen SET superseded_at = NULL "
                           "WHERE superseded_at > TIMESTAMPTZ '2026-12-03 08:00:00+00'")
            profile = {"engine": "duckdb", "schema": "dataguard_risk_demo", "auth": "LOCAL", "_sandbox_path": str(path)}
            options = {"table": "frozen", "target": DAY,
                       "as_of": datetime(2026, 12, 3, 8, tzinfo=timezone.utc)}
            original = capture_portfolio(profile, "", **options)
            with duckdb.connect(str(path)) as db:
                db.execute("UPDATE dataguard_risk_demo.frozen "
                           "SET superseded_at = TIMESTAMPTZ '2026-12-04 00:00:00+00' "
                           "WHERE recorded_at < TIMESTAMPTZ '2026-12-04 00:00:00+00'")
            self.assertEqual(capture_portfolio(profile, "", **options), original)


class InvestigationsHttpTest(unittest.TestCase):
    def setUp(self):
        place = TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.state = Path(place.name) / "workspace.sqlite3"
        with patch.dict("os.environ", {"DATAGUARD_LINEAGE_OWNER": "analyst", "DATAGUARD_LINEAGE_TOKEN": "fixture"}):
            self.server = create_server(0, self.state)
        self.addCleanup(self.server.server_close)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.shutdown)
        self.cookie = self.signup("analyst")
        self.other = self.signup("outsider")

    def call(self, path, body=None, cookie=None, headers=None, machine=False):
        port = self.server.server_port
        request = {"Content-Type": "application/json"}
        if not machine:
            request["Origin"] = f"http://127.0.0.1:{port}"
        if cookie:
            request["Cookie"] = cookie
        request.update(headers or {})
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as connection:
            connection.request("POST" if body is not None else "GET", "/api/" + path,
                               json.dumps(body) if body is not None else None, request)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())

    def signup(self, username):
        status, headers, _ = self.call("signup", {"username": username, "password": "a-test-passphrase"})
        self.assertEqual(status, 201)
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_bank_ml_lab_serves_the_static_benchmark_to_signed_in_users(self):
        self.assertEqual(self.call("investigations/bank-ml")[0], 401)
        status, _, report = self.call("investigations/bank-ml", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(report["data"], "synthetic")
        self.assertEqual(set(report["cases"]), {"cards", "payments", "deposits"})
        self.assertEqual(self.call("investigations/bank-ml", cookie=self.other)[2], report)

    def test_openlineage_receiver_deduplicates_and_preserves_terminal_status(self):
        completed = event("COMPLETE", 4, outputs=[{"namespace": "postgres://demo", "name": "risk.mart"}])
        self.assertEqual(self.call("v1/lineage", completed, machine=True)[0], 401)
        headers = {"Authorization": "Bearer fixture"}
        for item, accepted in ((completed, True), (completed, False), (event("START", 0), True)):
            status, _, receipt = self.call("v1/lineage", item, headers=headers, machine=True)
            self.assertEqual(status, 200)
            self.assertIs(receipt["accepted"], accepted)
        view = self.call("investigations/runs", cookie=self.cookie)[2]
        self.assertEqual(view[0]["status"], "COMPLETE")
        self.assertNotIn("outputs", view[0])
        self.assertEqual(view[0]["duration_seconds"], 240)
        self.assertEqual(self.call("investigations/runs", cookie=self.other)[2], [])
        key = view[0]["id"]
        detail = self.call("investigations/runs/" + key, cookie=self.cookie)[2]
        self.assertEqual(detail["outputs"], completed["outputs"])
        self.assertEqual([item["status"] for item in detail["events"]], ["START", "COMPLETE"])
        question = {"kind": "run", "id": key, "question": "Когда завершилась задача?"}
        self.assertEqual(self.call("investigations/ask", question, self.other)[0], 404)
        self.assertEqual(self.call("investigations/ask", question, self.cookie)[0], 200)

    @unittest.skipUnless(HAS_DUCKDB, "install the optional DuckDB dependency")
    def test_deposit_checkpoint_opens_its_exact_etl_run_in_the_current_account(self):
        demo_path = "investigations/demo/deposit-late"
        self.assertEqual(self.call(demo_path)[0], 401)
        status, _, case = self.call(demo_path, cookie=self.cookie)
        self.assertEqual(status, 200)
        checkpoint = case["timeline"][2]
        events = [event for event in case["lineage"] if event["run"]["runId"] == checkpoint["run_id"]]
        self.assertEqual(self.call("investigations/events", {"events": events}, self.cookie)[2], {"accepted": 2})
        self.assertEqual(self.call("investigations/events", {"events": events}, self.cookie)[2], {"accepted": 0})
        run_path = "investigations/runs/" + checkpoint["run_ref"]
        status, _, run = self.call(run_path, cookie=self.cookie)
        self.assertEqual((status, run["run_id"], run["status"]), (200, checkpoint["run_id"], "COMPLETE"))
        self.assertEqual(run["outputs"], [{"namespace": "dataguard.demo", "name": checkpoint["dataset"]}])
        self.assertEqual(self.call(run_path, cookie=self.other)[0], 404)

    def test_passport_links_only_dbt_and_lineage_available_at_cutoff(self):
        profile = {"engine": "postgres", "host": "db.example", "label": "Mortgage",
                   "username": "reader", "schema": "risk", "database": "bank"}
        _, _, connection = self.call("connections", profile, self.cookie)
        for invocation, stamp in ((INVOCATION, "2026-12-01T06:04:00Z"),
                                  (NEXT_INVOCATION, "2026-12-02T06:00:00Z")):
            manifest, results = artifacts(invocation, stamp)
            self.assertEqual(self.call("dbt/import", {
                "id": connection["id"], "manifest": manifest, "run_results": results,
            }, self.cookie)[0], 201)
        published = event("COMPLETE", 4, outputs=[{"namespace": "postgres://demo", "name": "risk.credit_positions"}])
        other_event = event("COMPLETE", 5, outputs=[{"namespace": "other", "name": "risk.credit_positions"}])
        other_event["run"] = {"runId": INVOCATION}
        self.assertEqual(self.call("investigations/events", {"events": [published, other_event]}, self.cookie)[0], 200)
        evidence = {"report": {"positions": 12, "checks": {}, "currencies": []}, "input_sha256": "a" * 64}
        with patch("dataguard.workspace.capture_portfolio", return_value=evidence):
            status, _, saved = self.call("investigations/passports", {
                "id": connection["id"], "table": "credit_positions", "date": DAY.isoformat(),
                "as_of": BEFORE.isoformat(), "lineage_namespace": "postgres://demo",
                "lineage_dataset": "risk.credit_positions",
            }, self.cookie)
        self.assertEqual(status, 201)
        self.assertEqual(saved["dbt"]["invocation_id"], INVOCATION)
        self.assertEqual([run["run_id"] for run in saved["lineage_runs"]], [RUN])

    def test_passport_is_frozen_can_be_verified_and_stays_with_owner(self):
        profile = {"engine": "postgres", "host": "db.example", "label": "Mortgage",
                   "username": "reader", "schema": "risk", "database": "bank"}
        _, _, connection = self.call("connections", profile, self.cookie)
        body = {"id": connection["id"], "table": "mart", "date": DAY.isoformat(),
                "as_of": BEFORE.isoformat(), "password": "transient-password"}
        evidence = {"report": {"rows": 12, "checks": {}, "currencies": []}, "input_sha256": "a" * 64}
        with patch("dataguard.workspace.capture_portfolio", return_value=evidence):
            status, _, saved = self.call("investigations/passports", body, self.cookie)
            self.assertEqual(status, 201)
            passport = saved["id"]
            UUID(hex=passport)
            self.assertNotIn("transient-password", json.dumps(saved))
            same = self.call(f"investigations/passports/{passport}/verify", {"password": ""}, self.cookie)
            self.assertEqual(same[2]["status"], "reproduced")
        with patch("dataguard.workspace.capture_portfolio", return_value={**evidence, "input_sha256": "b" * 64}):
            changed = self.call(f"investigations/passports/{passport}/verify", {"password": ""}, self.cookie)
            self.assertEqual(changed[2]["status"], "changed")
        self.assertEqual(self.call(f"investigations/passports/{passport}", cookie=self.cookie)[2], saved)
        self.assertEqual(self.call(f"investigations/passports/{passport}", cookie=self.other)[0], 404)
