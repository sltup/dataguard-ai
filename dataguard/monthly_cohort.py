"""Screen a cohort for common unit changes and missing monthly reports."""

from collections import Counter
from decimal import Decimal

from .analytics import number


MIN_CLIENTS = 10
SCALE_FACTORS = tuple(Decimal(value) for value in ("0.001", "0.01", "0.1", "10", "100", "1000"))
SCALE_TOLERANCE = Decimal("0.05")


def pair_status(previous_count, current_count, previous, current):
    if previous_count > 1 or current_count > 1:
        return "ambiguous_pairs"
    if previous_count == 0:
        return "new_reports"
    if current_count == 0:
        return "missing_reports"
    if previous is None or current is None:
        return "invalid_metric_pairs"
    return "comparable_pairs"


def match_scale(previous, current):
    for factor in SCALE_FACTORS:
        expected = previous * factor
        if abs(current - expected) <= abs(expected) * SCALE_TOLERANCE:
            return factor
    return None


def summarize_cohort(rows, *, detail_writer=None):
    counts = dict.fromkeys((
        "previous", "current", "new_reports", "missing_reports", "ambiguous_pairs",
        "invalid_metric_pairs", "comparable_pairs",
    ), 0)
    factors = Counter(dict.fromkeys(SCALE_FACTORS, 0))
    details = []
    for row in rows:
        previous_count, current_count, previous, current = row[:4]
        counts["previous"] += previous_count == 1
        counts["current"] += current_count == 1
        previous = number(previous) if previous_count == 1 else None
        current = number(current) if current_count == 1 else None
        status = pair_status(previous_count, current_count, previous, current)
        counts[status] += 1
        match = match_scale(previous, current) if status == "comparable_pairs" and previous else None
        if match is not None:
            factors[match] += 1
        if detail_writer is not None:
            details.append((
                row[4], previous_count, current_count,
                str(previous) if previous is not None else None, str(current) if current is not None else None,
                status, match,
            ))

    factor, matches = factors.most_common(1)[0]
    paired = counts["comparable_pairs"]
    previous_reports = counts["previous"]
    scale_share = matches / paired if paired else None
    loss_share = counts["missing_reports"] / previous_reports if previous_reports else None
    report = {
        "coverage": counts,
        "signals": [
            {
                "id": "common_scale", "status": signal_status(paired, scale_share, 0.70),
                "factor": float(factor) if matches else None, "matches": matches, "comparable": paired,
                "share": scale_share, "threshold": 0.70,
            },
            {
                "id": "missing_reports", "status": signal_status(previous_reports, loss_share, 0.25),
                "matches": counts["missing_reports"], "comparable": previous_reports,
                "share": loss_share, "threshold": 0.25,
            },
        ],
    }
    if detail_writer is not None:
        report["parquet"] = detail_writer(details)
    return report


def signal_status(eligible, share, threshold):
    if eligible < MIN_CLIENTS:
        return "insufficient_history"
    return "anomaly" if share >= threshold else "normal"
