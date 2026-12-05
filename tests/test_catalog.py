import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dataguard.catalog import main
from dataguard.table_checks import connect


CATALOG = """
[[datasets]]
id = "loans"
product = "Кредиты"
engine = "greenplum"
table = "loan_movements"
day_column = "business_date"
day_kind = "iso-string"
mean_columns = ["amount_minor"]

[[datasets]]
id = "deposits"
product = "Вклады"
engine = "impala"
table = "deposit_movements"
day_column = "business_date"
day_kind = "iso-string"
mean_columns = ["amount_minor"]
"""


class CatalogTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.catalog = root / "bank.toml"
        self.catalog.write_text(CATALOG)
        self.history = root / "history.sqlite3"
        self.source = root / "source.sqlite3"
        target = date(2026, 12, 4)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript("""
                CREATE TABLE loan_movements (business_date TEXT, amount_minor INTEGER);
                CREATE TABLE deposit_movements (business_date TEXT, amount_minor INTEGER);
            """)
            dates = [((target - timedelta(days=offset)).isoformat(), 100) for offset in range(90, 0, -1)]
            for table in ("loan_movements", "deposit_movements"):
                db.executemany(f"INSERT INTO {table} VALUES (?, ?)", dates)
            db.execute("INSERT INTO loan_movements VALUES (?, ?)", (target.isoformat(), 900))
            db.execute("INSERT INTO deposit_movements VALUES (?, ?)", (target.isoformat(), 100))

    def run_check(self, connector):
        output = io.StringIO()
        with patch("dataguard.catalog.connect", side_effect=connector), redirect_stdout(output):
            status = main([
                "check", "--catalog", str(self.catalog), "--date", "2026-12-04",
                "--history-db", str(self.history),
            ])
        return status, json.loads(output.getvalue()) if output.getvalue() else None

    def read_history(self, dataset, day="2026-12-04", limit=20):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main([
                "history", "--history-db", str(self.history), "--dataset", dataset,
                "--date", day, "--limit", str(limit),
            ])
        self.assertEqual(status, 0)
        return json.loads(output.getvalue())

    def test_batch_runs_read_only_and_keeps_repeated_observations(self):
        def read_only(engine):
            return sqlite3.connect(f"{self.source.as_uri()}?mode=ro", uri=True)

        first_status, first = self.run_check(read_only)
        second_status, second = self.run_check(read_only)
        self.assertEqual((first_status, second_status), (1, 1))
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual([
            (entry["dataset_id"], entry["product"], entry["report"]["status"])
            for entry in first["observations"]
        ], [("loans", "Кредиты", "anomaly"), ("deposits", "Вклады", "ok")])
        history = self.read_history("loans")
        self.assertEqual([entry["run_id"] for entry in history], [second["run_id"], first["run_id"]])
        self.assertEqual(self.read_history("loans", limit=1), history[:1])
        self.assertEqual(self.read_history("loans", day="2026-12-03"), [])
        self.assertEqual(history[0]["report"]["signals"][1]["observed"], 900)

    def test_unavailable_source_does_not_skip_other_tables_or_save_credentials(self):
        def fail_one(engine):
            if engine == "greenplum":
                raise OSError("private connection string")
            return sqlite3.connect(f"{self.source.as_uri()}?mode=ro", uri=True)

        status, batch = self.run_check(fail_one)
        self.assertEqual(status, 2)
        self.assertEqual([entry["report"]["status"] for entry in batch["observations"]], ["error", "ok"])
        self.assertNotIn("private connection string", json.dumps(self.read_history("loans")))
        self.assertEqual(self.read_history("deposits")[0]["report"]["status"], "ok")

    def test_duplicate_dataset_fails_before_reading_sources_or_creating_history(self):
        self.catalog.write_text(CATALOG.replace('id = "deposits"', 'id = "loans"'))
        with redirect_stderr(io.StringIO()):
            status, batch = self.run_check(lambda engine: self.fail("unexpected connection"))
        self.assertEqual((status, batch), (2, None))
        self.assertFalse(self.history.exists())


class ImpalaTest(unittest.TestCase):
    def test_impala_adapter_uses_verified_tls_and_ldap_parameters(self):
        env = {
            "DATAGUARD_IMPALA_HOST": "impala.example",
            "DATAGUARD_IMPALA_AUTH": "LDAP",
            "DATAGUARD_IMPALA_USER": "observer",
            "DATAGUARD_IMPALA_PASSWORD": "fake-secret",
            "DATAGUARD_IMPALA_CA_CERT": "/configured/bank-ca.pem",
        }
        with (
            patch.dict("os.environ", env, clear=True),
            patch("dataguard.table_checks.import_module") as loader,
        ):
            self.assertIs(connect("impala"), loader.return_value.connect.return_value)
        loader.assert_called_once_with("impala.dbapi")
        config = loader.return_value.connect.call_args.kwargs
        self.assertEqual(config["host"], "impala.example")
        self.assertEqual(config["port"], 21050)
        self.assertEqual(config["auth_mechanism"], "LDAP")
        self.assertEqual(config["user"], "observer")
        self.assertEqual(config["password"], "fake-secret")
        self.assertEqual(config["ca_cert"], "/configured/bank-ca.pem")
        self.assertTrue(config["use_ssl"])
        self.assertTrue(config["verify_cert"])
