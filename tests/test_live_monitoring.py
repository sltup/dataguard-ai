import http.client
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from dataguard.monitoring import migrate_incidents, observation_conditions
from dataguard.workspace import create_server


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
