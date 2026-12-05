import importlib.util
import unittest
from datetime import timedelta

from dataguard.bank_ml import CASES, benchmark, observations, split_history


class BankMLTest(unittest.TestCase):
    def test_synthetic_cases_are_deterministic_and_keep_outcomes_before_the_next_block(self):
        for case in CASES:
            with self.subTest(case=case):
                history = observations(case, seed=103)
                self.assertEqual(history, observations(case, seed=103))
                train, calibration, test = split_history(history)
                for block in (train, calibration, test):
                    self.assertEqual({row.incident for row in block}, {0, 1})
                    self.assertTrue(all(len(row.features) == len(CASES[case].features) for row in block))
                for earlier, later in ((train, calibration), (calibration, test)):
                    self.assertLess(earlier[-1].day + timedelta(days=1), later[0].day)

    @unittest.skipUnless(importlib.util.find_spec("sklearn"), "scikit-learn is an optional dependency")
    def test_cases_compare_different_models_on_a_common_test_and_calibration_budget(self):
        report = benchmark(seed=103)
        self.assertEqual(report["data"], "synthetic")
        for case, expected in {
            "cards": {"share_gap", "median_mad", "isolation_forest", "shrinkage_covariance"},
            "payments": {"ridge", "quantile_boosting"},
            "deposits": {"logistic", "classification_boosting"},
        }.items():
            with self.subTest(case=case):
                result = report["cases"][case]
                self.assertEqual(set(result["models"]), expected)
                triplets = set()
                for evaluation in result["models"].values():
                    self.assertLessEqual(evaluation["calibration"]["false_alarm_rate"], report["false_alarm_budget"])
                    metrics = evaluation["test"]
                    self.assertGreaterEqual(metrics["average_precision"], 0)
                    self.assertLessEqual(metrics["average_precision"], 1)
                    self.assertGreater(metrics["incidents"], 0)
                    triplets.add((metrics["healthy"], metrics["incidents"], sum(result["sizes"].values())))
                self.assertEqual(len(triplets), 1)
                self.assertIn(result["candidate"], expected | {None})
                if case == "cards":
                    self.assertEqual(result["baseline"], "share_gap")
