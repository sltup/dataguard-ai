import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from dataguard.monthly_reporting import month_end, summarize_monthly
from dataguard.table_source import profile_monthly_cohort


TARGET = date(2026, 12, 31)
CUTOFF = datetime(2027, 1, 15, tzinfo=timezone.utc)


def history(values, target=TARGET):
    return [(month_end(target, len(values) - 1 - index), value) for index, value in enumerate(values)
            if value is not None]


def seasonal_levels():
    return [100 + 2 * index + (90 if index % 12 == 11 else 0) for index in range(36)]


class ReportingModelsTest(unittest.TestCase):
    def test_seasonal_forecast_learns_trend_and_annual_peak_without_target(self):
        values = seasonal_levels()
        normal = summarize_monthly(history(values), TARGET, 35)
        self.assertEqual(normal["status"], "anomaly")
        forecast = normal["models"]["seasonal"]
        self.assertEqual(forecast["status"], "normal")
        self.assertEqual(Decimal(forecast["forecast"]), values[-1])
        self.assertGreaterEqual(forecast["calibration_months"], 6)
        anomalous = summarize_monthly(
            history([*values[:-1], 600]) + [(date(2027, 1, 31), 10_000)], TARGET, 35,
        )["models"]["seasonal"]
        self.assertEqual(anomalous["status"], "anomaly")
        self.assertEqual(anomalous["forecast"], forecast["forecast"])
        self.assertEqual(anomalous["calibration_months"], forecast["calibration_months"])

    def test_cusum_detects_small_persistent_shift_but_not_one_spike(self):
        sustained = summarize_monthly(history([100] * 20 + [107] * 5), TARGET, 24)
        self.assertEqual(sustained["status"], "normal")
        self.assertEqual(sustained["models"]["cusum"]["status"], "anomaly")
        self.assertEqual(sustained["models"]["cusum"]["direction"], "up")
        one_off = summarize_monthly(history([100] * 24 + [400]), TARGET, 24)
        self.assertEqual(one_off["models"]["cusum"]["status"], "normal")
        seasonal = summarize_monthly(history(seasonal_levels()), TARGET, 35)
        self.assertEqual(seasonal["models"]["cusum"]["status"], "normal")
        self.assertEqual(seasonal["models"]["cusum"]["baseline"], "seasonal")

    def test_gaps_reset_cusum_and_ambiguous_target_blocks_both_models(self):
        gap = summarize_monthly(history([100] * 19 + [110, 110, 110, None, 110, 110]), TARGET, 24)
        self.assertEqual(gap["models"]["cusum"]["status"], "insufficient_history")
        self.assertEqual(gap["models"]["cusum"]["consecutive_months"], 2)
        duplicate = summarize_monthly(history([100] * 25) + [(TARGET, 101)], TARGET, 24)
        for result in duplicate["models"].values():
            self.assertEqual(result["status"], "ambiguous_target")

    def test_backtest_is_chronological_for_each_month_and_counts_coverage(self):
        values = seasonal_levels()
        results = []
        targets = [month_end(TARGET, offset) for offset in range(6)]
        for target in reversed(targets):
            position = 35 - targets.index(target)
            rows = history(values, TARGET)
            baseline = summarize_monthly(rows, target, 30)
            injected = [(day, value * 5 if day == target else value) for day, value in rows]
            anomaly = summarize_monthly(injected, target, 30)
            self.assertEqual(Decimal(baseline["models"]["seasonal"]["forecast"]), values[position])
            results.append((baseline["models"]["seasonal"]["status"], anomaly["models"]["seasonal"]["status"]))
        self.assertEqual(results, [("normal", "anomaly")] * 6)


class CohortSourceTest(unittest.TestCase):
    columns = [
        ("date", "date"), ("valid_from", "date"), ("valid_to", "date"),
        ("recorded_at", "timestamp with time zone"), ("superseded_at", "timestamp with time zone"),
        ("client_id", "text"), ("revenue", "numeric"),
    ]

    def test_same_scale_and_missing_reports_are_separate_signals(self):
        pairs = [(1, 1, Decimal("9.50"), Decimal("950"))] * 12
        pairs += [(1, 0, 100, None)] * 8 + [(0, 1, None, 120)] * 3
        pairs += [(1, 2, 100, 100), (1, 1, 100, None), (1, 1, 0, 1), (1, 1, -100, 100)]
        report = self.analyze("postgres", pairs)
        self.assertEqual(report["coverage"]["missing_reports"], 8)
        self.assertEqual(report["coverage"]["new_reports"], 3)
        self.assertEqual(report["coverage"]["ambiguous_pairs"], 1)
        self.assertEqual(report["coverage"]["invalid_metric_pairs"], 1)
        scale = next(item for item in report["signals"] if item["id"] == "common_scale")
        self.assertEqual((scale["status"], scale["factor"], scale["matches"], scale["comparable"]), ("anomaly", 100, 12, 14))
        loss = next(item for item in report["signals"] if item["id"] == "missing_reports")
        self.assertEqual(loss["status"], "anomaly")

    def test_small_groups_or_mixed_moves_do_not_imply_mass_incident(self):
        small = self.analyze("postgres", [(1, 1, 5, 500)] * 9)
        self.assertEqual(small["signals"][0]["status"], "insufficient_history")
        negative = self.analyze("postgres", [(1, 1, -50, -5)] * 10)
        self.assertEqual(negative["signals"][0]["factor"], 0.1)
        mixed = self.analyze("postgres", [(1, 1, 10, 1000)] * 6 + [(1, 1, 10, 10)] * 6)
        self.assertEqual(mixed["signals"][0]["status"], "normal")

    def test_query_is_bounded_and_uses_same_cutoff_without_selecting_client_ids(self):
        for engine in ("postgres", "greenplum", "impala"):
            with self.subTest(engine=engine), patch("dataguard.table_source.source_cursor") as source, \
                    patch("dataguard.table_source.read_columns") as schema:
                cursor = source.return_value.__enter__.return_value
                cursor.fetchmany.return_value = []
                schema.return_value = self.metadata(engine)
                self.run_report(engine)
                sql, parameters = cursor.execute.call_args.args
                clean = sql.replace("`", "").replace('"', "")
                self.assertIn("GROUP BY client_id", clean)
                self.assertNotIn("client_id", clean.split("FROM")[0])
                self.assertIn("recorded_at <=", clean)
                self.assertIn("< superseded_at", clean)
                self.assertEqual(cursor.fetchmany.call_args.args, (5001,))
                self.assertEqual(parameters["start"], "2026-11-30" if engine == "impala" else date(2026, 11, 30))

    def test_refuses_to_make_whole_cohort_claim_on_truncated_query(self):
        with self.assertRaisesRegex(ValueError, "5 000"):
            self.analyze("postgres", [(1, 1, 100, 100)] * 5001)

    def test_detail_mode_reads_the_grouped_identifier_once(self):
        for engine in ("postgres", "greenplum", "impala"):
            with self.subTest(engine=engine), patch("dataguard.table_source.source_cursor") as source, \
                    patch("dataguard.table_source.read_columns") as schema:
                cursor = source.return_value.__enter__.return_value
                cursor.fetchmany.return_value = [(1, 1, 1, 100, "client")]
                schema.return_value = self.metadata(engine)
                report = self.run_report(engine, background=True, detail_writer=lambda rows: rows)
                query = cursor.execute.call_args.args[0].replace('"', "").replace("`", "")
                self.assertTrue(query.lstrip().startswith("SELECT"))
                self.assertIn("GROUP BY client_id ORDER BY client_id", query)
                text_type = "STRING" if engine == "impala" else "TEXT"
                self.assertIn(f"LENGTH(CAST(client_id AS {text_type})) <= 128", query)
                self.assertEqual(cursor.execute.call_count, 1)
                self.assertEqual(report["parquet"][0][0], "client")

    def test_background_uses_its_own_bounded_cohort_budget(self):
        report = self.analyze("postgres", [(1, 1, 10, 1000)] * 6000, background=True)
        self.assertEqual(report["signals"][0]["matches"], 6000)
        with self.assertRaisesRegex(ValueError, "100 000"):
            self.analyze("postgres", [(1, 1, 100, 100)] * 100001, background=True)

    def metadata(self, engine):
        return [(name, "timestamp" if engine == "impala" and data_type.startswith("timestamp") else data_type)
                for name, data_type in self.columns]

    def analyze(self, engine, pairs, **options):
        with patch("dataguard.table_source.source_cursor") as source, \
                patch("dataguard.table_source.read_columns", return_value=self.metadata(engine)):
            cursor = source.return_value.__enter__.return_value
            cursor.fetchmany.return_value = pairs
            return self.run_report(engine, **options)

    def run_report(self, engine, **options):
        return profile_monthly_cohort(
            {"engine": engine, "schema": "public"}, "", table="monthly", metric="revenue", target=TARGET, as_of=CUTOFF,
            **options,
        )
