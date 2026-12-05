"""Reproduce synthetic bank data-quality benchmarks on a CPU."""

import argparse
import json
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .etl_risk_experiment import MIN_RECALL_GAIN, alert_metrics, calibrate_threshold, split_runs


FALSE_ALARM_BUDGET = 0.05


@dataclass(frozen=True)
class Case:
    title: str
    description: str
    features: tuple[str, ...]


@dataclass(frozen=True)
class Observation:
    day: date
    features: tuple[float, ...]
    incident: int


CASES = {
    "cards": Case(
        "Карты", "Доли авторизаций и клиринга по каналу расходятся после ошибки загрузки.",
        ("authorization_share", "clearing_share", "refund_share"),
    ),
    "payments": Case(
        "Платежи", "Задержка расчётов превышает ожидаемую при текущей нагрузке и числе окон клиринга.",
        ("instructions_count", "clearing_windows", "weekend", "settlement_p95_minutes"),
    ),
    "deposits": Case(
        "Вклады", "На момент публикации часть счетов отсутствует или остатки взяты из устаревшего снимка.",
        ("account_coverage", "unchanged_share", "posted_to_control_total", "late_partition_share", "weekend"),
    ),
}


def card_features(rng, index, weekend, incident):
    share = 0.24 + 0.045 * weekend + 0.065 * math.sin(index / 20) + rng.gauss(0, 0.025)
    settlement = share + rng.gauss(0, 0.006)
    refunds = 0.015 + 0.05 * share + rng.gauss(0, 0.003)
    if incident:
        # Replay an older channel mix. Each individual share can still look plausible.
        settlement += rng.choice((-1, 1)) * rng.uniform(0.026, 0.085)
    return share, max(0, settlement), refunds


def payment_features(rng, index, weekend, incident):
    volume = rng.randint(8_000, 55_000) + (7_000 if index % 30 == 29 else 0)
    windows = rng.randint(1, 5)
    load = volume / (10_000 * windows)
    expected = 5 + 2.5 * load + 6 * weekend + 4 * max(0, load - 1.8) ** 2
    delay = expected + rng.gauss(0, 1.2 + load / 3)
    if incident:
        delay += rng.uniform(5, 23)
    return volume, windows, weekend, max(0, delay)


def deposit_features(rng, index, weekend, incident):
    late = rng.uniform(0, 0.15)
    coverage = rng.uniform(0.985, 1.0) - 0.13 * late
    unchanged = rng.uniform(0.67, 0.83) + 0.075 * weekend
    total = rng.gauss(1.0, 0.012 if index % 30 < 27 else 0.022)
    if incident and rng.random() < 0.5:
        coverage -= rng.uniform(0.012, 0.05)
        total -= rng.uniform(0.014, 0.04)
    elif incident:
        unchanged += rng.uniform(0.08, 0.18)
        late += rng.uniform(0.02, 0.11)
    return coverage, min(1.0, unchanged), total, late, weekend


def observations(case, *, seed):
    generate = {"cards": card_features, "payments": payment_features, "deposits": deposit_features}[case]
    rng = random.Random(seed)
    start = date(2022, 1, 1)
    history = []
    for index in range(1200):
        day = start + timedelta(days=index)
        incident = int(rng.random() < 0.09)
        features = generate(rng, index, int(day.weekday() >= 5), incident)
        history.append(Observation(day, features, incident))
    return history


def split_history(history):
    # Independent control labels are assumed to become available on the following day.
    timing = [(row.day, row.day + timedelta(days=1)) for row in history]
    return split_runs(history, timing)


def fit_card_models(x, y, seed):
    import numpy as np
    from sklearn.covariance import LedoitWolf
    from sklearn.ensemble import IsolationForest
    from sklearn.preprocessing import StandardScaler

    healthy = x[y == 0]
    center = np.median(healthy, axis=0)
    scale = np.maximum(1e-8, np.median(np.abs(healthy - center), axis=0))
    forest = IsolationForest(n_estimators=100, random_state=seed, n_jobs=1).fit(healthy)
    standard = StandardScaler().fit(healthy)
    cov = LedoitWolf().fit(standard.transform(healthy))
    return {
        "share_gap": lambda rows: np.abs(rows[:, 1] - rows[:, 0]),
        "median_mad": lambda rows: np.max(np.abs(rows - center) / scale, axis=1),
        "isolation_forest": lambda rows: -forest.score_samples(rows),
        "shrinkage_covariance": lambda rows: cov.mahalanobis(standard.transform(rows)),
    }


def fit_payment_models(x, y, seed):
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    def context(rows):
        load = rows[:, 0] / (10_000 * rows[:, 1])
        return np.column_stack((load, load**2, rows[:, 2]))

    healthy = x[y == 0]
    inputs, duration = context(healthy), healthy[:, -1]
    ridge = make_pipeline(StandardScaler(), Ridge()).fit(inputs, duration)
    quantile = HistGradientBoostingRegressor(
        loss="quantile", quantile=0.90, max_iter=110, max_leaf_nodes=15,
        min_samples_leaf=15, early_stopping=False, random_state=seed,
    ).fit(inputs, duration)
    return {
        "ridge": lambda rows: rows[:, -1] - ridge.predict(context(rows)),
        "quantile_boosting": lambda rows: rows[:, -1] - quantile.predict(context(rows)),
    }


def fit_deposit_models(x, y, seed):
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    logistic = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000)).fit(x, y)
    boosting = HistGradientBoostingClassifier(
        max_iter=100, max_leaf_nodes=9, min_samples_leaf=15, learning_rate=0.08,
        early_stopping=False, random_state=seed,
    ).fit(x, y)
    return {
        "logistic": lambda rows: logistic.predict_proba(rows)[:, 1],
        "classification_boosting": lambda rows: boosting.predict_proba(rows)[:, 1],
    }


def metrics(scores, labels, threshold):
    from sklearn.metrics import average_precision_score

    result = alert_metrics(scores, labels, threshold)
    return {
        "healthy": int(result["healthy"]), "incidents": int(result["missed"]),
        "detected": int(result["detected"]), "false_alarms": int(result["false_alarms"]),
        "recall": float(result["recall"]), "false_alarm_rate": float(result["false_alarms_per_100_healthy"] / 100),
        "average_precision": float(average_precision_score(labels, scores)),
    }


def evaluate_case(case, fit, seed):
    import numpy as np

    train, calibration, test = split_history(observations(case, seed=seed))
    labeled_blocks = [(np.array([row.features for row in block]), np.array([row.incident for row in block]))
                      for block in (train, calibration, test)]
    train_data, (cal_x, cal_y), (test_x, test_y) = labeled_blocks
    results = {}
    for name, predict in fit(*train_data, seed).items():
        cal_scores = predict(cal_x)
        threshold = calibrate_threshold(cal_scores, cal_y, FALSE_ALARM_BUDGET)
        results[name] = {
            "threshold": threshold, "calibration": metrics(cal_scores, cal_y, threshold),
            "test": metrics(predict(test_x), test_y, threshold),
        }
    spec = CASES[case]
    baseline = next(iter(results))
    reference = results[baseline]["test"]
    eligible = {name: result["test"]["recall"] for name, result in results.items() if name != baseline
                and result["test"]["false_alarm_rate"] <= FALSE_ALARM_BUDGET
                and result["test"]["recall"] >= reference["recall"] + MIN_RECALL_GAIN}
    return {
        "title": spec.title, "description": spec.description, "features": spec.features,
        "sizes": {"train": len(train), "calibration": len(calibration), "test": len(test)},
        "test_period": [test[0].day.isoformat(), test[-1].day.isoformat()],
        "baseline": baseline, "candidate": max(eligible, key=eligible.get) if eligible else None,
        "models": results,
    }


def benchmark(*, seed=103):
    from sklearn import __version__
    from threadpoolctl import threadpool_limits

    fitters = {"cards": fit_card_models, "payments": fit_payment_models, "deposits": fit_deposit_models}
    with threadpool_limits(limits=1):
        cases = {case: evaluate_case(case, fit, seed) for case, fit in fitters.items()}
    return {
        "data": "synthetic", "scikit_learn": __version__, "seed": seed,
        "false_alarm_budget": FALSE_ALARM_BUDGET, "min_recall_gain": MIN_RECALL_GAIN, "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=103)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 0 <= args.seed < 2**32:
        parser.error("--seed должен быть целым числом от 0 до 4294967295")
    try:
        result = json.dumps(benchmark(seed=args.seed), ensure_ascii=False, indent=2, allow_nan=False)
    except ModuleNotFoundError as error:
        if error.name != "sklearn":
            raise
        parser.exit(2, "Установи зависимость: python -m pip install scikit-learn==1.8.0\n")
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    else:
        print(result)


if __name__ == "__main__":
    main()
