import unittest
from calendar import monthrange
from datetime import date, datetime, timezone
from unittest.mock import patch

from dataguard.monthly_reporting import summarize_monthly
from dataguard.table_source import profile_monthly_reporting


TARGET = date(2026, 9, 30)
CUTOFF = datetime(2026, 10, 15, tzinfo=timezone.utc)
COLUMNS = [
    ("date", "date"), ("valid_from", "date"), ("valid_to", "date"),
    ("recorded_at", "timestamp with time zone"), ("superseded_at", "timestamp with time zone"),
    ("client_id", "text"), ("revenue", "numeric"),
]


def series(latest=400):
    return [(date(2026, month, monthrange(2026, month)[1]), 100)
            for month in range(1, 9)] + [(TARGET, latest)]


class MonthlyModelTest(unittest.TestCase):
    def test_compares_change_with_past_consecutive_changes_only(self):
        rows = series() + [(date(2026, 10, 31), 10_000)]
        result = summarize_monthly(rows, TARGET, 12)
        self.assertEqual(result["status"], "anomaly")
        self.assertAlmostEqual(result["change"], 0.75)
        self.assertEqual(result["baseline_changes"], 7)
        self.assertEqual(result["median_change"], 0)
        self.assertEqual(result["threshold"], 0.10)
        self.assertEqual(result["points"][-1], {"date": TARGET.isoformat(), "value": "400", "status": "observed"})
        self.assertEqual(summarize_monthly(series(104), TARGET, 12)["status"], "normal")
        self.assertEqual(summarize_monthly(series(10), TARGET, 12)["status"], "anomaly")

    def test_missing_month_is_neither_a_zero_nor_a_jump_to_the_next_month(self):
        rows = [row for row in series() if row[0].month not in {4, 8}]
        result = summarize_monthly(rows, TARGET, 12)
        self.assertEqual(result["status"], "missing_previous")
        self.assertIsNone(result["change"])
        self.assertEqual(result["baseline_changes"], 4)
        self.assertEqual(result["points"][-2]["status"], "missing")
        self.assertEqual(summarize_monthly(series()[-4:], TARGET, 12)["status"], "insufficient_history")

    def test_ambiguous_and_null_versions_have_distinct_statuses(self):
        self.assertEqual(summarize_monthly(series() + [(TARGET, 100)], TARGET, 12)["status"], "ambiguous_version")
        self.assertEqual(summarize_monthly(series(None), TARGET, 12)["status"], "invalid_target")
        self.assertEqual(summarize_monthly(series(0)[:-1], TARGET, 12)["status"], "missing_target")
        rows = [(day, 0) for day, _ in series()]
        self.assertEqual(summarize_monthly(rows, TARGET, 12)["change"], 0)


class MonthlySourceTest(unittest.TestCase):
    def test_read_only_query_has_both_half_open_intervals_and_bound_parameters(self):
        for engine in ("postgres", "greenplum", "impala"):
            with self.subTest(engine=engine), patch("dataguard.table_source.source_cursor") as source, \
                    patch("dataguard.table_source.read_columns") as columns:
                cursor = source.return_value.__enter__.return_value
                cursor.fetchmany.return_value = series()
                columns.return_value = COLUMNS if engine != "impala" else [
                    (name, {"timestamp with time zone": "TIMESTAMP", "text": "STRING",
                            "numeric": "DECIMAL(20,2)"}.get(data_type, data_type))
                    for name, data_type in COLUMNS
                ]
                result = self.run_report(engine)
                self.assertEqual(result["status"], "anomaly")
                self.assertEqual(result["mart"], "public.monthly")
                self.assertEqual(result["as_of"], CUTOFF.isoformat())
                args, kwargs = cursor.execute.call_args
                query = " ".join(args[0].replace('"', "").replace("`", "").split())
                self.assertIn("valid_from <= date AND (valid_to IS NULL OR date < valid_to)", query)
                self.assertIn("recorded_at <=", query)
                self.assertIn("< superseded_at", query)
                self.assertNotIn("client'quoted", query)
                self.assertEqual(args[1]["client"], "client'quoted")
                if engine == "impala":
                    self.assertIn("CAST(%(target)s AS DATE)", query)
                    self.assertIn("CAST(%(as_of)s AS TIMESTAMP)", query)
                    self.assertEqual(kwargs["configuration"], {
                        "EXEC_TIME_LIMIT_S": "15", "SCAN_BYTES_LIMIT": str(256 * 1024 ** 2),
                    })
                    self.assertEqual(args[1]["as_of"], "2026-10-15 00:00:00.000000")
                else:
                    self.assertEqual(args[1]["as_of"], CUTOFF)
                    self.assertEqual(args[1]["target"], TARGET)

    def test_schema_errors_do_not_read_rows(self):
        with patch("dataguard.table_source.source_cursor") as source, \
                patch("dataguard.table_source.read_columns", return_value=COLUMNS[1:]):
            with self.assertRaisesRegex(ValueError, "date"):
                self.run_report("postgres")
            source.return_value.__enter__.return_value.execute.assert_not_called()

    def test_boundary_validation_precedes_connection(self):
        for engine, target, cutoff, window, error in (
            ("sqlite", TARGET, CUTOFF, 12, "PostgreSQL"),
            ("postgres", date(2026, 9, 29), CUTOFF, 12, "последний"),
            ("postgres", TARGET, CUTOFF.replace(tzinfo=None), 12, "часовым поясом"),
            ("postgres", TARGET, CUTOFF, 6, "12"),
            ("postgres", TARGET, CUTOFF.replace(month=8), 12, "момента"),
        ):
            with self.subTest(error=error), patch("dataguard.table_source.source_cursor") as source:
                with self.assertRaisesRegex(ValueError, error):
                    self.run_report(engine, target, cutoff, window)
                source.assert_not_called()

    def run_report(self, engine, target=TARGET, cutoff=CUTOFF, window=12):
        return profile_monthly_reporting(
            {"engine": engine, "schema": "public"}, "", table="monthly", client_id="client'quoted",
            metric="revenue", target=target, as_of=cutoff, history_months=window,
        )
