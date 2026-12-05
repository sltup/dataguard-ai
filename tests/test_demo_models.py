import unittest

from dataguard.demo_models import build_demo, predict_risk


class DemoModelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = build_demo()

    def test_model_learns_and_is_evaluated_on_disjoint_episodes(self):
        model = self.demo["risk"]
        evaluation = model["evaluation"]
        self.assertEqual(evaluation["test_size"], sum(evaluation["confusion"].values()))
        self.assertGreater(evaluation["precision"], 0.65)
        self.assertGreater(evaluation["recall"], 0.65)
        self.assertLess(evaluation["false_positive_rate"], 0.20)
        self.assertEqual(len(model["weights"]), len(model["features"]))

    def test_risk_scores_respond_to_observed_telemetry(self):
        model = self.demo["risk"]
        normal = predict_risk(model, self.demo["scenarios"]["healthy"]["telemetry"])
        delay = predict_risk(model, self.demo["scenarios"]["deposit_delay"]["telemetry"])
        self.assertLess(normal, model["threshold"])
        self.assertGreater(delay, model["threshold"])

    def test_detector_matches_operational_calibration(self):
        cases = self.demo["scenarios"]
        self.assertEqual(cases["healthy"]["expected"]["row_count"]["status"], "ok")
        self.assertEqual(cases["loan_duplicate"]["expected"]["row_count"]["status"], "anomaly")
        self.assertEqual(cases["deposit_delay"]["expected"]["null_rate"]["status"], "unavailable")
        self.assertEqual(len(cases["loan_duplicate"]["history"]), 90)
