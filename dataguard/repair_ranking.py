"""Offline strategy ranking for comparable repairs of one kind in one connection."""

from decimal import Decimal
from math import isfinite


def loss(passed, kind, value, reference):
    """Bounded cost, with no training label for unverified outcomes."""
    if passed is None:
        return None
    if not passed:
        return 1.0
    if reference is None or value is None:
        return None
    if kind in {"account", "journal", "identifier"}:
        return float(value != reference)
    if kind != "amount":
        raise ValueError("Нет правила сравнения для этого типа.")
    value, target = Decimal(str(value)), Decimal(str(reference))
    if not value.is_finite() or not target.is_finite():
        return None
    if not target:
        return float(value != 0)
    return float(min(Decimal(1), abs(value - target) / abs(target)))


def rank(history, strategies, affected_rows):
    """Oldest first: (strategy, affected row count, observed loss). Never execute a repair."""
    options = list(dict.fromkeys(strategies))
    if len(options) < 2:
        return None
    samples = [(action, size, cost) for action, size, cost in history
               if action in options and cost is not None and 0 <= cost <= 1 and isfinite(size) and size > 0]
    split = len(samples) * 4 // 5
    past, recent = samples[:split], samples[split:]
    for option in options:
        sizes = [size for action, size, _ in past if action == option]
        if (len(sizes) < 20 or not min(sizes) <= affected_rows <= max(sizes)
                or sum(action == option for action, _, _ in recent) < 5):
            return None
    try:
        from sklearn.ensemble import RandomForestRegressor
    except ImportError:
        return None

    def features(action, size):
        return [size, *(int(action == name) for name in options)]

    def fit(rows):
        model = RandomForestRegressor(n_estimators=48, min_samples_leaf=5, random_state=42, n_jobs=1)
        return model.fit([features(a, n) for a, n, _ in rows], [y for _, _, y in rows])

    # Require improvement over each strategy's historical mean on unseen later cases.
    means = {}
    for option in options:
        costs = [cost for action, _, cost in past if action == option]
        means[option] = sum(costs) / len(costs)
    prediction = fit(past).predict([features(a, n) for a, n, _ in recent])
    baseline = sum((means[a] - cost) ** 2 for a, _, cost in recent)
    error = sum((estimate - row[2]) ** 2 for estimate, row in zip(prediction, recent))
    if error >= baseline:
        return None
    costs = fit(samples).predict([features(option, affected_rows) for option in options])
    ordered = sorted(zip(costs, options))
    if ordered[1][0] - ordered[0][0] < 1e-9:
        return None
    return [option for _, option in ordered]
