"""Check supplied loan APR against versioned, explicitly applicable PSK limits."""

import os
import tomllib
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from .analytics import day, kind, normalize, number


FIELDS = {
    "psk_percent": {"numeric"},
    "psk_category_code": {"text", "numeric"},
    "lender_type": {"text"},
    "contract_date": {"date", "text"},
    "psk_applicable": {"boolean", "numeric"},
}
OUTCOMES = ("within_limit", "above_limit", "suspended", "uncovered", "invalid", "not_applicable")


def code(value):
    return str(value).strip().casefold() if value is not None else ""


@dataclass(frozen=True)
class Rule:
    lender: str
    category: str
    valid_from: date
    valid_until: date
    mode: str
    limit: Decimal | None
    source: str | None


def official_source(value):
    parsed = urlsplit(value) if isinstance(value, str) else None
    if not parsed or parsed.scheme != "https" or parsed.netloc not in {"cbr.ru", "www.cbr.ru"}:
        raise ValueError("official rules require a Bank of Russia HTTPS source")
    return value


def read_reference(path):
    with path.open("rb") as stream:
        data = tomllib.load(stream, parse_float=Decimal)
    version = data.get("version")
    reference_kind = data.get("kind")
    if not isinstance(version, str) or not version.strip() or reference_kind not in ("official", "synthetic"):
        raise ValueError("reference version and kind are required")
    entries = data.get("rules")
    if not isinstance(entries, list) or not entries:
        raise ValueError("reference must include at least one rule")

    slots = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("rule must be a table")
        lender = code(entry.get("lender"))
        category = code(entry.get("category"))
        start, stop = entry.get("valid_from"), entry.get("valid_until")
        mode = entry.get("mode")
        if not lender or not category or type(start) is not date or type(stop) is not date or start >= stop:
            raise ValueError("invalid scope or validity range")
        if mode not in ("active", "suspended"):
            raise ValueError("invalid rule mode")
        threshold = None
        if mode == "active":
            try:
                threshold = Decimal(str(entry.get("limit_percent")))
            except InvalidOperation as error:
                raise ValueError("invalid limit") from error
            if not threshold.is_finite() or threshold < 0:
                raise ValueError("invalid limit")
        elif "limit_percent" in entry:
            raise ValueError("suspended rules must not include a limit")
        source = official_source(entry.get("source")) if reference_kind == "official" else None
        index = (lender, category)
        rules = slots.setdefault(index, [])
        if any(start < rule.valid_until and rule.valid_from < stop for rule in rules):
            raise ValueError("rule intervals must not overlap for the same scope")
        rules.append(Rule(lender, category, start, stop, mode, threshold, source))
    return version, reference_kind, slots


def evaluate_row(values, slots):
    psk, category, lender, signed, applicable = values
    if applicable is False or type(applicable) is int and applicable == 0:
        return "not_applicable", None
    if applicable is not True and not (type(applicable) is int and applicable == 1):
        return "invalid", None

    value = number(psk)
    signed = day(signed)
    category, lender = code(category), code(lender)
    if value is None or value < 0 or signed is None or not category or not lender:
        return "invalid", None
    matched = next((rule for rule in slots.get((lender, category), ()) if rule.valid_from <= signed < rule.valid_until), None)
    if matched is None:
        return "uncovered", None
    if matched.mode == "suspended":
        return "suspended", matched
    return ("above_limit" if value > matched.limit else "within_limit"), matched


def check_mart_psk(product, columns, rows):
    if product["id"] != "loans" and product.get("product_id") != "credit_card":
        return None
    normalized = [normalize(name) for name, _ in columns]
    if "psk_percent" not in normalized:
        return None

    available = {}
    counts = Counter(normalized)
    for index, (name, data_type) in enumerate(columns):
        key = normalized[index]
        if counts[key] == 1 and key in FIELDS and kind(data_type) in FIELDS[key]:
            available[key] = index
    missing = [field for field in FIELDS if field not in available]
    if missing:
        return {"status": "missing_columns", "missing_columns": missing}

    reference = os.environ.get("DATAGUARD_PSK_REFERENCE")
    if not reference:
        return {"status": "reference_required"}
    try:
        version, reference_kind, slots = read_reference(Path(reference))
    except (OSError, ValueError):
        return {"status": "reference_invalid"}

    totals = dict.fromkeys(OUTCOMES, 0)
    coverage = Counter()
    for row in rows:
        result, matched = evaluate_row([row[available[field]] for field in FIELDS], slots)
        totals[result] += 1
        if matched:
            coverage[matched] += 1

    return {
        "status": "evaluated",
        "reference_version": version,
        "reference_kind": reference_kind,
        "counts": totals,
        "rules": [{
            "lender": rule.lender,
            "category": rule.category,
            "valid_from": rule.valid_from.isoformat(),
            "valid_until": rule.valid_until.isoformat(),
            "mode": rule.mode,
            "limit_percent": str(rule.limit) if rule.limit is not None else None,
            "source": rule.source,
            "rows": count,
        } for rule, count in coverage.items()],
    }
