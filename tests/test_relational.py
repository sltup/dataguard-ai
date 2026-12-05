import os
import sqlite3
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from sqlalchemy.dialects import mssql, mysql, oracle

from dataguard.relational import RelationalReader, sample_statement, sqlalchemy_engine
from dataguard.table_source import list_tables, profile_mart_history, profile_table, validate_connection


TARGET = date(2026, 12, 4)


class SQLCompilerTest(unittest.TestCase):
    def test_limit_and_identifier_quoting_use_the_selected_dialect(self):
        columns = [("Order Amount", "numeric"), ("Product Type", "text"), ("Raw", "BLOB")]
        for dialect, limit_clause, quoted_relation in (
            (mysql.dialect(), "LIMIT 11", "`Analytics Mart`"),
            (mssql.dialect(), "TOP 11", "[Analytics Mart]"),
            (oracle.dialect(), "FETCH FIRST 11 ROWS ONLY", '"Analytics Mart"'),
        ):
            with self.subTest(dialect=dialect.name):
                statement = sample_statement(dialect.name, "mart", "Analytics Mart", columns, 11)
                sql = str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
                self.assertIn(limit_clause, sql)
                self.assertIn(quoted_relation, sql)
                self.assertIn("IS NULL", sql)
                self.assertIn("513", sql)

    def test_mysql_metadata_needs_only_read_access_to_view(self):
        connection = MagicMock()
        connection.dialect.name = "mysql"
        connection.execute.return_value.__enter__.return_value = [
            ("business_date", "date"), ("period_start", "datetime"), ("comment", "longtext"),
        ]
        with patch("dataguard.relational.sa.inspect") as inspect:
            inspector = inspect.return_value
            inspector.get_columns.side_effect = AssertionError("SHOW CREATE VIEW requires SHOW VIEW")
            reader = RelationalReader(connection, "bank")
            self.assertEqual(reader.columns("customers_mart"), [
                ("business_date", "date"), ("period_start", "timestamp"), ("comment", "text"),
            ])
        query = connection.execute.call_args.args[0]
        self.assertIn("information_schema", str(query))
        self.assertEqual(set(query.compile().params.values()), {"bank", "customers_mart"})

    def test_unlisted_extra_dialect_is_rejected(self):
        settings = {
            "label": "Another database", "engine": "sqlalchemy", "dialect": "db2+ibm_db",
            "host": "db.example", "port": 50000, "database": "bank", "schema": "mart", "username": "reader",
        }
        with patch.dict(os.environ, {"DATAGUARD_EXTRA_DIALECTS": ""}):
            with self.assertRaises(ValueError):
                validate_connection(settings)
        with patch.dict(os.environ, {"DATAGUARD_EXTRA_DIALECTS": "db2+ibm_db"}):
            self.assertEqual(validate_connection(settings)["dialect"], "db2+ibm_db")


class SQLiteAdapterTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        folder = self.root / "analyst"
        folder.mkdir()
        self.file = folder / "bank dashboard.sqlite3"
        with closing(sqlite3.connect(self.file)) as db, db:
            db.executescript("""
                CREATE TABLE "Daily Loans" (business_date DATE, product_type TEXT, principal NUMERIC, details BLOB);
                CREATE VIEW "Loan Mart" AS SELECT * FROM "Daily Loans";
            """)
            for offset in range(1, 91):
                row = ((TARGET - timedelta(days=offset)).isoformat(), "mortgage", 100, b"private-raw")
                db.executemany('INSERT INTO "Daily Loans" VALUES (?, ?, ?, ?)', [row, row])
            db.executemany('INSERT INTO "Daily Loans" VALUES (?, ?, ?, ?)', [
                (TARGET.isoformat(), "mortgage", 900, None),
                (TARGET.isoformat(), "mortgage", 900, None),
                (TARGET.isoformat(), "mortgage", 900, None),
            ])
        environment = patch.dict(os.environ, {"DATAGUARD_SQLITE_ROOT": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        self.profile = validate_connection({"label": "SQLite demo", "engine": "sqlite", "database": self.file.name})
        self.profile["_owner"] = "analyst"

    def test_profile_and_history_work_on_a_view_with_quotes_and_date_types(self):
        self.assertIn("Loan Mart", list_tables(self.profile, "")["tables"])
        report = profile_table(self.profile, "", "Loan Mart", 100)
        self.assertEqual(report["mart"]["product_id"], "mortgage")
        self.assertEqual(report["sample"]["rows"], 100)
        self.assertTrue(report["sample"]["limited"])
        self.assertNotIn("private-raw", repr(report))
        history = profile_mart_history(
            self.profile, "", table="Loan Mart", day_column="business_date", target=TARGET,
            mean_column="principal", history_days=90,
        )
        self.assertEqual([metric["observed"] for metric in history["signals"]], [3, 900])
        self.assertEqual([metric["status"] for metric in history["signals"]], ["anomaly", "anomaly"])

    def test_loan_mart_report_includes_psk_comparison_from_source_rows(self):
        with closing(sqlite3.connect(self.file)) as db, db:
            db.executescript("""
                CREATE TABLE "Risk Mart" (product_type TEXT, psk_percent NUMERIC, psk_category_code TEXT,
                                          lender_type TEXT, contract_date DATE, psk_applicable BOOLEAN);
                INSERT INTO "Risk Mart" VALUES
                    ('consumer loan', 30.125, 'demo_bank_consumer', 'bank', '2026-12-04', 1),
                    ('consumer loan', 30.126, 'demo_bank_consumer', 'bank', '2026-12-04', 1);
            """)
        source = Path(__file__).resolve().parents[1] / "configs" / "psk.example.toml"
        with patch.dict(os.environ, {"DATAGUARD_PSK_REFERENCE": str(source)}):
            report = profile_table(self.profile, "", "Risk Mart", 100)
        self.assertEqual(report["mart"]["product_id"], "consumer_loan")
        self.assertEqual(report["psk"]["counts"]["within_limit"], 1)
        self.assertEqual(report["psk"]["counts"]["above_limit"], 1)

    def test_sqlite_is_read_only_and_confined_to_owner_directory(self):
        from sqlalchemy.exc import OperationalError
        engine = sqlalchemy_engine(self.profile, "")
        try:
            with engine.connect() as connection:
                with self.assertRaises(OperationalError):
                    connection.exec_driver_sql("CREATE TABLE forbidden (x INTEGER)")
        finally:
            engine.dispose()
        with self.assertRaises(ValueError):
            sqlalchemy_engine(self.profile | {"_owner": "outsider"}, "")
        with self.assertRaises(ValueError):
            validate_connection({"label": "Traversal", "engine": "sqlite", "database": "../bank.sqlite3"})
