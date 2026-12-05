import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from dataguard.portfolio_risk import PORTFOLIO_FIELDS, summarize_portfolio_risk
from dataguard.table_source import profile_portfolio_risk


TARGET = date(2026, 9, 29)
CUTOFF = datetime(2026, 10, 2, tzinfo=timezone.utc)


def position(key, **overrides):
    return {
        "exposure_id": key, "currency": "RUB", "risk_approach": "sa", "is_defaulted": False,
        "pd_12m": Decimal("0.02"), "lgd": Decimal("0.40"), "ead": 100,
        "sa_exposure_value": 120, "reference_risk_weight": Decimal("0.50"),
        "risk_weight_rule_id": "approved-rub-v3", "rwa": 60, "expected_loss_12m": Decimal("0.80"),
        **overrides,
    }


class PortfolioRiskTest(unittest.TestCase):
    def test_compensating_rwa_errors_are_visible_and_currencies_stay_separate(self):
        report = summarize_portfolio_risk([
            position("A", rwa=50), position("B", rwa=70), position("C", currency="EUR", rwa=60),
        ])
        self.assertEqual(report["checks"]["sa_rwa"]["failed"], 2)
        self.assertEqual(report["checks"]["sa_rwa"]["passed"], 1)
        summary = {item["currency"]: item for item in report["currencies"]}
        self.assertEqual(summary["RUB"]["rwa_compare"]["net_delta"], "0.00")
        self.assertEqual(summary["RUB"]["rwa_compare"]["absolute_delta"], "20.00")
        self.assertEqual(summary["RUB"]["rwa_compare"]["expected"], "120.00")
        self.assertEqual(summary["EUR"]["rwa_compare"]["expected"], "60.00")

    def test_invalid_fractions_provenance_and_default_are_explicit(self):
        report = summarize_portfolio_risk([
            position("A", pd_12m=2, lgd=40, ead=-1),
            position("B", is_defaulted=True, pd_12m=Decimal("0.5"), risk_approach="irb"),
            position("C", risk_weight_rule_id=" ", reference_risk_weight=2, rwa=240),
            position("D", reference_risk_weight=2, rwa=240),
        ])
        self.assertEqual(report["checks"]["pd_range"]["failed"], 1)
        self.assertEqual(report["checks"]["lgd_range"]["failed"], 1)
        self.assertEqual(report["checks"]["ead_nonnegative"]["failed"], 1)
        self.assertEqual(report["checks"]["default_pd"]["failed"], 1)
        self.assertEqual(report["checks"]["sa_rwa"]["not_applicable"], 1)
        self.assertEqual(report["checks"]["sa_rwa"]["missing"], 1)
        self.assertEqual(report["checks"]["sa_rwa"]["passed"], 2)
        self.assertEqual(report["checks"]["expected_loss"]["not_applicable"], 1)

    def test_duplicates_and_bad_keys_are_excluded_and_rounding_is_inclusive(self):
        report = summarize_portfolio_risk([
            position("A", rwa=1000), position("A", rwa=1000),
            position(None, rwa=1000), position("B", rwa=Decimal("60.01")),
            position("C", rwa=Decimal("59.989")),
        ])
        self.assertEqual(report["duplicate_keys"], 1)
        self.assertEqual(report["duplicate_rows"], 2)
        self.assertEqual(report["invalid_key_rows"], 1)
        self.assertEqual(report["checks"]["sa_rwa"]["passed"], 1)
        self.assertEqual(report["checks"]["sa_rwa"]["failed"], 1)
        self.assertEqual(report["currencies"][0]["positions"], 2)

    def test_weighted_rates_and_expected_loss_use_eligible_inputs(self):
        report = summarize_portfolio_risk([
            position("A"), position("B", pd_12m=Decimal("0.06"), ead=300, expected_loss_12m=7),
            position("C", ead=0, expected_loss_12m=0),
        ])
        rub = report["currencies"][0]
        self.assertEqual(Decimal(rub["weighted_pd"]["value"]), Decimal("0.05"))
        self.assertEqual(Decimal(rub["weighted_lgd"]["value"]), Decimal("0.40"))
        self.assertEqual(report["checks"]["expected_loss"]["failed"], 1)
        self.assertEqual(Decimal(rub["el_compare"]["expected"]), Decimal("8.00"))


class PortfolioQueryTest(unittest.TestCase):
    def test_daily_cutoff_binds_parameters_and_does_not_disclose_identifiers(self):
        columns = [(name, "text" if name in {"exposure_id", "currency", "risk_approach", "risk_weight_rule_id"}
                    else "boolean" if name == "is_defaulted" else "numeric") for name in PORTFOLIO_FIELDS]
        columns += [(name, "date") for name in ("date", "valid_from", "valid_to")]
        columns += [(name, "timestamp with time zone") for name in ("recorded_at", "superseded_at")]
        for engine in ("postgres", "greenplum", "impala", "duckdb"):
            with self.subTest(engine=engine), patch("dataguard.table_source.source_cursor") as source, \
                    patch("dataguard.table_source.read_columns") as schema:
                cursor = source.return_value.__enter__.return_value
                cursor.fetchmany.return_value = [tuple(position("private-contract")[name] for name in PORTFOLIO_FIELDS)]
                schema.return_value = [
                    (name, "timestamp" if engine == "impala" and data_type.startswith("timestamp") else data_type)
                    for name, data_type in columns
                ]
                report = profile_portfolio_risk(
                    {"engine": engine, "schema": "main"}, "", table="credit_risk", target=TARGET, as_of=CUTOFF,
                )
                self.assertEqual(report["checks"]["sa_rwa"]["passed"], 1)
                self.assertNotIn("private-contract", str(report))
                sql, values = cursor.execute.call_args.args
                self.assertTrue(sql.lstrip().startswith("SELECT"))
                self.assertIn("recorded_at", sql)
                self.assertIn("superseded_at", sql)
                self.assertNotIn(TARGET.isoformat(), sql)
                self.assertEqual(values["target"], TARGET.isoformat() if engine == "impala" else TARGET)
                self.assertEqual(cursor.fetchmany.call_args.args, (100001,))
