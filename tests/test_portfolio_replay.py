import json
import unittest
from datetime import date
from decimal import Decimal

from dataguard.portfolio_replay import (
    SCENARIOS, Exposure, build_replay, publish_positions, replay_report, rwa_bridge,
)
from dataguard.portfolio_risk import summarize_portfolio_risk


class PortfolioReplayTest(unittest.TestCase):
    def test_published_positions_are_rounded_and_independent_reference_survives_join(self):
        exposures = [Exposure("P-1", 10_001, 200, 4000, True)]
        clean = publish_positions(exposures)
        faulty = publish_positions(exposures, missing_collateral={"P-1"})
        self.assertEqual(clean.rows[0]["rwa"], Decimal("50.00"))
        row = faulty.rows[0]
        self.assertEqual(row["rwa"], Decimal("100.01"))
        self.assertEqual(row["reference_risk_weight"], Decimal("0.5"))
        self.assertEqual(faulty.missing_collateral, 1)
        self.assertEqual(summarize_portfolio_risk(faulty.rows)["checks"]["sa_rwa"]["failed"], 1)

    def test_growth_and_fault_match_at_close_through_different_positions(self):
        for scenario in SCENARIOS:
            if scenario == "scoring":
                continue
            with self.subTest(scenario=scenario):
                result = build_replay(scenario, seed=29)
                self.assertEqual(result.healthy.rwa, result.incident.rwa)
                self.assertGreater(result.incident.rwa, result.prior.rwa)
                self.assertGreater(result.healthy.issued_ead, 0)
                self.assertEqual(result.incident.issued_ead, 0)
                self.assertEqual(result.corrected.rwa, result.prior.rwa)
                self.assertNotEqual(result.healthy.rows, result.incident.rows)
                for snapshot in (result.prior, result.healthy, result.incident, result.corrected):
                    self.assertEqual(snapshot.rwa, sum(row["rwa"] for row in snapshot.rows))

    def test_pd_scaling_changes_expected_loss_and_preserves_standardized_rwa(self):
        result = build_replay("scoring", seed=29)
        self.assertEqual(result.prior.rwa, result.incident.rwa)
        self.assertGreater(result.incident.expected_loss, result.prior.expected_loss)
        self.assertAlmostEqual(result.incident.expected_loss, result.healthy.expected_loss)
        self.assertEqual(result.corrected.expected_loss, result.prior.expected_loss)
        self.assertGreater(summarize_portfolio_risk(result.incident.rows)["checks"]["pd_range"]["failed"], 0)

    def test_published_total_and_duplicate_safe_control_have_different_coverage(self):
        result = build_replay("positions", seed=29)
        risk = summarize_portfolio_risk(result.incident.rows)
        self.assertEqual(risk["duplicate_keys"], 1)
        self.assertEqual(risk["duplicate_rows"], 2)
        self.assertGreater(result.incident.rwa, Decimal(risk["currencies"][0]["rwa_compare"]["observed"]))
        self.assertEqual(summarize_portfolio_risk(result.healthy.rows)["duplicate_rows"], 0)

    def test_replay_report_separates_join_policy_freshness_and_scoring_evidence(self):
        report = replay_report(seed=29, target=date(2026, 11, 30))
        json.dumps(report, allow_nan=False)
        scenarios = {item["cause"]: item for item in report["scenarios"]}
        self.assertEqual(scenarios["collateral"]["incident"]["missing_collateral"], 1)
        self.assertEqual(scenarios["reference"]["incident"]["applied_policy"], "demo-v1")
        self.assertEqual(scenarios["balances"]["incident"]["balance_source_age_days"], 7)
        self.assertEqual(scenarios["scoring"]["matching_metric"], "expected_loss_12m")
        self.assertEqual(scenarios["collateral"]["corrected"]["date"], "2026-11-30")
        self.assertLess(scenarios["collateral"]["incident"]["recorded_at"], scenarios["collateral"]["corrected"]["recorded_at"])

    def test_equal_totals_have_a_different_computed_rwa_bridge(self):
        causes = {
            "collateral": "risk_weights", "positions": "duplicate_keys",
            "reference": "risk_weights", "balances": "exposure_balance",
        }
        for scenario, component in causes.items():
            with self.subTest(scenario=scenario):
                result = build_replay(scenario, seed=29)
                total = result.incident.rwa - result.prior.rwa
                derived = rwa_bridge(result.prior, result.incident)
                self.assertEqual(derived[component], total)
                self.assertEqual(sum(derived.values()), total)
                healthy = rwa_bridge(result.prior, result.healthy)
                self.assertEqual(healthy["new_positions"], total)
                self.assertEqual(sum(healthy.values()), total)

    def test_bridge_accounts_for_known_rounding_and_removed_positions(self):
        tiny = Exposure("kept", 1, 200, 4000, True)
        removed = Exposure("removed", 100, 200, 4000, False)
        before = publish_positions((tiny, removed))
        after = publish_positions((tiny,), balance_overrides={"kept": 2}, missing_collateral={"kept"})
        bridge = rwa_bridge(before, after)
        self.assertEqual(bridge["removed_positions"], Decimal("-1.00"))
        self.assertEqual(bridge["rounding"], Decimal("0.01"))
        self.assertEqual(sum(bridge.values()), after.rwa - before.rwa)


if __name__ == "__main__":
    unittest.main()
