import sqlite3
import unittest
from contextlib import contextmanager, closing
from datetime import date, timedelta
from unittest.mock import patch

from dataguard.table_source import profile_mart_history


TARGET = date(2026, 12, 4)
PROFILE = {"engine": "postgres", "schema": "main"}


class MartHistoryTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE "Retail Loans" ("Business Date" TEXT, "Amount" INTEGER, "Product Id" TEXT)')
        for offset in range(1, 91):
            day = (TARGET - timedelta(days=offset)).isoformat()
            self.db.executemany('INSERT INTO "Retail Loans" VALUES (?, ?, ?)', [(day, 100, "loan")] * 2)
        tomorrow = (TARGET + timedelta(days=1)).isoformat()
        self.db.execute('INSERT INTO "Retail Loans" VALUES (?, ?, ?)', (tomorrow, 99_999, None))

    @contextmanager
    def source(self, profile, password):
        with closing(self.db.cursor()) as cursor:
            yield cursor

    def check(self, **overrides):
        settings = dict(
            table="Retail Loans", day_column="Business Date", target=TARGET, history_days=90,
            null_column="Product Id", mean_column="Amount",
        )
        with (
            patch("dataguard.table_source.source_cursor", side_effect=self.source),
            patch("dataguard.table_source.read_columns", return_value=[
                ("Business Date", "text"), ("Amount", "integer"), ("Product Id", "text"),
            ]),
        ):
            return profile_mart_history(PROFILE, "", **(settings | overrides))

    def test_missing_partition_has_zero_volume_and_no_numeric_profile(self):
        report = self.check()
        self.assertEqual(report["mart"], "main.Retail Loans")
        self.assertTrue(report["missing_target"])
        self.assertEqual(report["status"], "anomaly")
        self.assertEqual(report["signals"][0]["observed"], 0)
        self.assertEqual(report["signals"][0]["baseline_median"], 2)
        self.assertEqual(report["signals"][1]["status"], "unavailable")
        self.assertEqual(report["signals"][2]["status"], "unavailable")
        self.assertEqual(report["daily_counts"][-1], {"date": TARGET.isoformat(), "rows": 0})
        self.assertEqual(len(report["daily_counts"]), 91)

    def test_spike_uses_only_history_and_formats_safe_identifiers(self):
        self.db.executemany(
            'INSERT INTO "Retail Loans" VALUES (?, ?, ?)',
            [(TARGET.isoformat(), 999, None)] * 8,
        )
        statements = []
        self.db.set_trace_callback(statements.append)
        report = self.check()
        self.assertEqual(len(statements), 1)
        self.assertTrue(statements[0].startswith('SELECT "Business Date", COUNT(*)'))
        self.assertIn('FROM "main"."Retail Loans"', statements[0])
        self.assertEqual([item["status"] for item in report["signals"]], ["anomaly"] * 3)
        self.assertEqual([item["observed"] for item in report["signals"]], [8, 1, 999])
        self.assertEqual([item["baseline_median"] for item in report["signals"]], [2, 0, 100])

    def test_unsupported_columns_are_rejected_before_profile_scan(self):
        statements = []
        self.db.set_trace_callback(statements.append)
        with self.assertRaises(ValueError):
            self.check(mean_column="Product Id")
        with self.assertRaises(ValueError):
            self.check(day_column="Unknown column")
        self.assertEqual(statements, [])
