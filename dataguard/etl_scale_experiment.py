"""Compare how ETL deadline models learn from larger samples and transfer to a new workflow."""

import argparse
import json
import random
from dataclasses import dataclass

from .demo_models import FEATURES
from .etl_risk_experiment import ALERT_BUDGET, evaluate_blocks, expected_remaining


KNOWN_PIPELINES = ("posting", "deposit_rollup", "limits")
HELD_OUT_PIPELINE = "reconciliation"
TRAINING_SIZES = (1000, 4000, 16000)


@dataclass(frozen=True)
class SimulatedRun:
    position: int
    pipeline: str
    features: tuple[int, ...]
    outcome: int


def simulate_workflows(start, count, pipelines, seed):
    generator = random.Random(seed)
    runs = []
    for position in range(start, start + count):
        pipeline = pipelines[position % len(pipelines)]
        peak = position % 84 >= 76
        lag = generator.randrange(8, 63) + 10 * peak
        retries = generator.randrange(6)
        queue = generator.randrange(8, 90) + 13 * peak
        throughput = generator.randrange(24, 101)
        if pipeline == "posting":
            queue = max(0, queue - 8)
            throughput = min(100, throughput + 6)
        elif pipeline == "limits":
            lag += 5
        elif pipeline == HELD_OUT_PIPELINE:
            queue += 12
            throughput = max(0, throughput - 10)

        features = (lag, retries, queue, throughput)
        remaining = expected_remaining(features) - 5 + generator.gauss(0, 4)
        if pipeline in {"deposit_rollup", HELD_OUT_PIPELINE}:
            queue_limit, speed_limit = (64, 46) if pipeline == "deposit_rollup" else (51, 60)
            if queue >= queue_limit and throughput <= speed_limit:
                remaining += 12
        if pipeline in {"limits", HELD_OUT_PIPELINE} and lag >= 32 and retries >= 3:
            remaining += min(12, 2 ** (retries - 2))
        runs.append(SimulatedRun(position, pipeline, features, int(remaining > 30)))
    return runs


def build_experiment(training_size, validation_size, test_size, seed):
    validation_end = training_size + validation_size
    known = simulate_workflows(0, validation_end + test_size, KNOWN_PIPELINES, seed)
    return {
        "training": known[:training_size],
        "validation": known[training_size:validation_end],
        "known_future": known[validation_end:],
        "unseen_pipeline": simulate_workflows(validation_end, test_size, (HELD_OUT_PIPELINE,), seed + 1),
    }


def model_rows(runs):
    return [(run.features, run.outcome) for run in runs]


def run_experiment(train_sizes=TRAINING_SIZES, *, validation_size=3000, test_size=3000, seed=427):
    if not train_sizes or min(train_sizes) < 1:
        raise ValueError("At least one positive training size is required.")
    if validation_size < len(KNOWN_PIPELINES) or test_size < len(KNOWN_PIPELINES):
        raise ValueError("Validation and test periods must cover all known workflows.")
    panels = build_experiment(max(train_sizes), validation_size, test_size, seed)
    validation = model_rows(panels["validation"])
    known_future = panels["known_future"]
    tests = {
        "known_future": model_rows(known_future),
        "unseen_pipeline": model_rows(panels["unseen_pipeline"]),
        **{
            f"pipeline:{pipeline}": model_rows(run for run in known_future if run.pipeline == pipeline)
            for pipeline in KNOWN_PIPELINES
        },
    }
    return {
        "data": "synthetic", "seed": seed, "features": FEATURES, "false_alarm_budget": ALERT_BUDGET,
        "known_pipelines": KNOWN_PIPELINES, "unseen_pipeline": HELD_OUT_PIPELINE,
        "validation_size": validation_size, "test_sizes": {name: len(sample) for name, sample in tests.items()},
        "learning_curve": [
            {"training_size": size, "models": evaluate_blocks(
                model_rows(panels["training"][-size:]), validation, tests, include_neural=True,
            )}
            for size in train_sizes
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=427)
    args = parser.parse_args()
    try:
        print(json.dumps(run_experiment(seed=args.seed), indent=2, allow_nan=False))
    except ModuleNotFoundError as error:
        if error.name != "sklearn":
            raise
        parser.exit(2, "Install the experiment dependency with: python -m pip install scikit-learn==1.8.0\n")


if __name__ == "__main__":
    main()
