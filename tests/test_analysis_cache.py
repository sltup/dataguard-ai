import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from dataguard.analysis_jobs import AnalysisJobError, AnalysisJobs
from dataguard.workspace import State


REQUEST = {"table": "reporting", "metric": "revenue", "date": "2026-09-30", "as_of": "2026-10-15T12:00:00+03:00"}
REPORT = {"coverage": {"previous": 3200}, "signals": []}


class AnalysisCacheTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.state = State(Path(root.name) / "workspace.sqlite3")
        self.owner = self.account("analyst_one")

    def account(self, username):
        _, token = self.state.authenticate({"username": username, "password": "cache-pilot-password"}, True)
        return self.state.user(token)[0]

    def source(self, owner=None, *, content_hash="b" * 64, engine="duckdb"):
        owner = self.owner if owner is None else owner
        connection = self.state.add_connection(owner, {
            "label": "Analytics", "engine": engine, "auth": "LOCAL", "schema": "main",
            "_sandbox_key": uuid4().hex, "_excel_sha256": content_hash, "_excel_import_version": "xlsx-v1",
        })
        return self.state.connection(owner, connection["id"])

    def wait_result(self, jobs, owner, job_id):
        finished = time.monotonic() + 4
        while time.monotonic() < finished:
            job = jobs.get(owner, job_id)
            if job["status"] in {"succeeded", "failed"}:
                self.assertEqual(job["status"], "succeeded", job)
                return job
            time.sleep(0.01)
        self.fail("Analysis did not finish.")

    def test_replaced_file_rejects_stale_submission_and_cached_retry(self):
        old = self.source()
        jobs = AnalysisJobs(self.state, Mock(return_value=REPORT))
        self.addCleanup(jobs.close)
        job = jobs.submit(self.owner, old, uuid4().hex, REQUEST, "")
        self.wait_result(jobs, self.owner, job["id"])
        with self.state.transaction() as db:
            profile = json.loads(db.execute("SELECT profile FROM connections").fetchone()[0])
            profile.update(_sandbox_key=uuid4().hex, _excel_sha256="c" * 64)
            db.execute("UPDATE connections SET profile=?", (json.dumps(profile),))
            db.execute("UPDATE analysis_jobs SET status='failed'")
        with self.assertRaises(AnalysisJobError):
            jobs.submit(self.owner, old, uuid4().hex, REQUEST, "")
        with self.assertRaises(AnalysisJobError):
            jobs.retry(self.owner, job["id"], "")

    def test_duplicates_waiting_in_queue_reuse_result_across_restart(self):
        first_source = self.source()
        copied_source = self.source()
        entered, unblock = threading.Event(), threading.Event()

        def analyze(*args):
            entered.set()
            if not unblock.wait(4):
                raise RuntimeError("Test did not release its worker.")
            return REPORT

        work = Mock(side_effect=analyze)
        first = AnalysisJobs(self.state, work)
        try:
            original = first.submit(self.owner, first_source, uuid4().hex, REQUEST, "")
            self.assertTrue(entered.wait(4))
            queued = first.submit(self.owner, copied_source, uuid4().hex, {
                **REQUEST, "as_of": "2026-10-15T09:00:00Z",
            }, "")
            self.assertEqual(queued["status"], "queued")
            unblock.set()
            computed = self.wait_result(first, self.owner, original["id"])
            self.assertFalse(computed["cached"])
            self.assertGreaterEqual(computed["timing"]["run_ms"], 0)
            self.assertTrue(self.wait_result(first, self.owner, queued["id"])["cached"])
        finally:
            unblock.set()
            first.close()
        later = AnalysisJobs(self.state, work)
        try:
            self.assertEqual(later.get(self.owner, original["id"])["timing"], computed["timing"])
            restored = later.submit(self.owner, copied_source, uuid4().hex, REQUEST, "")
            self.assertEqual(restored["status"], "succeeded")
            self.assertTrue(restored["cached"])
            self.assertEqual(restored["timing"], {"queue_wait_ms": 0, "run_ms": None, "wait_reason": None})
            self.assertEqual(later.get(self.owner, restored["id"])["result"], REPORT)
            self.assertEqual(work.call_count, 1)
            with self.state.transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calculation_results").fetchone()[0], 1)
        finally:
            later.close()

    def test_cache_scopes_account_input_cutoff_and_algorithm_version(self):
        first_source = self.source()
        second_owner = self.account("analyst_two")
        second_source = self.source(second_owner)
        new_version = self.source(content_hash="c" * 64)
        work = Mock(return_value=REPORT)
        jobs = AnalysisJobs(self.state, work)
        try:
            for owner, source, request in (
                (self.owner, first_source, REQUEST),
                (second_owner, second_source, REQUEST),
                (self.owner, new_version, REQUEST),
                (self.owner, first_source, {**REQUEST, "as_of": "2026-10-16T09:00:00Z"}),
            ):
                job = jobs.submit(owner, source, uuid4().hex, request, "")
                self.assertFalse(self.wait_result(jobs, owner, job["id"])["cached"])
            with patch("dataguard.analysis_jobs.REPORT_VERSION", "monthly-cohort-v2"):
                job = jobs.submit(self.owner, first_source, uuid4().hex, REQUEST, "")
                self.assertFalse(self.wait_result(jobs, self.owner, job["id"])["cached"])
            self.assertEqual(work.call_count, 5)
            with self.state.transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calculation_results").fetchone()[0], 2)
        finally:
            jobs.close()

    def test_external_source_always_executes_but_identical_payloads_share_storage(self):
        source = self.source(engine="postgres")
        work = Mock(return_value=REPORT)
        jobs = AnalysisJobs(self.state, work)
        try:
            for _ in range(2):
                job = jobs.submit(self.owner, source, uuid4().hex, REQUEST, "transient-password")
                self.assertFalse(self.wait_result(jobs, self.owner, job["id"])["cached"])
            self.assertEqual(work.call_count, 2)
            with self.state.transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calculation_results").fetchone()[0], 1)
        finally:
            jobs.close()

    def test_existing_reports_are_migrated_without_losing_their_history(self):
        job_id = uuid4().hex
        with self.state.transaction() as db:
            db.execute("""
                CREATE TABLE analysis_jobs (
                    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, connection_id INTEGER,
                    connection_label TEXT NOT NULL, request_key TEXT NOT NULL, request TEXT NOT NULL,
                    version TEXT NOT NULL, status TEXT NOT NULL, created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL, result TEXT, error TEXT, UNIQUE(user_id, request_key)
                )
            """)
            db.execute("""
                INSERT INTO analysis_jobs (
                    id, user_id, connection_label, request_key, request, version, status, created_at, updated_at, result
                ) VALUES (?, ?, 'QA', ?, '{}', 'monthly-cohort-v1', 'succeeded', 0, 0, '{"signals":[]}')
            """, (job_id, self.owner, job_id))
        reopened = AnalysisJobs(self.state, Mock())
        try:
            saved = reopened.get(self.owner, job_id)
            self.assertEqual(saved["result"], {"signals": []})
            self.assertEqual(saved["timing"], {"queue_wait_ms": None, "run_ms": None, "wait_reason": None})
            with self.state.transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calculation_results").fetchone()[0], 1)
                self.assertIsNone(db.execute("SELECT result FROM analysis_jobs WHERE id = ?", (job_id,)).fetchone()[0])
        finally:
            reopened.close()
