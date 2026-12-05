"""Reconcile reported risk measures on one versioned credit portfolio snapshot."""

import re
from collections import Counter
from decimal import Decimal, localcontext

from .analytics import kind, number


PORTFOLIO_FIELDS = (
    "exposure_id", "currency", "risk_approach", "is_defaulted",
    "pd_12m", "lgd", "ead", "sa_exposure_value", "reference_risk_weight",
    "risk_weight_rule_id", "rwa", "expected_loss_12m",
)
TEXT_FIELDS = {"exposure_id", "currency", "risk_approach", "risk_weight_rule_id"}
OPTIONAL_FIELDS = {"expected_loss_12m"}
PORTFOLIO_ROW_LIMIT = 100_000
TOLERANCE = Decimal("0.01")
ZERO = Decimal(0)
CHECKS = (
    "pd_range", "lgd_range", "ead_nonnegative", "default_pd", "rwa_nonnegative", "sa_rwa", "expected_loss",
)


def portfolio_field_issues(metadata):
    columns = dict(metadata)
    issues = []
    for field in PORTFOLIO_FIELDS:
        expected = "text" if field in TEXT_FIELDS else "boolean" if field == "is_defaulted" else "numeric"
        if field in OPTIONAL_FIELDS and field not in columns:
            continue
        if kind(columns.get(field, "")) != expected:
            issues.append(field)
    return issues


def exposure_key(row):
    exposure, currency = row["exposure_id"], row["currency"]
    if not isinstance(exposure, str) or not exposure.strip() or not isinstance(currency, str):
        return None
    currency = currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    return exposure, currency


def range_status(value, maximum=None):
    if value is None:
        return "missing"
    return "failed" if value < 0 or (maximum is not None and value > maximum) else "passed"


def decimal_text(value):
    return format(value, "f")


def amount_text(value):
    text = decimal_text(value) if value else "0"
    integer, _, fractional = text.partition(".")
    return f"{integer}.{fractional.ljust(2, '0')}"


def blank_currency():
    def comparison():
        return {"positions": 0, "observed": ZERO, "expected": ZERO, "net_delta": ZERO, "absolute_delta": ZERO}

    return {
        "positions": 0,
        "rwa_compare": comparison(),
        "el_compare": comparison(),
        "weighted_pd": {"weighted_sum": ZERO, "ead": ZERO, "positions": 0},
        "weighted_lgd": {"weighted_sum": ZERO, "ead": ZERO, "positions": 0},
    }


def compare_amount(observed, expected, totals):
    delta = observed - expected
    totals["positions"] += 1
    totals["observed"] += observed
    totals["expected"] += expected
    totals["net_delta"] += delta
    totals["absolute_delta"] += abs(delta)
    return "failed" if abs(delta) > TOLERANCE else "passed"


def inspect_position(row, summary):
    pd, lgd, ead, rwa = (number(row[field]) for field in ("pd_12m", "lgd", "ead", "rwa"))
    defaulted = row["is_defaulted"]
    checks = {
        "pd_range": range_status(pd, 1),
        "lgd_range": range_status(lgd, 1),
        "ead_nonnegative": range_status(ead),
        "rwa_nonnegative": range_status(rwa),
        "default_pd": "not_applicable" if defaulted is False else "missing",
        "sa_rwa": "missing",
        "expected_loss": "not_applicable" if defaulted is True or "expected_loss_12m" not in row else "missing",
    }
    if defaulted is True and pd is not None:
        checks["default_pd"] = "passed" if pd == 1 else "failed"
    if checks["ead_nonnegative"] == "passed" and ead > 0:
        for field, value, status in (
            ("weighted_pd", pd, checks["pd_range"]), ("weighted_lgd", lgd, checks["lgd_range"]),
        ):
            if status == "passed":
                weighted = summary[field]
                weighted["positions"] += 1
                weighted["ead"] += ead
                weighted["weighted_sum"] += value * ead

    approach = row["risk_approach"]
    approach = approach.strip().casefold() if isinstance(approach, str) else ""
    if approach == "irb":
        checks["sa_rwa"] = "not_applicable"
    elif approach in {"sa", "standardized", "standardised"}:
        exposure = number(row["sa_exposure_value"])
        risk_weight = number(row["reference_risk_weight"])
        rule = row["risk_weight_rule_id"]
        if (all(range_status(value) == "passed" for value in (exposure, risk_weight, rwa))
                and isinstance(rule, str) and rule.strip()):
            checks["sa_rwa"] = compare_amount(rwa, exposure * risk_weight, summary["rwa_compare"])

    if defaulted is False and "expected_loss_12m" in row:
        reported_el = number(row["expected_loss_12m"])
        if (all(checks[name] == "passed" for name in ("pd_range", "lgd_range", "ead_nonnegative"))
                and range_status(reported_el) == "passed"):
            checks["expected_loss"] = compare_amount(reported_el, pd * lgd * ead, summary["el_compare"])
    return checks


def serialize_currency(currency, totals):
    result = {"currency": currency, "positions": totals["positions"]}
    for key in ("rwa_compare", "el_compare"):
        amounts = totals[key]
        result[key] = {name: amount_text(value) if name != "positions" else value for name, value in amounts.items()}
    for key in ("weighted_pd", "weighted_lgd"):
        weighted = totals[key]
        ead = weighted["ead"]
        result[key] = {"value": decimal_text(weighted["weighted_sum"] / ead) if ead else None,
                       "ead": amount_text(ead), "positions": weighted["positions"]}
    return result


def summarize_portfolio_risk(rows):
    rows = list(rows)
    keys = [exposure_key(row) for row in rows]
    key_count = Counter(key for key in keys if key is not None)
    duplicates = {key for key, count in key_count.items() if count > 1}
    checks = {name: dict.fromkeys(("passed", "failed", "missing", "not_applicable"), 0) for name in CHECKS}
    currencies = {}
    with localcontext() as precision:
        precision.prec = 64
        for row, key in zip(rows, keys, strict=True):
            if key is None or key in duplicates:
                continue
            currency = key[1]
            if currency not in currencies:
                currencies[currency] = blank_currency()
            totals = currencies[currency]
            totals["positions"] += 1
            for name, status in inspect_position(row, totals).items():
                checks[name][status] += 1
        summaries = [serialize_currency(currency, totals) for currency, totals in sorted(currencies.items())]
    return {
        "positions": len(rows), "invalid_key_rows": keys.count(None), "duplicate_keys": len(duplicates),
        "duplicate_rows": sum(key_count[key] for key in duplicates), "amount_tolerance": str(TOLERANCE),
        "checks": checks, "currencies": summaries,
    }
