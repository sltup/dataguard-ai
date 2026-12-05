"""Build aggregate-only table profiles and classify banking product families."""

import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from statistics import median


TEXT_LIMIT = 512
MAX_COLUMNS = 64
PRODUCTS = {
    "loans": ("Кредиты", {"loan_id", "outstanding_principal", "principal_balance", "loan_amount"},
              {"borrower_id", "principal_amount", "installment_amount", "days_past_due"}),
    "deposits": ("Вклады", {"deposit_id", "deposit_balance", "deposit_amount", "capitalized_interest"},
                 {"capitalization_date", "term_months", "deposit_rate"}),
    "accounts": ("Счета", {"account_id", "account_number"},
                 {"available_balance", "ledger_balance", "closing_balance", "opening_balance"}),
    "cards": ("Карты", {"card_id", "authorization_id", "card_token"},
              {"merchant_category_code", "clearing_date", "authorization_amount"}),
    "payments": ("Платежи", {"payment_id", "transfer_id", "settlement_id"},
                 {"payer_account", "payee_account", "beneficiary_account", "payment_status"}),
    "fx": ("Валютные операции", {"fx_trade_id", "exchange_rate"},
           {"base_currency", "quote_currency", "source_currency", "target_currency"}),
    "investments": ("Инвестиции", {"isin", "security_id", "instrument_id"},
                    {"quantity", "position_qty", "instrument_price", "trade_price"}),
    "guarantees": ("Гарантии и аккредитивы", {"guarantee_id", "letter_of_credit_id", "guarantee_amount"},
                   {"beneficiary_id", "guarantee_limit", "expiry_date"}),
}
TOKENS = {
    "loans": {"loan", "loans", "credit", "mortgage", "кредит", "кредиты", "ипотека"},
    "deposits": {"deposit", "deposits", "term_deposit", "вклад", "вклады", "депозит"},
    "accounts": {"account", "accounts", "current_account", "счет", "счета"},
    "cards": {"card", "cards", "credit_card", "debit_card", "карта", "карты"},
    "payments": {"payment", "payments", "transfer", "перевод", "платеж", "платежи"},
    "fx": {"fx", "forex", "currency_exchange", "конверсия"},
    "investments": {"investment", "investments", "security", "securities", "bond", "ценные_бумаги"},
    "guarantees": {"guarantee", "guarantees", "letter_of_credit", "гарантия", "аккредитив"},
}
SPECIFIC_PRODUCTS = {
    "mortgage": ("loans", "Ипотека", {"mortgage", "mortgage_loan", "ипотека", "ипотечный_кредит"}),
    "consumer_loan": ("loans", "Потребительский кредит", {"consumer_loan", "personal_loan", "потребительский_кредит"}),
    "corporate_loan": ("loans", "Корпоративный кредит", {"corporate_loan", "business_loan", "корпоративный_кредит"}),
    "term_deposit": ("deposits", "Срочный вклад", {"term_deposit", "fixed_deposit", "срочный_вклад"}),
    "current_account": ("accounts", "Текущий счёт", {"current_account", "checking_account", "текущий_счет"}),
    "credit_card": ("cards", "Кредитная карта", {"credit_card", "кредитная_карта"}),
    "debit_card": ("cards", "Дебетовая карта", {"debit_card", "дебетовая_карта"}),
    "bank_guarantee": ("guarantees", "Банковская гарантия", {"guarantee", "bank_guarantee", "банковская_гарантия"}),
    "letter_of_credit": ("guarantees", "Аккредитив", {"letter_of_credit", "аккредитив"}),
}
PRODUCT_ALIASES = {
    token: (family, None) for family, tokens in TOKENS.items() for token in tokens
}
PRODUCT_ALIASES.update({
    token: (family, product) for product, (family, _, tokens) in SPECIFIC_PRODUCTS.items() for token in tokens
})
PRODUCT_FIELDS = {"product", "product_type", "product_family", "product_code", "account_type"}


def normalize(value):
    return re.sub(r"[^\w]+", "_", value.strip().casefold().replace("ё", "е")).strip("_")


def kind(data_type):
    data_type = data_type.casefold().strip().split("(", 1)[0].strip()
    if data_type in {"bigint", "smallint", "tinyint", "integer", "int", "int2", "int4", "int8",
                     "real", "double precision", "double", "float", "float4", "float8", "decimal", "numeric"}:
        return "numeric"
    if data_type in {"text", "string", "varchar", "character varying", "char", "character", "uuid"}:
        return "text"
    if data_type == "date" or data_type.startswith("timestamp"):
        return "date"
    if data_type in {"bool", "boolean"}:
        return "boolean"
    return "opaque"


def number(value):
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        parsed = Decimal(str(value))
        if parsed.is_finite():
            return parsed
    return None


def day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            try:
                return datetime.fromisoformat(value).date()
            except ValueError:
                return None
    return None


def column_profile(name, data_type, values):
    category = kind(data_type)
    non_null = [value for value in values if value is not None]
    truncated = category == "text" and any(len(str(value)) > TEXT_LIMIT for value in non_null)
    normalized = non_null
    result = {
        "name": name, "type": data_type, "kind": category,
        "null_count": len(values) - len(non_null), "distinct_count": None,
        "null_rate": (len(values) - len(non_null)) / len(values) if values else None,
    }
    if category == "numeric":
        normalized = [value for raw in non_null if (value := number(raw)) is not None]
        if normalized:
            result.update(
                min=str(min(normalized)), max=str(max(normalized)),
                mean=str(sum(normalized) / len(normalized)), median=str(median(normalized)),
                nonfinite_count=len(non_null) - len(normalized),
            )
    if category == "date":
        normalized = [value for raw in non_null if (value := day(raw)) is not None]
        if normalized:
            result.update(min=min(normalized).isoformat(), max=max(normalized).isoformat())
    if category != "opaque" and not truncated:
        result["distinct_count"] = len(set(normalized))
    return result


def detect_product(columns, table):
    product_codes = {str(value).strip() for value in columns.get("product_code", []) if value is not None}
    product_codes.discard("")
    if len(product_codes) > 1:
        return {"id": "mixed", "label": "Несколько кодов продукта", "evidence": ["product_code"]}

    observed = set()
    evidence = set()
    for key in PRODUCT_FIELDS.intersection(columns):
        values = {normalize(value) for value in columns[key] if isinstance(value, str)}
        matches = {PRODUCT_ALIASES[value] for value in values.intersection(PRODUCT_ALIASES)}
        if matches:
            observed.update(matches)
            evidence.add(key)

    families = {family for family, _ in observed}
    specific_products = {product for _, product in observed if product is not None}
    if len(families) > 1 or len(specific_products) > 1:
        return {"id": "mixed", "label": "Несколько продуктов", "evidence": sorted(evidence)}
    if families:
        family, = families
        subtype = next(iter(specific_products), None)
        label = SPECIFIC_PRODUCTS[subtype][1] if subtype else PRODUCTS[family][0]
        return {
            "id": family, "product_id": subtype, "label": label,
            "evidence": sorted(evidence), "basis": "values",
        }

    name_tokens = set(normalize(table).split("_"))
    candidates = []
    for family, (label, strong, supporting) in PRODUCTS.items():
        anchors = strong.intersection(columns)
        evidence = anchors | supporting.intersection(columns)
        score = 2 * len(anchors) + len(evidence - anchors) + bool(name_tokens & TOKENS[family])
        if anchors and score >= 3:
            candidates.append((score, family, label, sorted(evidence)))
    candidates.sort(reverse=True)
    if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
        _, family, label, evidence = candidates[0]
        return {"id": family, "label": label, "evidence": evidence, "basis": "schema"}
    if candidates:
        return {"id": "mixed", "label": "Неоднозначный продукт", "evidence": sorted(set().union(*(c[3] for c in candidates)))}
    return {"id": "unknown", "label": "Продукт не определён", "evidence": []}


NUMERIC_CHECKS = {
    "loans": (("negative_principal", "Отрицательный основной долг", ("outstanding_principal", "principal_balance"), lambda x: x < 0),),
    "deposits": (("negative_deposit", "Отрицательный остаток вклада", ("deposit_balance", "deposit_amount"), lambda x: x < 0),),
    "accounts": (("negative_available", "Отрицательный доступный остаток", ("available_balance",), lambda x: x < 0),),
    "cards": (("zero_authorization", "Авторизации с нулевой суммой", ("authorization_amount",), lambda x: x == 0),),
    "payments": (("zero_payment", "Платежи с нулевой суммой", ("payment_amount", "amount"), lambda x: x == 0),),
    "fx": (("nonpositive_fx_rate", "Курс не больше нуля", ("exchange_rate", "fx_rate"), lambda x: x <= 0),),
    "investments": (("nonpositive_price", "Цена не больше нуля", ("instrument_price", "trade_price", "price"), lambda x: x <= 0),),
    "guarantees": (("negative_guarantee", "Отрицательная сумма гарантии", ("guarantee_amount", "guarantee_limit"), lambda x: x < 0),),
}


def product_checks(product, columns):
    checks = []
    for identifier, label, candidates, suspicious in NUMERIC_CHECKS.get(product, ()):
        field = next((name for name in candidates if name in columns), None)
        if field:
            parsed = [value for item in columns[field] if (value := number(item)) is not None]
            if parsed:
                checks.append({"id": identifier, "label": label, "columns": [field],
                               "evaluated": len(parsed), "violations": sum(suspicious(value) for value in parsed)})
    if product in {"loans", "deposits", "guarantees"}:
        opened = next((name for name in ("opened_at", "open_date", "start_date", "issue_date") if name in columns), None)
        closed = next((name for name in ("maturity_date", "expiry_date", "end_date") if name in columns), None)
        if opened and closed:
            dates = [(day(start), day(end)) for start, end in zip(columns[opened], columns[closed])]
            paired = [(start, end) for start, end in dates if start is not None and end is not None]
            if paired:
                checks.append({
                    "id": "contract_dates", "label": "Дата окончания раньше даты открытия",
                    "columns": [opened, closed], "evaluated": len(paired),
                    "violations": sum(end < start for start, end in paired),
                })
    return checks


def build_report(columns, rows, limit, table, *, unprofiled=frozenset()):
    sampled = rows[:limit]
    values = [list(items) for items in zip(*sampled)] if sampled else [[] for _ in columns]
    profiles = []
    for (name, data_type), items in zip(columns, values):
        if name in unprofiled:
            profiles.append({
                "name": name, "type": data_type, "kind": "opaque",
                "null_count": None, "null_rate": None, "distinct_count": None,
            })
        else:
            profiles.append(column_profile(name, data_type, items))
    counts = Counter(normalize(name) for name, _ in columns)
    known = {
        normalize(name): items for (name, data_type), items in zip(columns, values)
        if name not in unprofiled and kind(data_type) != "opaque" and counts[normalize(name)] == 1
    }
    product = detect_product(known, table)
    return {
        "sample": {"rows": len(sampled), "limit": limit, "limited": len(rows) > limit},
        "columns": profiles,
        "product": product,
        "checks": product_checks(product["id"], known),
    }
