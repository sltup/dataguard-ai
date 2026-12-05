"""Compare consecutive month-end observations with a robust historical baseline."""

from calendar import monthrange
from datetime import date
from statistics import median

from .analytics import day, number


MIN_BASELINE = 6
MIN_THRESHOLD = 0.10
MAD_SCALE = 1.4826
ROBUST_SIGMAS = 3.5
SEASON_PERIOD = 12
CUSUM_MONTHS = 6
CUSUM_THRESHOLD = 5.0


def month_end(target, months_back=0):
    year, month = divmod(target.year * 12 + target.month - 1 - months_back, 12)
    return date(year, month + 1, monthrange(year, month + 1)[1])


def relative_change(previous, current):
    scale = max(abs(previous), abs(current))
    return float((current - previous) / scale) if scale else 0.0


def median_deviation(values, center):
    return median(abs(value - center) for value in values)


def fit_seasonal_level(values):
    """Estimate trend from like-month pairs and fit a level for each month of the year."""
    annual_changes = [
        current - previous
        for previous, current in zip(values, values[SEASON_PERIOD:])
        if previous is not None and current is not None
    ]
    if len(annual_changes) < 4:
        return None
    slope = median(annual_changes) / SEASON_PERIOD
    by_month = {}
    for index, value in enumerate(values):
        if value is not None:
            by_month.setdefault(index % SEASON_PERIOD, []).append(value - slope * index)
    return slope, {month: median(levels) for month, levels in by_month.items()}


def seasonal_prediction(model, index):
    if model is not None:
        slope, by_month = model
        level = by_month.get(index % SEASON_PERIOD)
        if level is not None:
            return level + slope * index
    return None


def seasonal_signal(values):
    forecast = seasonal_prediction(fit_seasonal_level(values[:-1]), len(values) - 1)
    residuals = []
    for index in range(max(SEASON_PERIOD, len(values) - 13), len(values) - 1):
        prediction = seasonal_prediction(fit_seasonal_level(values[:index]), index)
        if prediction is not None and values[index] is not None:
            residuals.append(relative_change(prediction, values[index]))
    result = {
        "status": "insufficient_history", "forecast": str(forecast) if forecast is not None else None,
        "calibration_months": len(residuals),
    }
    if forecast is None or len(residuals) < MIN_BASELINE:
        return result
    residual = relative_change(forecast, values[-1])
    center = median(residuals)
    threshold = max(MIN_THRESHOLD, ROBUST_SIGMAS * MAD_SCALE * median_deviation(residuals, center))
    return {
        **result, "status": "anomaly" if abs(residual - center) > threshold else "normal",
        "residual": residual, "median_residual": center, "threshold": threshold,
    }


def cusum_signal(values):
    split = len(values) - CUSUM_MONTHS
    reference = [value for value in values[:split] if value is not None]
    if len(reference) < 8:
        return {"status": "insufficient_history", "reference_months": len(reference)}
    seasonal = fit_seasonal_level(values[:split])
    predictions = [seasonal_prediction(seasonal, index) for index in range(len(values))]
    adjusted = all(value is not None for value in predictions)
    if not adjusted:
        predictions = [median(reference)] * len(values)
    reference_residuals = [
        relative_change(expected, actual)
        for expected, actual in zip(predictions[:split], values[:split])
        if actual is not None
    ]
    center = median(reference_residuals)
    scale = max(0.03, MAD_SCALE * median_deviation(reference_residuals, center))
    positive = negative = 0.0
    recent_months = 0
    for expected, actual in zip(predictions[split:], values[split:]):
        if actual is None:
            positive = negative = 0.0
            recent_months = 0
            continue
        recent_months += 1
        score = (relative_change(expected, actual) - center) / scale
        # Bound one month's contribution so a single shock cannot signal a sustained shift.
        score = max(-2.0, min(2.0, score))
        positive = max(0.0, positive + score - 0.5)
        negative = max(0.0, negative - score - 0.5)
    evidence = max(positive, negative)
    flagged = evidence > CUSUM_THRESHOLD
    status = "anomaly" if flagged else "normal"
    if recent_months < 4:
        status = "insufficient_history"
    return {
        "status": status, "baseline": "seasonal" if adjusted else "level",
        "score": evidence, "threshold": CUSUM_THRESHOLD, "reference_months": len(reference),
        "consecutive_months": recent_months,
        "direction": ("up" if positive > negative else "down") if flagged else None,
    }


def summarize_monthly(rows, target, history_months):
    dates = [month_end(target, offset) for offset in range(history_months, -1, -1)]
    observations = {period: [] for period in dates}
    for raw_date, raw_value in rows:
        period = day(raw_date)
        if period in observations:
            observations[period].append(number(raw_value))

    values = []
    points = []
    for period, versions in observations.items():
        value = versions[0] if len(versions) == 1 else None
        if len(versions) > 1:
            state = "ambiguous"
        elif not versions:
            state = "missing"
        elif value is None:
            state = "invalid"
        else:
            state = "observed"
        points.append({"date": period.isoformat(), "value": str(value) if value is not None else None, "status": state})
        values.append(value)

    baseline = [
        relative_change(previous, current)
        for previous, current in zip(values[:-2], values[1:-1])
        if previous is not None and current is not None
    ]
    change = center = threshold = None
    current_status, previous_status = points[-1]["status"], points[-2]["status"]
    if "ambiguous" in (current_status, previous_status):
        status = "ambiguous_version"
    elif current_status != "observed":
        status = current_status + "_target"
    elif previous_status != "observed":
        status = previous_status + "_previous"
    else:
        change = relative_change(values[-2], values[-1])
        status = "insufficient_history"
        if len(baseline) >= MIN_BASELINE:
            center = median(baseline)
            mad = median_deviation(baseline, center)
            threshold = max(MIN_THRESHOLD, ROBUST_SIGMAS * MAD_SCALE * mad)
            status = "anomaly" if abs(change - center) > threshold else "normal"
    models = (
        {"seasonal": seasonal_signal(values), "cusum": cusum_signal(values)}
        if current_status == "observed"
        else {model: {"status": current_status + "_target"} for model in ("seasonal", "cusum")}
    )
    return {
        "status": status, "change": change, "median_change": center, "threshold": threshold,
        "baseline_changes": len(baseline), "points": points, "models": models,
    }
