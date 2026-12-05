"""Build aggregate-only table profiles and classify banking product families."""

import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from statistics import median

from .column_roles import bind_roles, name_parts, normalize
from .mart_time import TIME_ROLES, describe_temporal, parse_observed_date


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
                 {"payer_account", "payee_account", "beneficiary_account", "payment_status", "payment_amount"}),
    "acquiring": ("Эквайринг", {"acquiring_batch_id", "merchant_payout_id"},
                  {"merchant_id", "acquirer_fee", "merchant_payout_amount"}),
    "fx": ("Валютные операции", {"fx_trade_id", "exchange_rate"},
           {"base_currency", "quote_currency", "source_currency", "target_currency"}),
    "investments": ("Инвестиции", {"isin", "security_id", "instrument_id"},
                    {"quantity", "position_qty", "instrument_price", "trade_price"}),
    "guarantees": ("Гарантии и аккредитивы", {"guarantee_id", "letter_of_credit_id", "guarantee_amount"},
                   {"beneficiary_id", "guarantee_limit", "maturity"}),
}
TOKENS = {
    "loans": {"loan", "loans", "credit", "mortgage", "кредит", "кредиты", "ипотека"},
    "deposits": {"deposit", "deposits", "term_deposit", "вклад", "вклады", "депозит"},
    "accounts": {"account", "accounts", "current_account", "счет", "счета"},
    "cards": {"card", "cards", "credit_card", "debit_card", "карта", "карты"},
    "payments": {"payment", "payments", "transfer", "перевод", "платеж", "платежи"},
    "acquiring": {"acquiring", "merchant_acquiring", "эквайринг", "торговый_эквайринг"},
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

FIELD_ALIASES = {
    "product_type": ("тип_продукта", "вид_продукта", "product_kind"),
    "product_family": ("семейство_продукта", "product_group"),
    "product_code": ("код_продукта", "product_cd", "prod_code"),
    "loan_id": ("loan_number", "credit_id", "ид_кредита", "номер_кредита", "номер_кредитного_договора"),
    "outstanding_principal": ("principal_outstanding", "principal_amt", "основной_долг", "остаток_основного_долга"),
    "loan_amount": ("credit_amount", "сумма_кредита", "сумма_выдачи"),
    "days_past_due": ("dpd", "дни_просрочки", "дней_просрочки"),
    "deposit_id": ("deposit_number", "вклад_id", "номер_вклада", "номер_договора_вклада"),
    "deposit_balance": ("deposit_bal", "остаток_вклада", "остаток_по_вкладу"),
    "deposit_amount": ("сумма_вклада", "сумма_депозита"),
    "deposit_rate": ("ставка_вклада", "ставка_по_вкладу", "ставка_депозита"),
    "capitalized_interest": ("капитализированные_проценты", "капитализация_процентов"),
    "account_id": ("acct_id", "ид_счета", "лицевой_счет"),
    "account_number": ("acct_no", "номер_счета"),
    "opening_balance": ("opening_bal", "входящий_остаток", "остаток_на_начало"),
    "closing_balance": ("closing_bal", "исходящий_остаток", "остаток_на_конец"),
    "available_balance": ("доступный_остаток",),
    "authorization_id": ("auth_id", "номер_авторизации", "код_авторизации"),
    "authorization_amount": ("auth_amount", "сумма_авторизации"),
    "card_id": ("card_key", "ид_карты", "идентификатор_карты"),
    "card_token": ("токен_карты",),
    "merchant_category_code": ("mcc", "код_категории_мерчанта"),
    "payment_id": ("payment_number", "номер_платежа", "ид_платежа", "номер_платежного_поручения"),
    "transfer_id": ("номер_перевода",),
    "payer_account": ("payer_acct", "плательщик", "счет_плательщика"),
    "payee_account": ("payee_acct", "счет_получателя"),
    "payment_amount": ("сумма_платежа", "сумма_перевода"),
    "acquiring_batch_id": ("acquirer_batch_id", "пакет_эквайринга", "реестр_эквайринга"),
    "merchant_payout_id": ("ид_выплаты_мерчанту",),
    "merchant_id": ("merchant_key", "ид_мерчанта", "торговая_точка"),
    "acquirer_fee": ("комиссия_эквайринга",),
    "exchange_rate": ("fx_rate", "conversion_rate", "курс_обмена", "курс_конверсии"),
    "source_currency": ("from_ccy", "валюта_списания"),
    "target_currency": ("to_ccy", "валюта_зачисления"),
    "base_currency": ("base_ccy", "базовая_валюта"),
    "quote_currency": ("quote_ccy", "валюта_котировки"),
    "isin": ("isin_code", "код_isin"),
    "security_id": ("ид_бумаги", "идентификатор_бумаги"),
    "quantity": ("qty", "количество_бумаг", "количество_инструментов"),
    "trade_price": ("цена_сделки",),
    "guarantee_id": ("номер_гарантии", "ид_гарантии"),
    "guarantee_amount": ("сумма_гарантии",),
    "letter_of_credit_id": ("номер_аккредитива",),
}
ALIAS_ROLE = {alias: role for role, aliases in FIELD_ALIASES.items() for alias in aliases}


def field_role(name):
    token, _ = name_parts(name)
    time_role = TIME_ROLES.get(token)
    if time_role in {"contract_start", "maturity"}:
        return time_role
    role = ALIAS_ROLE.get(token, token)
    return role if role in BANK_ROLES else None


def kind(data_type):
    data_type = data_type.casefold().strip().split("(", 1)[0].strip()
    if data_type in {"bigint", "smallint", "tinyint", "integer", "int", "int2", "int4", "int8",
                     "real", "double precision", "double", "float", "float4", "float8", "decimal", "numeric"}:
        return "numeric"
    if data_type in {"text", "string", "varchar", "character varying", "char", "character", "uuid"}:
        return "text"
    if data_type in {"date", "datetime", "datetime2", "datetimeoffset", "smalldatetime"} or data_type.startswith("timestamp"):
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


def isin_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value.strip().upper()):
        return False
    digits = "".join(str(int(char, 36)) for char in value.strip().upper())
    return sum(sum(map(int, str(int(char) * (1 + index % 2))))
               for index, char in enumerate(reversed(digits))) % 10 == 0


def product_choice(family, evidence, basis, *, subtype=None):
    label = SPECIFIC_PRODUCTS[subtype][1] if subtype else PRODUCTS[family][0]
    return {"id": family, "product_id": subtype, "label": label, "evidence": sorted(evidence), "basis": basis}


def unresolved(reason, evidence=(), candidates=(), *, mixed=False):
    return {
        "id": "mixed" if mixed else "unknown",
        "label": "Несколько продуктов" if mixed else "Тип продукта не определён",
        "reason": reason, "evidence": sorted(evidence), "candidates": sorted(candidates),
    }


def schema_candidates(columns):
    present = {role for role, (_, values) in columns.items() if any(value is not None for value in values)}
    candidates = {}
    for family, (_, strong, supporting) in PRODUCTS.items():
        anchors = strong & present
        evidence = anchors | (supporting & present)
        if anchors and len(evidence) >= 2:
            candidates[family] = evidence
    # Account fields commonly accompany operations on cards, deposits and payments.
    if len(candidates) > 1:
        candidates.pop("accounts", None)
    return candidates


def detect_product(columns, raw_columns):
    code_name, codes = columns.get("product_code", ("product_code", ()))
    product_codes = {normalize(str(value)) for value in codes if value is not None}
    product_codes.discard("")
    if len(product_codes) > 1:
        return unresolved("multiple_codes", [code_name], mixed=True)

    observed = set()
    evidence = set()
    ambiguous_fields = set()
    for key in sorted(PRODUCT_FIELDS.intersection(columns), key=lambda key: (key == "account_type", key)):
        if key == "account_type" and observed:
            continue
        name, raw = columns[key]
        values = {normalize(value) for value in raw if isinstance(value, str) and value.strip()}
        matches = {PRODUCT_ALIASES[value] for value in values.intersection(PRODUCT_ALIASES)}
        if matches:
            field_families = {family for family, _ in matches}
            field_products = {product for _, product in matches if product}
            if len(field_families) > 1 or len(field_products) > 1:
                return unresolved("multiple_products", [name], field_families, mixed=True)
            if values - PRODUCT_ALIASES.keys() and key in {"product", "product_type", "product_family"}:
                ambiguous_fields.add(name)
            observed.update(matches)
            evidence.add(name)

    families = {family for family, _ in observed}
    specific_products = {product for _, product in observed if product is not None}
    schema = schema_candidates(columns)
    if len(families) > 1 or len(specific_products) > 1:
        return unresolved("conflicting_values", evidence, families)
    if ambiguous_fields:
        return unresolved("unrecognised_values", evidence, families | schema.keys())
    if families:
        family, = families
        if schema.keys() - {"accounts"} and family not in schema:
            return unresolved("conflicting_schema", evidence | {columns[role][0] for roles in schema.values()
                                                                for role in roles}, families | schema.keys())
        subtype = next(iter(specific_products), None)
        return product_choice(family, evidence, "values", subtype=subtype)

    inferred = {}
    # Exact, repeated product names carry more information than generic words in comments.
    for name, category, raw in raw_columns:
        if category != "text":
            continue
        non_null = [value for value in raw if isinstance(value, str) and value.strip()]
        if len(non_null) < 2:
            continue
        matches = {PRODUCT_ALIASES.get(normalize(value)) for value in non_null}
        if None not in matches and all(subtype is not None for _, subtype in matches):
            inferred[name] = matches
        if all(isin_code(value) for value in non_null) and any(
            role in columns and any(number(value) is not None for value in columns[role][1])
            for role in ("quantity", "position_qty", "instrument_price", "trade_price")
        ):
            inferred[name] = {("investments", None)}
    if inferred:
        pairs = set().union(*inferred.values())
        families = {family for family, _ in pairs}
        if len(pairs) > 1:
            return unresolved("competing_signals", inferred, families | schema.keys())
        (family, subtype), = pairs
        if schema.keys() - {"accounts"} and family not in schema:
            return unresolved("conflicting_schema", inferred, families | schema.keys())
        return product_choice(family, inferred, "values", subtype=subtype)
    if len(schema) == 1:
        family, = schema
        return product_choice(family, {columns[role][0] for role in schema[family]}, "schema")
    if schema:
        return unresolved("competing_signals", {columns[role][0] for roles in schema.values() for role in roles}, schema)
    return unresolved("insufficient_evidence")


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

BANK_ROLES = (PRODUCT_FIELDS | FIELD_ALIASES.keys() | {"contract_start", "maturity"}
              | set().union(*(strong | supporting for _, strong, supporting in PRODUCTS.values()))
              | {field for checks in NUMERIC_CHECKS.values() for _, _, fields, _ in checks for field in fields})


def product_checks(product, columns):
    checks = []
    for identifier, label, candidates, suspicious in NUMERIC_CHECKS.get(product, ()):
        field = next((name for name in candidates if name in columns), None)
        if field:
            name, values = columns[field]
            parsed = [value for item in values if (value := number(item)) is not None]
            if parsed:
                checks.append({"id": identifier, "label": label, "columns": [name],
                               "evaluated": len(parsed), "violations": sum(suspicious(value) for value in parsed)})
    if product in {"loans", "deposits", "guarantees"}:
        opened, closed = columns.get("contract_start"), columns.get("maturity")
        if opened and closed:
            dates = ((parse_observed_date(start, compact=True), parse_observed_date(end, compact=True))
                     for start, end in zip(opened[1], closed[1], strict=True))
            paired = [(start[1], end[1]) for start, end in dates
                      if start and end and start[0] != "month" and end[0] != "month"]
            if paired:
                checks.append({
                    "id": "contract_dates", "label": "Дата окончания раньше даты открытия",
                    "columns": [opened[0], closed[0]], "evaluated": len(paired),
                    "violations": sum(end < start for start, end in paired),
                })
    return checks


def build_report(columns, rows, limit, table, *, unprofiled=frozenset(), bank_roles=None, time_roles=None):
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
    observed = [(name, normalize(name), data_type, kind(data_type), items)
                for (name, data_type), items in zip(columns, values) if name not in unprofiled]
    usable = [(name, data_type, items) for name, _, data_type, category, items in observed if category != "opaque"]
    bindings = bind_roles([(name, data_type) for name, data_type, _ in usable], field_role, bank_roles)
    known = {role: (usable[index][0], usable[index][2]) for role, index in bindings.items()}
    product = detect_product(known, [(name, category, items) for name, _, _, category, items in observed])
    return {
        "sample": {"rows": len(sampled), "limit": limit, "limited": len(rows) > limit},
        "columns": profiles,
        "product": product,
        "checks": product_checks(product["id"], known),
        "temporal": describe_temporal(observed, time_roles),
    }
