"""Compare CPU risk models on simulated ETL runs before selecting a deployment candidate."""

import argparse
import csv
import json
import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path

from .demo_models import FEATURES, simulate_runs


ALERT_BUDGET = 0.10
MIN_RECALL_GAIN = 0.05
HORIZON_MINUTES = 30


@dataclass(frozen=True)
class ObservedRun:
    observed_at: datetime
    outcome_known_at: datetime
    features: tuple[float, ...]
    missed: int


def timestamp(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise ValueError("A time zone is required.")
    return value.astimezone(timezone.utc)


def load_history(source):
    reader = csv.DictReader(source)
    fields = {"run_id", "observed_at", "deadline_at", "published_at", "outcome_known_at", *FEATURES}
    if not fields.issubset(reader.fieldnames or ()):
        raise ValueError("CSV must contain: " + ", ".join(sorted(fields)))
    seen = set()
    records = []
    for row in reader:
        try:
            run = row["run_id"].strip()
            observed = timestamp(row["observed_at"])
            deadline = timestamp(row["deadline_at"])
            published = timestamp(row["published_at"]) if row["published_at"] else None
            known = timestamp(row["outcome_known_at"])
            features = tuple(float(row[name]) for name in FEATURES)
            if not run or run in seen:
                raise ValueError("Run IDs must be nonempty and unique.")
            if deadline - observed != timedelta(minutes=HORIZON_MINUTES):
                raise ValueError("Use a snapshot 30 minutes before the publication deadline.")
            if known < deadline or (published is not None and not observed < published <= known):
                raise ValueError("Use a run still open at the snapshot with a finalized deadline outcome.")
            if any(not math.isfinite(value) or value < 0 for value in features):
                raise ValueError("Telemetry values must be finite and nonnegative.")
        except (ValueError, TypeError, AttributeError, OverflowError) as error:
            raise ValueError(f"Invalid history row {reader.line_num}. Check the CSV field definitions.") from error
        seen.add(run)
        records.append(ObservedRun(observed, known, features, int(published is None or published > deadline)))
    return sorted(records, key=lambda record: record.observed_at)


def split_runs(runs, timing=None):
    train_end, validation_end = 5 * len(runs) // 8, 13 * len(runs) // 16
    training, validation, test = runs[:train_end], runs[train_end:validation_end], runs[validation_end:]
    if timing and validation and test:
        first_validation, first_test = timing[train_end][0], timing[validation_end][0]
        training = [run for run, (_, known) in zip(training, timing[:train_end], strict=True)
                    if known < first_validation]
        validation = [run for run, (_, known) in zip(validation, timing[train_end:validation_end], strict=True)
                      if known < first_test]
    return training, validation, test


def expected_remaining(features):
    lag, retries, queue, throughput = features
    return 0.24 * lag + 2.2 * retries + 0.17 * queue + 0.13 * (100 - throughput)


def simulate_contention_runs():
    """Keep the original telemetry distribution and inject two resource interactions."""
    randomizer = random.Random(1837)
    runs = []
    for features, _ in simulate_runs():
        lag, retries, queue, throughput = features
        congestion = 12 if queue >= 64 and throughput <= 46 else 0
        backoff = min(12, 2 ** (retries - 2)) if lag >= 30 and retries >= 3 else 0
        minutes = expected_remaining(features) - 6 + congestion + backoff + randomizer.gauss(0, 3.8)
        runs.append((features, int(minutes > 30)))
    return runs


def interaction_features(features):
    lag, retries, queue, throughput = features
    return (*features, queue * (100 - throughput), lag * retries)


def calibrate_threshold(scores, outcomes, false_alarm_budget):
    """Select the most true alerts on validation without separating equal scores."""
    ranked = sorted(zip(scores, outcomes, strict=True), reverse=True)
    healthy = len(ranked) - sum(outcomes)
    best_threshold = None
    best_caught = caught = false_alarms = 0
    for threshold, group in groupby(ranked, key=lambda pair: pair[0]):
        labels = [label for _, label in group]
        caught += sum(labels)
        false_alarms += len(labels) - sum(labels)
        if false_alarms > healthy * false_alarm_budget:
            break
        if caught > best_caught:
            best_caught, best_threshold = caught, float(threshold)
    return best_threshold


def alert_metrics(scores, outcomes, threshold):
    healthy = len(outcomes) - sum(outcomes)
    missed = sum(outcomes)
    detected = false_alarms = 0
    for score, outcome in zip(scores, outcomes, strict=True):
        if threshold is not None and score >= threshold:
            detected += outcome
            false_alarms += 1 - outcome
    return {
        "healthy": healthy, "missed": missed, "detected": detected, "false_alarms": false_alarms,
        "alerts": detected + false_alarms,
        "recall": detected / max(1, missed),
        "false_alarms_per_100_healthy": 100 * false_alarms / max(1, healthy),
    }


def compare_recall(models, budget):
    candidate = models["gradient_boosting"]["test"]
    eligible = [
        name for name, result in models.items()
        if name != "gradient_boosting" and result["test"]["false_alarms_per_100_healthy"] <= 100 * budget
    ]
    reference = max(eligible, key=lambda name: models[name]["test"]["recall"]) if eligible else None
    gain = candidate["recall"] - models[reference]["test"]["recall"] if reference else None
    enough_gain = gain is not None and (gain >= MIN_RECALL_GAIN or math.isclose(gain, MIN_RECALL_GAIN))
    return {
        "passes": enough_gain and candidate["false_alarms_per_100_healthy"] <= 100 * budget,
        "reference": reference, "recall_gain": gain, "minimum_recall_gain": MIN_RECALL_GAIN,
    }


def evaluate_blocks(training, validation, tests, budget=ALERT_BUDGET, *, include_neural=False):
    # Optional training dependency. The workspace and browser demo import neither sklearn nor these models.
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import average_precision_score
    from sklearn.neural_network import MLPClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from threadpoolctl import threadpool_limits

    if not 0 <= budget <= 1:
        raise ValueError("The false alarm budget must be between zero and one.")
    if any({label for _, label in sample} != {0, 1} for sample in (training, validation)):
        raise ValueError("Training and validation must contain healthy runs and deadline misses.")
    if any(not sample for sample in tests.values()):
        raise ValueError("Each test group must contain at least one run.")
    train_x, train_y = zip(*training)
    validation_x, validation_y = zip(*validation)
    test_data = {name: tuple(zip(*sample)) for name, sample in tests.items()}
    results = {}

    def report(name, predict):
        validation_scores = predict(validation_x)
        threshold = calibrate_threshold(validation_scores, validation_y, budget)
        test_results = {}
        for group, (test_x, test_y) in test_data.items():
            test_scores = predict(test_x)
            test_results[group] = {
                **alert_metrics(test_scores, test_y, threshold),
                "average_precision": float(average_precision_score(test_y, test_scores))
                if 0 < sum(test_y) < len(test_y) else None,
            }
        results[name] = {
            "threshold": threshold,
            "validation": alert_metrics(validation_scores, validation_y, threshold),
            "tests": test_results,
        }

    def fit_classifier(name, model, transform=tuple):
        model.fit([transform(row) for row in train_x], train_y)
        report(name, lambda rows: model.predict_proba([transform(row) for row in rows])[:, 1])

    with threadpool_limits(limits=1):
        report("slack_rule", lambda rows: list(map(expected_remaining, rows)))
        for name, transform in (("logistic", tuple), ("logistic_interactions", interaction_features)):
            fit_classifier(name, make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000)), transform)
        fit_classifier("gradient_boosting", HistGradientBoostingClassifier(
            max_iter=140, max_leaf_nodes=7, min_samples_leaf=20,
            learning_rate=0.07, l2_regularization=1.0, early_stopping=False, random_state=427,
        ))
        if include_neural:
            fit_classifier("mlp", make_pipeline(StandardScaler(), MLPClassifier(
                hidden_layer_sizes=(32, 16), alpha=0.01, early_stopping=True,
                n_iter_no_change=15, max_iter=150, random_state=427,
            )))
    return results


def compare_models(runs, budget=ALERT_BUDGET, *, timing=None):
    training, validation, test = split_runs(runs, timing)
    if {label for _, label in test} != {0, 1}:
        raise ValueError("The test block must contain healthy runs and deadline misses.")
    models = evaluate_blocks(training, validation, {"test": test}, budget)
    results = {
        name: {"threshold": model["threshold"], "validation": model["validation"], "test": model["tests"]["test"]}
        for name, model in models.items()
    }
    return {
        "features": FEATURES, "horizon_minutes": HORIZON_MINUTES, "false_alarm_budget": budget,
        "sizes": {"train": len(training), "validation": len(validation), "test": len(test)},
        "models": results, "boosting_gate": compare_recall(results, budget),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--dataset", choices=("both", "additive", "contention"), default="both")
    source_group.add_argument("--history-csv", type=Path, help="Local snapshots with finalized publication outcomes")
    args = parser.parse_args()
    datasets = {"additive": simulate_runs, "contention": simulate_contention_runs}
    try:
        if args.history_csv:
            with args.history_csv.open(newline="", encoding="utf-8-sig") as source:
                history = load_history(source)
            runs = [(record.features, record.missed) for record in history]
            timing = [(record.observed_at, record.outcome_known_at) for record in history]
            result = {"history": compare_models(runs, timing=timing)}
            data = "imported"
        else:
            result = {
                name: compare_models(generate())
                for name, generate in datasets.items() if args.dataset in ("both", name)
            }
            data = "synthetic"
    except ModuleNotFoundError as error:
        if error.name != "sklearn":
            raise
        parser.exit(2, "Install the experiment dependency with: python -m pip install scikit-learn==1.8.0\n")
    except (OSError, ValueError) as error:
        parser.exit(2, str(error) + "\n")
    print(json.dumps({"data": data, "comparisons": result}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
