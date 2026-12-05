import importlib.util
import unittest
from unittest.mock import patch

from dataguard.etl_scale_experiment import build_experiment, run_experiment


class ExperimentSplitTest(unittest.TestCase):
    def test_test_periods_are_future_and_unseen_pipeline_is_excluded_from_all_earlier_blocks(self):
        blocks = build_experiment(240, 120, 120, seed=7)
        training, validation, known, unseen = (blocks[name] for name in (
            "training", "validation", "known_future", "unseen_pipeline",
        ))
        self.assertLess(training[-1].position, validation[0].position)
        self.assertLess(validation[-1].position, known[0].position)
        self.assertEqual([run.position for run in known], [run.position for run in unseen])
        self.assertEqual({run.pipeline for run in training}, {run.pipeline for run in known})
        self.assertTrue({run.pipeline for run in unseen}.isdisjoint(run.pipeline for run in training + validation + known))
        self.assertEqual(blocks, build_experiment(240, 120, 120, seed=7))

    def test_only_training_size_changes_across_points(self):
        with patch("dataguard.etl_scale_experiment.evaluate_blocks") as evaluate:
            evaluate.return_value = {}
            run_experiment((120, 240), validation_size=120, test_size=120)
        small, large = (call.args for call in evaluate.call_args_list)
        self.assertEqual(len(small[0]), 120)
        self.assertEqual(len(large[0]), 240)
        self.assertEqual(small[0], large[0][-120:])
        self.assertEqual(small[1:], large[1:])
        self.assertEqual(sum(len(rows) for name, rows in small[2].items() if name.startswith("pipeline:")), 120)
        self.assertEqual(evaluate.call_args.kwargs, {"include_neural": True})


@unittest.skipUnless(importlib.util.find_spec("sklearn"), "install the optional experiment dependency")
class ExperimentExecutionTest(unittest.TestCase):
    def test_runs_mlp_and_boosting_on_same_future_groups_with_one_threshold_per_model(self):
        report = run_experiment((240,), validation_size=120, test_size=120, seed=7)
        models = report["learning_curve"][0]["models"]
        for name in ("logistic_interactions", "gradient_boosting", "mlp"):
            result = models[name]
            self.assertLessEqual(result["validation"]["false_alarms_per_100_healthy"], 10)
            self.assertIn("threshold", result)
            self.assertEqual(
                result["tests"]["known_future"]["healthy"] + result["tests"]["known_future"]["missed"], 120,
            )
            self.assertEqual(
                result["tests"]["unseen_pipeline"]["healthy"] + result["tests"]["unseen_pipeline"]["missed"], 120,
            )
            self.assertEqual(sum(result["tests"]["pipeline:" + pipeline]["alerts"]
                                 for pipeline in ("posting", "deposit_rollup", "limits")),
                             result["tests"]["known_future"]["alerts"])
