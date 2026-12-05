import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

if importlib.util.find_spec("numpy") is None:
    raise unittest.SkipTest("NumPy is an optional experiment dependency")

import numpy as np

from dataguard.portfolio_incidents import FEATURES, NODES, PORTFOLIO, RWA, WINDOW, evaluate_predictions
from dataguard.portfolio_replay_history import build_replay_history, replay_panels


class ReplayHistoryTest(unittest.TestCase):
    def test_matched_totals_come_from_rows_and_follow_publication_order(self):
        replay = build_replay_history(np.random.default_rng(42), "collateral", "known")
        for trace in (replay.healthy, replay.incident):
            self.assertEqual(len(trace.published), WINDOW)
            self.assertEqual(trace.history.shape, (len(NODES), WINDOW, len(FEATURES)))
            for idx, snapshot in enumerate(trace.published):
                self.assertEqual(snapshot.rwa, sum(row["rwa"] for row in snapshot.rows))
                expected = float((snapshot.rwa - trace.published[0].rwa) / trace.published[0].rwa)
                self.assertAlmostEqual(trace.history[PORTFOLIO, idx, RWA], expected, places=7)
        fault = replay.faults[0]
        self.assertEqual(replay.incident.positions[fault.positions_day - 1].missing_collateral, 0)
        self.assertEqual(replay.incident.positions[fault.positions_day].missing_collateral, 1)
        self.assertEqual(replay.incident.published[fault.positions_day].missing_collateral, 0)
        self.assertEqual(replay.incident.published[fault.positions_day + 1].missing_collateral, 1)
        self.assertEqual(replay.healthy.published[-1].rwa, replay.incident.published[-1].rwa)
        self.assertFalse(np.array_equal(
            replay.healthy.history[PORTFOLIO, :, RWA], replay.incident.history[PORTFOLIO, :, RWA],
        ))

    def test_scoring_pair_matches_expected_loss_and_mixed_pair_keeps_both_effects(self):
        scoring = build_replay_history(np.random.default_rng(43), "scoring", "known")
        self.assertEqual(scoring.matching_metric, "expected_loss_12m")
        self.assertEqual(scoring.healthy.published[-1].expected_loss, scoring.incident.published[-1].expected_loss)
        self.assertEqual(scoring.healthy.published[-1].rwa, scoring.incident.published[-1].rwa)
        mixed = build_replay_history(np.random.default_rng(44), "positions", "known", secondary="scoring")
        self.assertEqual([fault.cause for fault in mixed.faults], ["positions", "scoring"])
        self.assertLess(mixed.faults[0].source_day, mixed.faults[1].source_day)
        close = mixed.incident.published[-1]
        self.assertGreater(len(close.rows), len({row["exposure_id"] for row in close.rows}))
        self.assertGreater(max(row["pd_12m"] for row in close.rows), 1)
        self.assertEqual(mixed.healthy.published[-1].rwa, close.rwa)

    def test_alternate_lineage_changes_arrival_and_panels_keep_pairs_together(self):
        old = build_replay_history(np.random.default_rng(45), "reference", "known").faults[0]
        held = build_replay_history(np.random.default_rng(45), "reference", "held_out").faults[0]
        self.assertEqual(old.source_day, held.source_day)
        self.assertEqual(held.positions_day, old.positions_day + 1)
        panels = replay_panels(10, 10, 10, 45)
        seen = set()
        previous = -1
        mixed = 0
        for episodes in panels.values():
            self.assertLess(previous, episodes[0].day - WINDOW + 1)
            previous = episodes[-1].day
            for healthy, incident in zip(episodes[::2], episodes[1::2], strict=True):
                self.assertEqual(healthy.pair_id, incident.pair_id)
                self.assertNotIn(incident.pair_id, seen)
                seen.add(incident.pair_id)
                mixed += incident.secondary_cause is not None
        self.assertGreater(mixed, 0)

    def test_mixed_metrics_credit_both_sources_only_after_an_alert(self):
        episodes = replay_panels(10, 5, 5, 47)["training"]
        mixed = next(item for item in episodes if item.secondary_cause)
        ranks = [(mixed.cause, mixed.secondary_cause)] * 2
        alert = evaluate_predictions([episodes[0], mixed], [0.1, 0.9], ranks, threshold=0.5)
        missed = evaluate_predictions([episodes[0], mixed], [0.1, 0.4], ranks, threshold=0.5)
        self.assertEqual(alert["mixed"]["incidents"], 1)
        self.assertEqual(alert["mixed"]["both_top3_hits"], 1)
        self.assertEqual(missed["mixed"]["both_top3_hits"], 0)

    def test_dataset_exports_raw_slices_blocks_and_labels_as_separate_arrays(self):
        from dataguard.portfolio_replay_history import export_replay_dataset

        panels = replay_panels(5, 5, 5, 7)
        with TemporaryDirectory() as place:
            path = Path(place) / "dataset.npz"
            export_replay_dataset(path, panels)
            with np.load(path, allow_pickle=False) as archive:
                self.assertEqual(archive["future_history"].shape, (10, len(NODES), WINDOW, len(FEATURES)))
                self.assertTrue(np.isnan(archive["future_history"]).any())
                self.assertEqual(list(archive["future_pair_id"][::2]), list(archive["future_pair_id"][1::2]))
                self.assertEqual(list(archive["future_primary"][::2]), [""] * 5)
                self.assertEqual(archive["unseen_topology_graph"].shape, (10, len(NODES), len(NODES)))

    @unittest.skipUnless(
        importlib.util.find_spec("torch") and importlib.util.find_spec("sklearn"),
        "PyTorch and scikit-learn are optional experiment dependencies",
    )
    def test_existing_experiment_compares_on_replayed_books(self):
        import json

        from dataguard.portfolio_incident_experiment import run_experiment

        with TemporaryDirectory() as place:
            report = run_experiment(
                dataset="replay", train_pairs=10, validation_pairs=5, test_pairs=5, epochs=1, seed=45,
                weights_folder=Path(place),
            )
            self.assertTrue((Path(place) / report["dataset_artifact"]["filename"]).is_file())
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["dataset_version"], "portfolio-position-replay-v1")
        self.assertIn("reconciliation_rules", report["models"])
        self.assertEqual(report["models"]["tcn"]["unseen_topology"]["predictions"], 10)
        for model in report["models"].values():
            self.assertLessEqual(model["validation"]["false_alarm_rate"], report["false_alarm_budget"])


if __name__ == "__main__":
    unittest.main()
