import http.client
import json
import sqlite3
import threading
import unittest
from contextlib import closing, redirect_stderr
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from dataguard.dbt_lineage import import_artifacts, mart_lineage
from dataguard.dbt_monitor import main as dbt_monitor
from dataguard.workspace import RequestError, State, create_server


ROOT = "model.bank.risk_model"
STAGE = "model.bank.stage"
SOURCE = "source.bank.inputs.positions"
DATA_TEST = "test.bank.risk_check"
UNIT_TEST = "unit_test.bank.risk_model.calculates"
INVOCATION = "87c52747-f385-4899-a4ff-699de2be28ca"
NEXT_INVOCATION = "7fe295aa-c02f-4f2b-b09b-48b3a5a58fd5"
CONNECTION = {
    "label": "Risk mart", "engine": "postgres", "host": "warehouse.example", "database": "bank",
    "schema": "risk", "username": "reader",
}


def artifacts(invocation=INVOCATION, date="2026-12-05T05:30:00+00:00"):
    metadata = {"invocation_id": invocation, "generated_at": date, "adapter_type": "postgres"}
    manifest = {
        "metadata": metadata.copy(),
        "nodes": {
            ROOT: {
                "name": "risk_model", "alias": "credit_positions", "database": "bank", "schema": "risk",
                "resource_type": "model", "depends_on": {"nodes": [STAGE]}, "compiled_code": "secret query",
                "original_file_path": "/private/warehouse/file.sql",
            },
            STAGE: {
                "name": "stage", "alias": "stage", "database": "bank", "schema": "risk",
                "resource_type": "model", "depends_on": {"nodes": [SOURCE]},
            },
            DATA_TEST: {"name": "risk_check", "resource_type": "test", "attached_node": ROOT},
        },
        "sources": {
            SOURCE: {
                "name": "positions", "identifier": "mortgage", "database": "bank", "schema": "raw",
                "resource_type": "source",
            },
        },
        "unit_tests": {
            UNIT_TEST: {"name": "calculates", "resource_type": "unit_test", "depends_on": {"nodes": [ROOT]}},
        },
    }
    results = {
        "metadata": metadata.copy(),
        "args": {"which": "build", "profiles_dir": "/private/config"},
        "results": [
            {"unique_id": ROOT, "status": "skipped", "execution_time": 0.0},
            {"unique_id": STAGE, "status": "success", "execution_time": 0.31},
            {"unique_id": DATA_TEST, "status": "fail", "failures": 3, "message": "secret database error"},
            {"unique_id": UNIT_TEST, "status": "pass", "failures": 0},
        ],
    }
    return manifest, results


class DbtLineageTest(unittest.TestCase):
    def test_graph_uses_published_alias_and_keeps_test_diagnostics_private(self):
        manifest, results = artifacts()
        snapshot = import_artifacts(manifest, results, "postgres")
        graph = mart_lineage(snapshot, CONNECTION, "credit_positions")
        self.assertEqual(graph["target"]["id"], ROOT)
        self.assertEqual(graph["target"]["result"]["status"], "skipped")
        self.assertEqual([(node["id"], node["depth"]) for node in graph["upstream"]], [(STAGE, 1), (SOURCE, 2)])
        self.assertEqual(graph["upstream"][1]["relation"], "bank.raw.mortgage")
        self.assertIsNone(graph["upstream"][1]["result"])
        self.assertEqual(graph["edges"], [[STAGE, ROOT], [SOURCE, STAGE]])
        self.assertEqual({test["result"]["status"] for test in graph["tests"]}, {"pass", "fail"})
        self.assertEqual(next(test["result"]["failures"] for test in graph["tests"]
                              if test["id"] == DATA_TEST), 3)
        self.assertIsNone(mart_lineage(snapshot, CONNECTION, "risk_model"))
        self.assertIsNone(mart_lineage(snapshot, {**CONNECTION, "database": "other"}, "credit_positions"))
        self.assertIsNone(mart_lineage(snapshot, {**CONNECTION, "schema": "other"}, "credit_positions"))
        for secret in ("secret query", "secret database error", "/private/"):
            self.assertNotIn(secret, json.dumps([snapshot, graph]))

    def test_mismatched_invocations_compile_results_and_wrong_adapter_are_rejected(self):
        for change in ("invocation", "command", "adapter"):
            with self.subTest(change=change):
                manifest, results = artifacts()
                if change == "invocation":
                    results["metadata"]["invocation_id"] = NEXT_INVOCATION
                elif change == "command":
                    results["args"]["which"] = "compile"
                else:
                    manifest["metadata"]["adapter_type"] = "impala"
                with self.assertRaises(ValueError):
                    import_artifacts(manifest, results, "postgres")

    def test_cycles_and_models_omitted_from_run_do_not_create_false_success(self):
        manifest, results = artifacts()
        manifest["nodes"][STAGE]["depends_on"]["nodes"].append(ROOT)
        results["results"] = []
        graph = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        self.assertIsNone(graph["target"]["result"])
        self.assertEqual(len(graph["upstream"]), 2)

    def test_skipped_model_shows_the_failed_upstream_test_and_its_path(self):
        manifest, results = artifacts()
        manifest["nodes"][DATA_TEST]["attached_node"] = STAGE
        unrelated = "model.bank.other"
        manifest["nodes"][unrelated] = {
            "name": "other", "alias": "other", "database": "bank", "schema": "risk", "resource_type": "model",
        }
        results["results"].append({"unique_id": unrelated, "status": "error"})
        graph = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        incident = graph["incident"]
        self.assertEqual(incident["status"], "blocked")
        self.assertEqual([finding["id"] for finding in incident["findings"]], [DATA_TEST])
        self.assertEqual(incident["findings"][0]["path"], ["bank.risk.stage", "bank.risk.credit_positions"])
        self.assertEqual(incident["findings"][0]["failures"], 3)

    def test_published_model_with_failed_test_is_distinct_from_a_skipped_build(self):
        manifest, results = artifacts()
        skipped = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        self.assertEqual(skipped["incident"]["status"], "skipped")
        self.assertEqual(skipped["incident"]["findings"], [])
        results["results"][0]["status"] = "success"
        built = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        self.assertEqual(built["incident"]["status"], "quality_failed")
        self.assertEqual(built["incident"]["findings"][0]["id"], DATA_TEST)
        results["results"][2]["status"] = "pass"
        self.assertIsNone(mart_lineage(import_artifacts(manifest, results, "postgres"),
                                      CONNECTION, "credit_positions")["incident"])

    def test_failed_unit_test_can_block_its_model_and_no_result_is_uncertain(self):
        manifest, results = artifacts()
        results["results"][-1]["status"] = "fail"
        graph = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        self.assertEqual(graph["incident"]["status"], "blocked")
        self.assertEqual([finding["id"] for finding in graph["incident"]["findings"]], [UNIT_TEST])
        results["results"] = results["results"][1:]
        graph = mart_lineage(import_artifacts(manifest, results, "postgres"), CONNECTION, "credit_positions")
        self.assertEqual(graph["incident"]["status"], "not_run")


class DbtWorkspaceTest(unittest.TestCase):
    def test_upload_and_profile_are_scoped_to_own_connection_and_newest_run(self):
        with TemporaryDirectory() as place, create_server(0, Path(place) / "app.sqlite3") as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                self.exercise_import(server.server_port, server.state.path)
            finally:
                server.shutdown()
                worker.join()

    def exercise_import(self, port, db_path):
        def call(path, body, cookie=None):
            headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = cookie
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
                connection.request("POST", "/api/" + path, json.dumps(body), headers)
                response = connection.getresponse()
                return response.status, response.getheader("Set-Cookie"), json.loads(response.read())

        def signup(name):
            status, cookie, _ = call("signup", {"username": name, "password": "test-passphrase-2026"})
            self.assertEqual(status, 201)
            return cookie.split(";", 1)[0]

        owner, other = signup("dbt_owner"), signup("dbt_other")
        _, _, connection = call("connections", CONNECTION, owner)
        selector = {"id": connection["id"], "table": "credit_positions"}
        manifest, results = artifacts()
        manifest["nodes"][ROOT]["compiled_code"] = "secret query" * 2048
        upload = {"id": connection["id"], "manifest": manifest, "run_results": results}
        self.assertEqual(call("dbt/import", upload, other)[0], 404)
        self.assertEqual(call("dbt/import", upload, owner)[0], 201)
        self.assertEqual(call("dbt/import", upload, owner)[0], 200)
        self.assertEqual(call("dbt/lineage", selector, other)[0], 404)
        newer = artifacts(NEXT_INVOCATION, "2026-12-05T06:30:00Z")
        self.assertEqual(call("dbt/import", {**upload, "manifest": newer[0], "run_results": newer[1]}, owner)[0], 201)
        self.assertEqual(call("dbt/import", {**upload, "manifest": newer[0]}, owner)[0], 400)
        self.assertEqual(call("dbt/import", upload, owner)[0], 409)
        status, _, graph = call("dbt/lineage", selector, owner)
        self.assertEqual((status, graph["invocation_id"]), (200, NEXT_INVOCATION))
        self.assertEqual(graph["incident"]["status"], "skipped")
        with patch("dataguard.workspace.profile_table", return_value={"columns": []}):
            self.assertEqual(call("profile", selector, owner)[2]["dbt_lineage"], graph)
        with closing(sqlite3.connect(db_path)) as db:
            dump = "\n".join(db.iterdump())
            self.assertNotIn("secret query", dump)
            self.assertNotIn("secret database error", dump)
        self.assertEqual(call("connections/delete", selector, owner)[0], 200)
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dbt_lineage").fetchone()[0], 0)


class DbtMonitorTest(unittest.TestCase):
    def setUp(self):
        place = TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.db_path = Path(place.name) / "app.sqlite3"
        self.state = State(self.db_path)
        _, token = self.state.authenticate({"username": "monitor", "password": "test-passphrase-2026"}, True)
        self.owner = self.state.user(token)[0]
        self.profile = self.state.add_connection(self.owner, CONNECTION)
        self.arguments = ["--state", str(self.db_path), "--owner", "monitor",
                          "--connection", "Risk mart", "--dbt", "/local/dbt"]

    def test_imports_failed_build_without_changing_its_exit_status(self):
        paths = []

        def fake_build(command, **_):
            self.assertEqual(command[:4], ["/local/dbt", "build", "--select", "risk_model"])
            folder = Path(command[command.index("--target-path") + 1])
            self.assertTrue(folder.is_absolute())
            paths.append(folder)
            for name, value in zip(("manifest.json", "run_results.json"), artifacts(), strict=True):
                (folder / name).write_text(json.dumps(value))
            return CompletedProcess(command, 1)

        with patch("dataguard.dbt_monitor.subprocess.run", side_effect=fake_build), redirect_stderr(StringIO()):
            status = dbt_monitor([*self.arguments, "--", "--select", "risk_model"])
        self.assertEqual(status, 1)
        report = self.state.dbt_report(self.owner, self.profile, "credit_positions")
        self.assertEqual(report["invocation_id"], INVOCATION)
        self.assertEqual(report["target"]["result"]["status"], "skipped")
        self.assertFalse(paths[0].exists())

    def test_missing_artifact_pair_never_overwrites_previous_run(self):
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(*artifacts(), "postgres"))
        with redirect_stderr(StringIO()) as stderr:
            for child_code, expected in ((2, 2), (0, 3)):
                with patch("dataguard.dbt_monitor.subprocess.run", return_value=CompletedProcess([], child_code)):
                    self.assertEqual(dbt_monitor(self.arguments), expected)
        self.assertIn("артефакты", stderr.getvalue().lower())
        self.assertEqual(self.state.dbt_report(self.owner, self.profile, "credit_positions")["invocation_id"], INVOCATION)

    def test_bad_owner_or_target_override_is_rejected_before_start(self):
        bad_owner = [*self.arguments]
        bad_owner[bad_owner.index("--owner") + 1] = "other"
        with patch("dataguard.dbt_monitor.subprocess.run") as child, redirect_stderr(StringIO()):
            self.assertEqual(dbt_monitor(bad_owner), 2)
            with self.assertRaises(SystemExit) as caught:
                dbt_monitor([*self.arguments, "--", "--target-path=/shared"])
            self.assertEqual(caught.exception.code, 2)
        child.assert_not_called()

    def test_build_for_another_schema_leaves_the_linked_connection_intact(self):
        manifest, results = artifacts()
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(manifest, results, "postgres"))
        manifest, results = artifacts(NEXT_INVOCATION, "2026-12-05T06:30:00Z")
        manifest["nodes"][ROOT]["schema"] = manifest["nodes"][STAGE]["schema"] = "other"

        def fake_build(command, **_):
            folder = Path(command[command.index("--target-path") + 1])
            for name, value in zip(("manifest.json", "run_results.json"), (manifest, results), strict=True):
                (folder / name).write_text(json.dumps(value))
            return CompletedProcess(command, 0)

        with patch("dataguard.dbt_monitor.subprocess.run", side_effect=fake_build), redirect_stderr(StringIO()):
            self.assertEqual(dbt_monitor(self.arguments), 3)
        self.assertEqual(self.state.dbt_report(self.owner, self.profile, "credit_positions")["invocation_id"], INVOCATION)

    def test_build_history_confirms_recovery_only_when_the_same_test_passes(self):
        manifest, results = artifacts()
        manifest["nodes"][DATA_TEST]["attached_node"] = STAGE
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(manifest, results, "postgres"))

        manifest, results = artifacts(NEXT_INVOCATION, "2026-12-05T05:34:30Z")
        manifest["nodes"][DATA_TEST]["attached_node"] = STAGE
        results["args"]["which"] = "run"
        results["results"][0]["status"] = "success"
        results["results"] = results["results"][:2]
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(manifest, results, "postgres"))
        pending = self.state.dbt_report(self.owner, self.profile, "credit_positions")["history"]
        self.assertEqual([entry["status"] for entry in pending], ["awaiting_checks", "blocked"])

        manifest, results = artifacts(str(uuid4()), "2026-12-05T05:40:00Z")
        manifest["nodes"][DATA_TEST]["attached_node"] = STAGE
        results["results"][0]["status"] = "success"
        results["results"][2].update(status="pass", failures=0)
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(manifest, results, "postgres"))
        reopened = State(self.db_path)
        latest = reopened.dbt_report(self.owner, self.profile, "credit_positions")
        self.assertEqual([entry["status"] for entry in latest["history"]], ["restored", "awaiting_checks", "blocked"])
        self.assertEqual(latest["history"][0]["recovery_seconds"], 600)
        self.assertEqual(latest["history"][0]["recovered_from"], INVOCATION)
        self.assertEqual(latest["history"][2]["finding"], "risk_check")
        self.assertIsNone(reopened.dbt_report(99, self.profile, "credit_positions"))

    def test_build_history_retains_recent_runs_and_is_removed_with_connection(self):
        for day in range(1, 16):
            manifest, results = artifacts(str(uuid4()), f"2026-11-{day:02d}T06:00:00Z")
            self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(manifest, results, "postgres"))
        history = self.state.dbt_report(self.owner, self.profile, "credit_positions")["history"]
        self.assertEqual(len(history), 12)
        self.assertTrue(history[0]["generated_at"].startswith("2026-11-15"))
        self.assertTrue(history[-1]["generated_at"].startswith("2026-11-04"))
        self.state.connection(self.owner, self.profile["id"], remove=True)
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dbt_lineage_history").fetchone()[0], 0)

    def test_archived_invocation_cannot_be_replaced_with_a_changed_timestamp(self):
        self.state.save_dbt_lineage(self.owner, self.profile, import_artifacts(*artifacts(), "postgres"))
        for invocation, day in ((NEXT_INVOCATION, 6), (INVOCATION, 7)):
            manifest, results = artifacts(invocation, f"2026-12-0{day}T06:00:00Z")
            snapshot = import_artifacts(manifest, results, "postgres")
            if invocation == INVOCATION:
                with self.assertRaises(RequestError) as caught:
                    self.state.save_dbt_lineage(self.owner, self.profile, snapshot)
                self.assertEqual(caught.exception.status, 409)
            else:
                self.state.save_dbt_lineage(self.owner, self.profile, snapshot)


if __name__ == "__main__":
    unittest.main()
