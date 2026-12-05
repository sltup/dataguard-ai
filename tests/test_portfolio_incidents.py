import importlib.util
import json
import unittest
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

if importlib.util.find_spec("numpy") is None:
    raise unittest.SkipTest("NumPy is an optional experiment dependency")

import numpy as np

from dataguard.portfolio_incidents import (
    FEATURES, NODES, WINDOW, apply_normalization, build_panels, evaluate_predictions, fit_normalization,
    model_inputs, shuffle_history,
)


class PortfolioIncidentsTest(unittest.TestCase):
    def test_match_rwa_and_keep_pairs_disjoint_in_chronological_panels(self):
        panels = build_panels(10, 10, 10, 41)
        seen = set()
        previous_end = -1
        rwa = FEATURES.index("rwa_change")
        for name, panel in panels.items():
            groups = defaultdict(list)
            for episode in panel:
                groups[episode.pair_id].append(episode)
            self.assertEqual(len(groups), 10)
            self.assertLess(previous_end, min(ep.day - WINDOW + 1 for ep in panel))
            previous_end = max(ep.day for ep in panel)
            for pair_id, (healthy, incident) in groups.items():
                self.assertNotIn(pair_id, seen)
                seen.add(pair_id)
                self.assertIsNone(healthy.cause)
                self.assertIsNotNone(incident.cause)
                self.assertEqual(healthy.day, incident.day)
                np.testing.assert_array_equal(healthy.history[-1, :, rwa], incident.history[-1, :, rwa])
                self.assertFalse(np.array_equal(healthy.history, incident.history, equal_nan=True))
                self.assertEqual(healthy.graph.tolist(), incident.graph.tolist())
            expected_topology = "held_out" if name == "unseen_topology" else "known"
            self.assertEqual({ep.topology for ep in panel}, {expected_topology})
        self.assertFalse(np.array_equal(panels["training"][0].graph, panels["unseen_topology"][0].graph))

    def test_models_receive_values_missingness_and_graph_independent_of_label(self):
        from dataclasses import replace

        episode = build_panels(5, 5, 5, 42)["training"][0]
        features, graphs = model_inputs([episode, replace(episode, cause="scoring")])
        self.assertEqual(features.shape, (2, len(NODES), WINDOW, 2 * len(FEATURES)))
        np.testing.assert_array_equal(features[0], features[1])
        np.testing.assert_array_equal(graphs[0], graphs[1])
        self.assertTrue(np.isfinite(features).all())
        self.assertTrue((features[0, ..., len(FEATURES):] == 0).any())
        shuffled = shuffle_history(features, 43)
        np.testing.assert_array_equal(shuffled[:, :, -1], features[:, :, -1])
        self.assertFalse(np.array_equal(shuffled, features))
        np.testing.assert_array_equal(np.sort(shuffled, axis=2), np.sort(features, axis=2))

    def test_paired_episodes_keep_the_same_rwa_trajectory_after_shuffling(self):
        episodes = build_panels(5, 5, 5, 42)["training"]
        features, _ = model_inputs(episodes)
        shuffled = shuffle_history(features, 43, pair_ids=[episode.pair_id for episode in episodes])
        rwa = FEATURES.index("rwa_change")
        np.testing.assert_array_equal(shuffled[::2, -1, :, rwa], shuffled[1::2, -1, :, rwa])
        self.assertFalse(np.array_equal(shuffled[::2, -1, :-1, rwa], features[::2, -1, :-1, rwa]))

    def test_normalization_uses_observed_training_values_only_and_preserves_masks(self):
        length = len(FEATURES)
        training = np.zeros((1, len(NODES), WINDOW, 2 * length), dtype=np.float32)
        training[0, 0, :2, 0] = [1, 3]
        training[0, 0, :2, length] = 1
        location, scale = fit_normalization(training)
        np.testing.assert_array_equal(location, [2] + [0] * (length - 1))
        np.testing.assert_array_equal(scale, [1] * length)
        future = training.copy()
        future[0, 0, :2, 0] = [4, 6]
        normalized = apply_normalization(future, location, scale)
        np.testing.assert_array_equal(normalized[0, 0, :3, 0], [2, 4, 0])
        np.testing.assert_array_equal(normalized[..., length:], future[..., length:])

    def test_missed_incident_counts_against_localization_and_false_alarm_is_separate(self):
        episodes = build_panels(5, 5, 5, 44)["training"][:6]
        scores = [0.7, 0.9, 0.0, 0.1, 0.0, 0.8]
        rankings = [
            [episodes[1].cause, episodes[3].cause, episodes[5].cause],
            [episodes[1].cause, episodes[3].cause, episodes[5].cause],
            [episodes[3].cause, episodes[1].cause, episodes[5].cause],
            [episodes[3].cause, episodes[1].cause, episodes[5].cause],
            [episodes[1].cause, episodes[5].cause, episodes[3].cause],
            [episodes[1].cause, episodes[5].cause, episodes[3].cause],
        ]
        result = evaluate_predictions(episodes, np.array(scores), np.array(rankings), threshold=0.5)
        self.assertEqual((result["false_alarms"], result["detected"], result["incidents"]), (1, 2, 3))
        self.assertEqual((result["top1_hits"], result["top3_hits"]), (1, 2))
        self.assertEqual(result["top1"], 1 / 3)
        self.assertEqual(result["false_alarm_rate"], 1 / 3)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    @unittest.skipUnless(importlib.util.find_spec("torch"), "PyTorch is an optional experiment dependency")
    def test_temporal_encoder_is_causal_and_model_is_order_equivariant_on_nodes(self):
        import torch

        from dataguard.portfolio_incident_experiment import PortfolioTCN

        generator = torch.Generator().manual_seed(7)
        history = torch.randn(2, len(NODES), WINDOW, 2 * len(FEATURES), generator=generator)
        graph = torch.rand(2, len(NODES), len(NODES), generator=generator)
        model = PortfolioTCN().eval()
        with torch.no_grad():
            encoded = model.encode(history)
            changed = history.clone()
            changed[:, :, 12:] = 0
            torch.testing.assert_close(encoded[:, :, :12], model.encode(changed)[:, :, :12])
            risk, ranking = model(history, graph)
            order = [1, 4, 0, 2, 3, 5, 6]
            moved_risk, moved_ranking = model(history[:, order], graph[:, order, :][:, :, order])
        torch.testing.assert_close(risk, moved_risk)
        torch.testing.assert_close(ranking[:, order], moved_ranking)

    @unittest.skipUnless(
        importlib.util.find_spec("torch") and importlib.util.find_spec("sklearn"),
        "PyTorch and scikit-learn are optional experiment dependencies",
    )
    def test_training_runs_each_model_against_same_held_out_episodes(self):
        from dataguard.portfolio_incident_experiment import run_experiment

        with TemporaryDirectory() as place:
            report = run_experiment(
                train_pairs=15, validation_pairs=5, test_pairs=5, epochs=1, seed=45, weights_folder=Path(place),
            )
            weights = report["weights"]["tcn"]
            with np.load(Path(place) / weights["filename"], allow_pickle=False) as archive:
                self.assertGreater(archive["project.weight"].size, 0)
            self.assertEqual(len(weights["sha256"]), 64)
        self.assertEqual(set(report["models"]), {"rules", "boosting", "tcn", "tcn_without_graph", "tcn_shuffled"})
        json.dumps(report, allow_nan=False)
        for model in report["models"].values():
            self.assertIn("threshold", model)
            self.assertLessEqual(model["validation"]["false_alarm_rate"], report["false_alarm_budget"])
            for block in ("future", "unseen_topology"):
                self.assertEqual(model[block]["predictions"], 10)
                self.assertEqual(model[block]["incidents"], 5)


if __name__ == "__main__":
    unittest.main()
