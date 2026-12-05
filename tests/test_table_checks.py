import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import date, timedelta
from unittest.mock import patch

from dataguard.table_checks import (
    TableCheck,
    check_table,
    connect_hive,
    main,
    profile_query,
)


TARGET = date(2026, 12, 4)
HISTORY_DAYS = 45


class TableChecksTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE loan_movements (business_date TEXT, contract_id TEXT, amount_minor INTEGER)"
        )

    def populate(self, target_rows):
        for offset in range(1, HISTORY_DAYS + 1):
            day = (TARGET - timedelta(days=offset)).isoformat()
            self.db.executemany(
                "INSERT INTO loan_movements VALUES (?, ?, ?)",
                [(day, "L-1", 1_000), (day, "L-2", 1_000)],
            )
        self.db.executemany(
            "INSERT INTO loan_movements VALUES (?, ?, ?)",
            [(TARGET.isoformat(), contract, amount) for contract, amount in target_rows]
            + [((TARGET + timedelta(days=1)).isoformat(), None, 100_000)],
        )

    def config(self, **overrides):
        return TableCheck(**{
            "table": "loan_movements",
            "day_column": "business_date",
            "target": TARGET,
            "history_days": HISTORY_DAYS,
            "day_kind": "iso-string",
            "null_columns": ("contract_id",),
            "mean_columns": ("amount_minor",),
            **overrides,
        })

    def test_end_to_end_flags_abnormal_metrics_in_one_read(self):
        self.populate([(None, 5_000), (None, 5_000), ("L-2", 5_000)])
        statements = []
        self.db.set_trace_callback(statements.append)
        for engine in ("greenplum", "hive", "impala"):
            with self.subTest(engine=engine):
                statements.clear()
                report = check_table(self.db, engine, self.config())
                self.assertEqual(len(statements), 1)
                self.assertTrue(statements[0].startswith("SELECT"))
                self.assertEqual(report["status"], "anomaly")
                signals = {signal["metric"]: signal for signal in report["signals"]}
                for metric, observed, center in (
                    ("row_count", 3, 2),
                    ("null_rate:contract_id", 2 / 3, 0),
                    ("mean:amount_minor", 5_000, 1_000),
                ):
                    self.assertEqual(signals[metric]["observed"], observed)
                    self.assertEqual(signals[metric]["baseline_median"], center)
                    self.assertAlmostEqual(signals[metric]["p_value"], 1 / 31)

    def test_entirely_empty_history_cannot_establish_a_baseline(self):
        report = check_table(self.db, "hive", self.config())
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["signals"][0]["status"], "insufficient_history")

    def test_equal_held_out_scores_are_counted(self):
        self.populate([("L-1", 1_000), ("L-2", 1_000)])
        report = check_table(self.db, "greenplum", self.config())
        self.assertEqual(report["status"], "ok")
        self.assertTrue(all(signal["p_value"] == 1 for signal in report["signals"]))

    def test_empty_day_has_zero_rows_but_no_ratio_or_mean(self):
        self.populate([])
        report = check_table(self.db, "hive", self.config())
        rows, null_rate, mean = report["signals"]
        self.assertEqual(rows["observed"], 0)
        self.assertEqual(rows["status"], "anomaly")
        self.assertIsNone(null_rate["observed"])
        self.assertIsNone(mean["observed"])
        self.assertEqual(null_rate["status"], "unavailable")
        self.assertEqual(mean["status"], "unavailable")

    def test_unavailable_metric_is_visible_when_row_count_passes(self):
        self.populate([("L-1", None), ("L-2", None)])
        report = check_table(self.db, "hive", self.config())
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["signals"][2]["status"], "unavailable")

    def test_short_history_cannot_support_requested_alpha(self):
        self.populate([("L-1", 99_999)])
        report = check_table(self.db, "greenplum", self.config(alpha=0.01))
        self.assertEqual(report["status"], "inconclusive")
        self.assertTrue(all(
            signal["status"] == "insufficient_history" for signal in report["signals"]
        ))

    def test_same_weekday_excludes_other_days(self):
        for offset in range(1, 316):
            day = (TARGET - timedelta(days=offset)).isoformat()
            self.db.executemany(
                "INSERT INTO loan_movements VALUES (?, ?, ?)",
                [(day, "L-1", 1_000)] * (1 if offset % 7 == 0 else 3),
            )
        self.db.execute("INSERT INTO loan_movements VALUES (?, 'L-1', 1000)", (TARGET.isoformat(),))
        report = check_table(self.db, "hive", self.config(history_days=315, same_weekday=True))
        self.assertEqual(report["signals"][0]["baseline_median"], 1)
        self.assertEqual(report["signals"][0]["calibration_days"], 30)

    def test_schema_date_literals_and_identifier_validation(self):
        spec = self.config(table="bank.loans", day_kind="date")
        for engine, quote in (("greenplum", '"'), ("hive", "`"), ("impala", "`")):
            query = profile_query(engine, spec)
            self.assertIn(f"FROM {quote}bank{quote}.{quote}loans{quote}", query)
            self.assertIn(f"{quote}business_date{quote} <= DATE '2026-12-04'", query)
        with self.assertRaises(ValueError):
            profile_query("hive", self.config(table="bank.loan; DROP TABLE loan"))
        with self.assertRaises(ValueError):
            profile_query("hive", self.config(day_column="business_date OR 1=1"))


class CommandTest(unittest.TestCase):
    def test_cli_prints_json_and_returns_anomaly_exit_code(self):
        argv = [
            "--engine", "greenplum", "--table", "bank.loans",
            "--day-column", "business_date", "--date", "2026-12-04",
        ]
        output = io.StringIO()
        with (
            patch("dataguard.table_checks.connect") as connect,
            redirect_stdout(output),
        ):
            cursor = connect.return_value.cursor.return_value
            cursor.fetchall.return_value = [
                (TARGET - timedelta(days=i), 100) for i in range(1, 91)
            ] + [(TARGET, 900)]
            self.assertEqual(main(argv), 1)
            connect.return_value.close.assert_called_once()
            cursor.close.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())["status"], "anomaly")

    def test_invalid_identifier_fails_before_connect(self):
        with patch("dataguard.table_checks.connect") as connect, redirect_stderr(io.StringIO()):
            status = main([
                "--engine", "greenplum", "--table", "bad table",
                "--day-column", "business_date", "--date", "2026-12-04",
            ])
        self.assertEqual(status, 2)
        connect.assert_not_called()

    def test_hive_rejects_an_invalid_default_database_before_opening_a_session(self):
        env = {
            "DATAGUARD_HIVE_HOST": "hive.example",
            "DATAGUARD_HIVE_USER": "observer",
            "DATAGUARD_HIVE_DATABASE": "bank` prod",
        }
        with (
            patch.dict("os.environ", env, clear=True),
            patch("dataguard.table_checks.import_module") as loader,
        ):
            with self.assertRaises(ValueError):
                connect_hive()
            loader.assert_not_called()

    def test_hive_parameters_are_loaded_from_environment(self):
        env = {
            "DATAGUARD_HIVE_HOST": "hive.example",
            "DATAGUARD_HIVE_PORT": "10001",
            "DATAGUARD_HIVE_USER": "observer",
            "DATAGUARD_HIVE_AUTH": "LDAP",
            "DATAGUARD_HIVE_PASSWORD": "fake-secret",
            "DATAGUARD_HIVE_DATABASE": "bank",
        }
        with patch.dict("os.environ", env, clear=True), patch("dataguard.table_checks.import_module") as loader:
            connect_hive()
        loader.assert_called_once_with("pyhive.hive")
        loader.return_value.Connection.assert_called_once_with(
            host="hive.example", port=10001, username="observer",
            auth="LDAP", password="fake-secret", database="bank",
        )


if __name__ == "__main__":
    unittest.main()
