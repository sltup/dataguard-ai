import importlib.util
import unittest
from datetime import datetime, timedelta, timezone
from io import StringIO

from dataguard.demo_models import simulate_runs
from dataguard.etl_risk_experiment import (
    alert_metrics, calibrate_threshold, compare_models, compare_recall, load_history, simulate_contention_runs,
    split_runs,
)


class AlertBudgetTest(unittest.TestCase):
    def test_equal_scores_are_never_split_to_spend_the_budget(self):
        scores = [0.99, 0.9, 0.9, 0.7, 0.6]
        outcomes = [1, 1, 0, 1, 0]
        threshold = calibrate_threshold(scores, outcomes, 0.10)
        self.assertEqual(threshold, 0.99)
        metrics = alert_metrics(scores, outcomes, threshold)
        self.assertEqual(metrics["recall"], 1 / 3)
        self.assertEqual(metrics["false_alarms_per_100_healthy"], 0)

    def test_can_abstain_when_even_the_first_alert_would_exceed_the_budget(self):
        scores, outcomes = [0.9, 0.8], [0, 1]
        self.assertIsNone(calibrate_threshold(scores, outcomes, 0.10))
        self.assertEqual(alert_metrics(scores, outcomes, None)["alerts"], 0)

    def test_gate_compares_against_a_baseline_and_honors_the_budget(self):
        models = {
            "rule": {"test": {"recall": 0.70, "false_alarms_per_100_healthy": 5}},
            "logistic": {"test": {"recall": 0.73, "false_alarms_per_100_healthy": 5}},
            "gradient_boosting": {"test": {"recall": 0.79, "false_alarms_per_100_healthy": 10}},
        }
        gate = compare_recall(models, 0.10)
        self.assertTrue(gate["passes"])
        self.assertEqual(gate["reference"], "logistic")
        models["logistic"]["test"]["recall"] = 0.80
        models["gradient_boosting"]["test"]["recall"] = 0.85
        self.assertTrue(compare_recall(models, 0.10)["passes"])
        models["gradient_boosting"]["test"]["false_alarms_per_100_healthy"] = 10.1
        self.assertFalse(compare_recall(models, 0.10)["passes"])
        del models["rule"]
        models["logistic"]["test"]["false_alarms_per_100_healthy"] = 11
        self.assertIsNone(compare_recall(models, 0.10)["reference"])

    def test_import_labels_come_from_publication_instead_of_task_completion(self):
        source = StringIO(
            "run_id,observed_at,deadline_at,published_at,outcome_known_at,lag,retries,queue,throughput\n"
            "retail:1,2026-12-01T04:30:00Z,2026-12-01T05:00:00Z,,2026-12-01T05:00:00Z,5,0,2,70\n"
            "retail:2,2026-12-02T04:30:00Z,2026-12-02T05:00:00Z,2026-12-02T05:00:00Z,2026-12-02T05:00:00Z,4,0,1,80\n"
        )
        entries = load_history(source)
        self.assertEqual([entry.missed for entry in entries], [1, 0])
        self.assertEqual(entries[0].features, (5, 0, 2, 70))

    def test_import_rejects_an_outcome_known_after_a_claimed_report_cutoff(self):
        source = StringIO(
            "run_id,observed_at,deadline_at,published_at,outcome_known_at,lag,retries,queue,throughput\n"
            "retail:1,2026-12-01T04:30:00Z,2026-12-01T05:00:00Z,2026-12-01T05:10:00Z,2026-12-01T05:00:00Z,5,0,2,70\n"
        )
        with self.assertRaisesRegex(ValueError, "row 2"):
            load_history(source)

    def test_labels_arriving_in_the_next_block_are_purged(self):
        origin = datetime(2026, 12, 1, tzinfo=timezone.utc)
        times = [(origin + timedelta(days=index), origin + timedelta(days=index, hours=1)) for index in range(16)]
        times[9] = (times[9][0], times[10][0])
        times[12] = (times[12][0], times[13][0] + timedelta(days=1))
        sizes = [len(block) for block in split_runs(list(range(16)), times)]
        self.assertEqual(sizes, [9, 2, 3])


@unittest.skipUnless(importlib.util.find_spec("sklearn"), "install the optional experiment dependency")
class ModelComparisonTest(unittest.TestCase):
    def test_later_labels_cannot_change_training_or_selected_thresholds(self):
        data = simulate_contention_runs()
        original = compare_models(data)
        changed = compare_models(data[:-300] + [(values, 1 - label) for values, label in data[-300:]])
        self.assertEqual(original["sizes"], {"train": 1000, "validation": 300, "test": 300})
        for model in original["models"]:
            self.assertEqual(original["models"][model]["threshold"], changed["models"][model]["threshold"])
            self.assertEqual(original["models"][model]["validation"], changed["models"][model]["validation"])

    def test_additive_control_does_not_require_boosting(self):
        report = compare_models(simulate_runs())
        self.assertFalse(report["boosting_gate"]["passes"])
        self.assertEqual(report["models"]["logistic"]["test"]["healthy"] +
                         report["models"]["logistic"]["test"]["missed"], 300)
