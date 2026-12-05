"""Train the demo risk model and export fixtures for browser inference."""

import argparse
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, pstdev

from .table_checks import score_metric


FEATURES = ("lag", "retries", "queue", "throughput")
METRICS = ("row_count", "null_rate", "mean_amount")


def logistic(logit):
    return 1 / (1 + math.exp(-logit))


def simulate_runs():
    randomizer = random.Random(427)
    runs = []
    for _ in range(1600):
        lag = randomizer.randrange(66)
        retries = randomizer.randrange(6)
        queue = randomizer.randrange(8, 96)
        throughput = randomizer.randrange(18, 101)
        # Observed telemetry precedes a separate draw for future delay.
        minutes_to_finish = (
            0.24 * lag + 2.2 * retries + 0.17 * queue + 0.13 * (100 - throughput)
            + randomizer.gauss(0, 3.8)
        )
        runs.append(((lag, retries, queue, throughput), int(minutes_to_finish > 30)))
    return runs


def predict_risk(model, signals):
    features = [
        (signals[name] - offset) / scale
        for name, offset, scale in zip(model["features"], model["means"], model["scales"])
    ]
    return logistic(model["bias"] + sum(weight * value for weight, value in zip(model["weights"], features)))


def evaluate(model, runs, threshold):
    counts = dict.fromkeys(("tp", "fp", "tn", "fn"), 0)
    for features, outcome in runs:
        inputs = dict(zip(FEATURES, features))
        alert = predict_risk(model, inputs) >= threshold
        counts[("tp" if outcome else "fp") if alert else ("fn" if outcome else "tn")] += 1
    tp, fp, tn, fn = (counts[key] for key in counts)
    return {
        "test_size": len(runs),
        "confusion": counts,
        "precision": tp / max(1, tp + fp),
        "recall": tp / max(1, tp + fn),
        "false_positive_rate": fp / max(1, fp + tn),
    }


def train_risk_model():
    runs = simulate_runs()
    training, validation, test = runs[:1000], runs[1000:1300], runs[1300:]
    columns = list(zip(*(features for features, _ in training)))
    means = [mean(values) for values in columns]
    scales = [pstdev(values) for values in columns]
    normalized = [
        ([(value - offset) / scale for value, offset, scale in zip(features, means, scales)], outcome)
        for features, outcome in training
    ]
    bias = 0.0
    weights = [0.0] * len(FEATURES)
    rate = 0.2 / len(normalized)
    for _ in range(250):
        bias_gradient = 0.0
        gradient = [0.0] * len(FEATURES)
        for features, outcome in normalized:
            error = logistic(bias + sum(weight * value for weight, value in zip(weights, features))) - outcome
            bias_gradient += error
            for index, value in enumerate(features):
                gradient[index] += error * value
        bias -= rate * bias_gradient
        weights = [weight - rate * change for weight, change in zip(weights, gradient)]

    model = {
        "version": "logistic-v1",
        "features": FEATURES,
        "means": means,
        "scales": scales,
        "weights": weights,
        "bias": bias,
        "horizonMinutes": 30,
        "trainingSize": len(training),
        "validationSize": len(validation),
    }
    # Select the highest recall under the alert budget using validation only.
    candidates = []
    for threshold in (0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.90, 1.0):
        results = evaluate(model, validation, threshold)
        if results["false_positive_rate"] <= 0.10:
            candidates.append((results["recall"], -threshold))
    model["threshold"] = -max(candidates)[1]
    model["evaluation"] = evaluate(model, test, model["threshold"])
    return model


def simulate_profiles(seed, volume, amount):
    randomizer = random.Random(seed)
    target = date(2026, 12, 4)
    history = []
    for offset in range(90, 0, -1):
        day = target - timedelta(days=offset)
        history.append({
            "date": day.isoformat(),
            "row_count": volume + randomizer.randint(-90, 90),
            "null_rate": round(randomizer.uniform(0.001, 0.006), 4),
            "mean_amount": amount + randomizer.randint(-100, 100),
        })
    return history


def build_demo():
    risk = train_risk_model()
    loans = simulate_profiles(126, 1240, 18600)
    deposits = simulate_profiles(429, 860, 53700)
    scenarios = {}
    fixtures = [
        ("loan_duplicate", "Дубль погашения", "Кредиты", "banking.loan_movements", "Greenplum",
         loans, (1814, 0.003, 24730), (8, 1, 38, 89), "Повторная доставка кредитного пакета"),
        ("deposit_delay", "Задержка снимка АБС", "Вклады", "banking.deposit_movements", "Impala",
         deposits, (0, None, None), (64, 5, 85, 24), "Снимок вкладов ещё не поступил"),
        ("healthy", "Штатный запуск", "Кредиты", "banking.loan_movements", "Greenplum",
         loans, (1240, 0.0034, 18600), (3, 0, 18, 97), "Поставка завершена в штатном режиме"),
    ]
    for key, label, product, table, engine, history, latest, features, event in fixtures:
        current = dict(zip(METRICS, latest))
        telemetry = dict(zip(FEATURES, features))
        expected = {}
        for metric in METRICS:
            signal = score_metric(metric, current[metric], [day[metric] for day in history])
            if signal["p_value"] is not None:
                signal["status"] = "anomaly" if signal["p_value"] <= 0.05 else "ok"
            expected[metric] = signal
        scenarios[key] = {
            "id": key, "label": label, "product": product, "table": table, "engine": engine,
            "history": history, "current": current, "telemetry": telemetry, "event": event,
            "expected": expected, "expectedRisk": predict_risk(risk, telemetry),
        }
    return {"date": "2026-12-04", "alpha": 0.05, "risk": risk, "scenarios": scenarios}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    arguments.output.write_text(json.dumps(build_demo(), ensure_ascii=False, separators=(",", ":")) + "\n")
