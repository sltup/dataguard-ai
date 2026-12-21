import http.client
import json
import sqlite3
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from dataguard.table_source import SourceError, execute, open_source, source_cursor
from dataguard.workspace import create_server


class DistributedBudgetTest(unittest.TestCase):
    profile = {"engine": "impala", "auth": "NOSASL", "host": "impala.example", "port": 21050,
               "schema": "risk", "username": "reader", "database": "risk", "tls": True}

    def test_impala_sets_scan_and_runtime_budgets_and_reports_blocked_scans(self):
        cursor = Mock()
        with patch.dict("os.environ", {"DATAGUARD_IMPALA_SCAN_BYTES": "1073741824"}):
            execute(cursor, "impala", "SELECT 1", query_seconds=45)
        settings = cursor.execute.call_args.kwargs["configuration"]
        self.assertEqual(settings["EXEC_TIME_LIMIT_S"], "45")
        self.assertEqual(settings["SCAN_BYTES_LIMIT"], "1073741824")
        cursor.execute.side_effect = RuntimeError("exceeded scan bytes limit; sample-not-for-errors")
        upstream = Mock()
        upstream.cursor.return_value = cursor
        with patch("dataguard.table_source.open_source", return_value=upstream):
            with self.assertRaisesRegex(SourceError, "лимит чтения") as failure:
                with source_cursor(self.profile, "") as live:
                    execute(live, "impala", "SELECT 1", query_seconds=45)
        self.assertNotIn("sample-not-for-errors", str(failure.exception))
        upstream.close.assert_called_once()

    def test_safe_failure_categories_for_distributed_monitors(self):
        for engine, error, expected in [
            ("impala", RuntimeError("SCAN_BYTES_LIMIT private"), "scan_limit"),
            ("impala", TimeoutError("private"), "timeout"),
            ("impala", RuntimeError("admission timed out private"), "admission"),
            ("greenplum", TimeoutError("private"), "timeout"),
            ("greenplum", RuntimeError("private"), "unavailable"),
        ]:
            with self.subTest(engine=engine, expected=expected), patch("dataguard.table_source.open_source", side_effect=error):
                with self.assertRaises(SourceError) as failure:
                    with source_cursor({**self.profile, "engine": engine}, ""):
                        self.fail("connection should fail")
                self.assertEqual(failure.exception.code, expected)
                self.assertNotIn("private", str(failure.exception))
        blocked = RuntimeError("private")
        blocked.pgcode = "55P03"
        with patch("dataguard.table_source.open_source", side_effect=blocked):
            with self.assertRaises(SourceError) as failure:
                with source_cursor({**self.profile, "engine": "greenplum"}, ""):
                    self.fail("connection should fail")
            self.assertEqual(failure.exception.code, "lock")

    def test_greenplum_sets_read_only_statement_and_lock_limits(self):
        profile = {**self.profile, "engine": "greenplum", "port": 5432, "auth": "PASSWORD"}
        with patch("dataguard.table_source.import_module") as driver:
            open_source(profile, "transient", query_seconds=45)
        kwargs = driver.return_value.connect.call_args.kwargs
        self.assertIn("statement_timeout=45000", kwargs["options"])
        self.assertIn("lock_timeout=5000", kwargs["options"])
        self.assertIn("default_transaction_read_only=on", kwargs["options"])
        self.assertEqual(kwargs["sslmode"], "verify-full")


class ClusterRuntimeTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "workspace.sqlite3"
        self.server = create_server(0, self.path)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.first = self.signup("analyst-a")
        self.second = self.signup("analyst-b")

    def call(self, endpoint, body=None, cookie=None):
        port = self.server.server_port
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
        if cookie:
            headers["Cookie"] = cookie
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as connection:
            connection.request("POST" if body is not None else "GET", "/api/" + endpoint,
                               json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())

    def signup(self, name):
        status, headers, _ = self.call("signup", {"username": name, "password": "test-cluster-passphrase"})
        self.assertEqual(status, 201)
        return headers["Set-Cookie"].split(";", 1)[0]

    def connection(self, cookie, host):
        _, _, profile = self.call("connections", {
            "engine": "greenplum", "label": host, "host": host, "database": "bank",
            "username": "analyst", "schema": "risk",
        }, cookie)
        return profile["id"]

    def submit(self, profile, cookie):
        return self.call("jobs/mart-history", {
            "id": profile, "table": "portfolio", "day_column": "date", "date": "2026-11-30",
            "request_id": str(uuid4()), "history_days": 10, "password": "temporary",
        }, cookie)

    def schedule_clusters(self):
        state = self.server.state
        with state.transaction() as db:
            owners = dict(db.execute("SELECT username, id FROM users"))
        report = {"sample": {"rows": 1, "limited": False}, "columns": [{"name": "a", "type": "int"}],
                  "columns_limited": False}
        for user, engine, port in [("analyst-a", "impala", 21050), ("analyst-b", "greenplum", 5432)]:
            owner = owners[user]
            source = state.add_connection(owner, {"engine": engine, "host": engine + ".example",
                                                  "port": port, "label": engine, "schema": "risk"})
            state.observe_mart(owner, source["id"], "large_mart", report, register=True, interval=600)
        return report

    def test_distributed_failures_keep_interval_and_resolve_once_without_leaking_driver_text(self):
        self.server.monitor_stop.set()
        self.server.monitor_worker.join()
        report = self.schedule_clusters()
        state = self.server.state
        failure = RuntimeError("private SELECT customer_name FROM bank")
        failure.pgcode = "55P03"

        def fail(profile, password, *_):
            err = RuntimeError("SCAN_BYTES_LIMIT private") if profile["engine"] == "impala" else failure
            with patch("dataguard.table_source.open_source", side_effect=err):
                with source_cursor({**profile, "auth": "PASSWORD"}, password):
                    self.fail("source must fail")

        for step in (1, 2, 3):
            with state.transaction() as db:
                db.execute("UPDATE mart_watch_settings SET next_at=0")
            started = time.time()
            with patch("dataguard.monitoring.profile_table", side_effect=fail if step < 3 else None,
                       return_value=report) as read:
                self.server.monitor_worker.check_due()
                self.server.monitor_worker.check_due()
                self.server.monitor_worker.check_due()
                self.assertEqual(read.call_count, 2)
            finished = time.time()
            with state.transaction() as db:
                for interval, due in db.execute("SELECT interval_seconds,next_at FROM mart_watch_settings"):
                    self.assertEqual(interval, 600)
                    self.assertTrue(started + 600 <= due <= finished + 600)
            for cookie, reason in [(self.first, "scan_limit"), (self.second, "lock")]:
                item, = self.call("monitor/overview", cookie=cookie)[2]["monitors"]
                attempt = item["last_attempt"]
                self.assertEqual(attempt["failures"], step if step < 3 else 0)
                self.assertEqual(attempt["cause"], reason if step < 3 else None)
                self.assertGreaterEqual(attempt["duration_ms"], 0)
                self.assertTrue(attempt["at"])
                events = self.call("monitor/incidents", cookie=cookie)[2]
                statuses = ["opened"] if step < 3 else ["opened", "resolved"]
                self.assertEqual([e["status"] for e in events], statuses)
                detail = self.call(f"monitor/incidents/{events[0]['id']}", cookie=cookie)[2]
                self.assertEqual(detail["timeline"][0]["evidence"]["cause"], reason)
                self.assertNotIn("private", json.dumps([item, detail]))
                if step == 3:
                    self.assertEqual(events[0]["id"], events[1]["incident_id"])
                    self.assertTrue(detail["timeline"][-1]["evidence"]["source_readable"])

    def test_scheduled_slow_impala_does_not_block_independent_greenplum(self):
        report = self.schedule_clusters()
        started, second, release = threading.Event(), threading.Event(), threading.Event()
        state = self.server.state

        def read(profile, *args):
            if profile["engine"] == "impala":
                started.set()
                release.wait(8)
            else:
                second.set()
            return report

        with patch("dataguard.monitoring.profile_table", side_effect=read) as mock:
            try:
                with state.transaction() as db:
                    db.execute("UPDATE mart_watch_settings SET next_at=0 WHERE connection_id=1")
                self.assertTrue(started.wait(3))
                with state.transaction() as db:
                    db.execute("UPDATE mart_watch_settings SET next_at=0 WHERE connection_id=2")
                self.assertTrue(second.wait(2), "Greenplum is waiting behind slow Impala")
                self.assertEqual(self.call("monitors", cookie=self.second)[0], 200)
                self.assertEqual(mock.call_count, 2)
            finally:
                release.set()
        for _ in range(60):
            with state.transaction() as db:
                counts = db.execute("SELECT observations FROM mart_monitors ORDER BY connection_id").fetchall()
            if counts == [(2,), (2,)]:
                break
            time.sleep(.05)
        self.assertEqual(counts, [(2,), (2,)])

    def test_scheduled_reads_respect_account_and_coordinator_slots(self):
        self.server.monitor_stop.set()
        self.server.monitor_worker.join()
        report = self.schedule_clusters()
        with self.server.state.transaction() as db:
            db.execute("UPDATE mart_watch_settings SET next_at=0")
            owner, = db.execute("SELECT id FROM users WHERE username='analyst-a'").fetchone()
        with patch("dataguard.monitoring.profile_table", return_value=report) as read:
            busy = {"host": "GREENPLUM.example", "port": 5432}
            with self.server.jobs.monitor_slot(owner, busy, 99) as held:
                self.assertTrue(held)
                self.server.monitor_worker.check_due()
                read.assert_not_called()
            self.server.monitor_worker.check_due()
            self.server.monitor_worker.check_due()
            self.assertEqual(read.call_count, 2)

    def test_checkpoint_incomplete_report_does_not_stop_next_check(self):
        self.server.monitor_stop.set()
        worker = self.server.monitor_worker
        worker.join()
        report = self.schedule_clusters()
        with self.server.state.transaction() as db:
            db.execute("UPDATE mart_watch_settings SET next_at=0")
        with patch("dataguard.monitoring.profile_table", side_effect=[{}, report]):
            worker.check_due()
            worker.check_due()
        for owner, failures in [(self.first, 1), (self.second, 0)]:
            item, = self.call("monitor/overview", cookie=owner)[2]["monitors"]
            self.assertEqual(item["last_attempt"]["failures"], failures)

    def test_checkpoint_survives_failed_commit_without_partial_results(self):
        self.server.monitor_stop.set()
        worker = self.server.monitor_worker
        worker.join()
        report = self.schedule_clusters()
        state = self.server.state

        def snapshot(db):
            return [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                    for table in ("mart_monitors", "monitor_points", "monitor_incidents")]

        with state.transaction() as db:
            db.execute("UPDATE mart_watch_settings SET next_at=0")
            db.execute("""
                CREATE TRIGGER fail_finish BEFORE UPDATE OF next_at ON mart_watch_settings
                WHEN OLD.next_at > 0
                BEGIN SELECT RAISE(ABORT, 'failed schedule commit'); END
            """)
            initial = snapshot(db)
        deadlines = []

        def read(profile, *_):
            connection = 1 if profile["engine"] == "impala" else 2
            with state.transaction() as other:
                deadlines.append(other.execute(
                    "SELECT next_at FROM mart_watch_settings WHERE connection_id=?", (connection,)
                ).fetchone()[0])
            if connection == 2:
                raise TimeoutError()
            return report

        start = time.time()
        with patch("dataguard.monitoring.profile_table", side_effect=read) as source:
            for _ in range(2):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "failed schedule commit"):
                    worker.check_due()
            worker.check_due()
            self.assertEqual(source.call_count, 2)
        self.assertGreaterEqual(min(deadlines), start + 600)
        with state.transaction() as db:
            self.assertEqual(snapshot(db), initial)
            self.assertEqual([row[0] for row in db.execute(
                "SELECT next_at FROM mart_watch_settings ORDER BY connection_id")], deadlines)

    def test_scheduled_stale_tasks_do_not_repeat_distributed_queries(self):
        self.server.monitor_stop.set()
        self.server.monitor_worker.join()
        report = self.schedule_clusters()
        state = self.server.state
        with state.transaction() as db:
            db.execute("UPDATE mart_watch_settings SET next_at=0")
            tasks = db.execute("""
                SELECT c.user_id, u.username, s.connection_id, s.table_name, s.sample_limit,
                       s.requires_secret, c.profile, s.next_at
                FROM mart_watch_settings s JOIN connections c ON c.id=s.connection_id
                JOIN users u ON u.id=c.user_id
            """).fetchall()
        with patch("dataguard.monitoring.profile_table", return_value=report) as read:
            for task in tasks:
                self.server.monitor_worker.check(task)
                self.server.monitor_worker.check(task)
            self.assertEqual(read.call_count, 2)

    def test_workspace_keeps_sqlite_readable_during_a_write(self):
        state = self.server.state
        with state.transaction() as writer, state.transaction() as reader:
            self.assertEqual(writer.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            writer.execute("UPDATE users SET username='changed-but-uncommitted' WHERE username='analyst-a'")
            authors = {row[0] for row in reader.execute("SELECT username FROM users")}
            self.assertIn("analyst-a", authors)
            self.assertNotIn("changed-but-uncommitted", authors)
            writer.rollback()

    def test_jobs_for_different_owners_and_clusters_run_in_parallel(self):
        first = self.connection(self.first, "first.example")
        second = self.connection(self.second, "second.example")
        same_cluster = self.connection(self.second, "first.example")
        started = {host: threading.Event() for host in ("first.example", "second.example")}
        release = threading.Event()
        self.addCleanup(release.set)

        def analyze(profile, password, **options):
            started[profile["host"]].set()
            release.wait(5)
            return {"status": "ok"}

        with patch("dataguard.workspace.profile_mart_history", side_effect=analyze):
            try:
                status, _, first_job = self.submit(first, self.first)
                self.assertEqual(status, 202)
                self.assertTrue(started["first.example"].wait(2))
                status, _, blocked = self.submit(same_cluster, self.second)
                self.assertEqual((status, blocked["status"]), (202, "queued"))
                self.assertEqual(self.call("session", cookie=self.second)[2]["username"], "analyst-b")
                status, _, second_job = self.submit(second, self.second)
                self.assertEqual(status, 202)
                self.assertTrue(started["second.example"].wait(2))
                self.assertEqual(self.call("jobs/" + first_job["id"], cookie=self.second)[0], 404)
                self.assertEqual(self.call("jobs/" + blocked["id"], cookie=self.second)[2]["status"], "queued")
            finally:
                release.set()

    def test_job_diagnostics_separate_source_contention_wait_and_execution(self):
        first = self.connection(self.first, "first.example")
        same_cluster = self.connection(self.second, "first.example")
        second = self.connection(self.second, "second.example")
        started = threading.Event()
        release = threading.Event()
        timestamp = 2000

        def analyze(profile, password, **options):
            if password == "temporary" and profile["host"] == "first.example":
                started.set()
                if not release.wait(5):
                    raise RuntimeError("Test did not release its worker.")
            return {"status": "ok"}

        with patch("dataguard.analysis_jobs.time.time_ns", side_effect=lambda: timestamp * 1_000_000), \
                patch("dataguard.workspace.profile_mart_history", side_effect=analyze):
            try:
                running_id = self.submit(first, self.first)[2]["id"]
                self.assertTrue(started.wait(2))
                timestamp = 4500
                running = self.call("jobs/" + running_id, cookie=self.first)[2]["timing"]
                self.assertEqual(running, {"queue_wait_ms": 0, "run_ms": 2500, "wait_reason": None})
                waiting = self.submit(same_cluster, self.second)[2]
                same_account = self.submit(first, self.first)[2]
                self.assertEqual(same_account["timing"]["wait_reason"], "account")
                self.assertEqual(waiting["timing"]["wait_reason"], "source")
                timestamp = 7100
                queued = self.call("jobs", cookie=self.second)[2]
                self.assertEqual([job["id"] for job in queued], [waiting["id"]])
                self.assertEqual(queued[0]["timing"],
                                 {"queue_wait_ms": 2600, "run_ms": None, "wait_reason": "source"})
                status, _, cancelled = self.call("jobs/" + waiting["id"] + "/cancel", {}, self.second)
                self.assertEqual(status, 200)
                self.assertEqual(cancelled["timing"],
                                 {"queue_wait_ms": 2600, "run_ms": None, "wait_reason": None})
                timestamp = 8500
                status, _, retry = self.call("jobs/" + waiting["id"] + "/retry", {"password": "retry"}, self.second)
                self.assertEqual(status, 202)
                self.assertEqual(retry["timing"],
                                 {"queue_wait_ms": 0, "run_ms": None, "wait_reason": "source"})
                ready = self.submit(second, self.second)[2]
                self.assertEqual(ready["timing"]["wait_reason"], "worker")
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                completed = self.call("jobs/" + running_id, cookie=self.first)[2]
                if completed["status"] == "succeeded":
                    break
                time.sleep(0.01)
            self.assertEqual(completed["status"], "succeeded")
            self.assertEqual(completed["timing"], {"queue_wait_ms": 0, "run_ms": 6500, "wait_reason": None})

    def test_agent_search_keeps_account_and_project_boundaries(self):
        query = {"question": "авария гидропортфель в Airflow", "project": "team-a"}
        sdk_event = {
            "eventType": "FAIL", "eventTime": "2026-12-01T10:00:00Z",
            "job": {"namespace": "team-a", "name": "гидропортфель"},
            "run": {"runId": str(uuid4())},
        }
        for owner, namespace, name in ((self.first, "team-a", "гидропортфель"),
                                       (self.first, "team-b", "гидропортфель другой проект"),
                                       (self.second, "team-a", "гидропортфель чужой")):
            event = {**sdk_event, "job": {"namespace": namespace, "name": name}}
            self.assertEqual(self.call("investigations/events", {"events": [event]}, owner)[0], 200)
        deadline = time.monotonic() + 3
        while True:
            status, _, answer = self.call("agent/search", query, self.first)
            self.assertEqual(status, 200)
            if answer["evidence"] or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        self.assertTrue(answer["evidence"])
        self.assertTrue(all(item["project"] == "team-a" for item in answer["evidence"]))
        self.assertIn("гидропортфель", json.dumps(answer, ensure_ascii=False))
        self.assertNotIn("чужой", json.dumps(answer, ensure_ascii=False))
        self.assertNotIn("другой проект", json.dumps(answer, ensure_ascii=False))

    def test_async_reconciliation_is_owned_and_does_not_persist_passwords(self):
        first = self.connection(self.first, "first.example")
        second = self.connection(self.first, "second.example")
        outsider = self.connection(self.second, "outsider.example")
        fields = {"table": "portfolio", "key": "id", "amount": "balance", "currency": "currency"}
        request = {"date": "2026-11-30", "as_of": "2026-12-01T10:00:00Z", "request_id": str(uuid4()),
                   "left": {"id": first, **fields, "password": "transient-a"},
                   "right": {"id": second, **fields, "password": "transient-b"}}
        endpoint = "investigations/reconciliations/jobs"
        rejected = {**request, "right": {**request["right"], "id": outsider}}
        self.assertEqual(self.call(endpoint, rejected, self.first)[0], 404)
        report = {"status": "match", "date": request["date"], "as_of": request["as_of"]}
        with patch("dataguard.workspace.reconcile", return_value=report) as compare:
            status, _, receipt = self.call(endpoint, request, self.first)
            self.assertEqual(status, 202)
            deadline = time.monotonic() + 3
            while True:
                status, _, completed = self.call("jobs/" + receipt["id"], cookie=self.first)
                self.assertEqual(status, 200)
                if completed["status"] not in ("queued", "running") or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            self.assertEqual(completed["status"], "succeeded", completed)
            compare.assert_called_once()
            self.assertEqual([side[1] for side in compare.call_args.args], ["transient-a", "transient-b"])
        self.assertNotIn("transient-", json.dumps(completed))
        saved = "investigations/reconciliations/" + completed["result"]["id"]
        self.assertEqual(self.call(saved, cookie=self.first)[0], 200)
        self.assertEqual(self.call(saved, cookie=self.second)[0], 404)
