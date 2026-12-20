"""Reconcile journal entries and summarize cash movements in an imported workbook."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .analytics import number
from .budget import analyze_budget, budget_fields
from .debt import analyze_debt, debt_fields
from .sales import analyze_sales, sales_fields
from .column_roles import BASE_CURRENCY, bind_roles, name_parts
from .mart_time import parse_observed_date


ALIASES = {
    "document": ("journal_id", "posting_id", "entry_id", "номер_операции", "номер_документа", "ид_проводки"),
    "line": ("line_id", "line_number", "номер_строки", "строка_документа"),
    "debit_account": ("debit_account", "счет_дт", "счет_дебета", "дебет", "дт"),
    "credit_account": ("credit_account", "счет_кт", "счет_кредита", "кредит", "кт"),
    "debit_amount": ("debit_amount", "сумма_дт", "сумма_дебета", "оборот_дт"),
    "credit_amount": ("credit_amount", "сумма_кт", "сумма_кредита", "оборот_кт"),
    "amount": ("amount", "posting_amount", "сумма", "сумма_проводки", "сумма_операции"),
    "cash_amount": ("cashflow_amount", "cash_flow_amount", "денежный_поток", "сумма_ддс"),
    "inflow": ("inflow", "cash_in", "поступления", "поступление", "приход"),
    "outflow": ("outflow", "cash_out", "выплаты", "выбытие", "расход"),
    "opening": ("opening_balance", "входящий_остаток", "остаток_на_начало"),
    "closing": ("closing_balance", "исходящий_остаток", "остаток_на_конец"),
    "currency": ("currency", "currency_code", "ccy", "валюта", "код_валюты"),
    "date": (
        "date", "posting_date", "operation_date", "transaction_date",
        "дата", "дата_проводки", "дата_операции",
    ),
    "period_date": ("report_date", "report_month", "отчетная_дата", "отчетный_период", "месяц"),
}
ROLE_BY_NAME = {name: role for role, names in ALIASES.items() for name in names}
ZERO = Decimal(0)
LAYOUTS = (
    ("accounting_journal", "Журнал проводок", "paired", {"debit_account", "credit_account", "amount"}),
    ("accounting_journal", "Журнал проводок", "split", {"document", "debit_amount", "credit_amount"}),
    ("accounting_cashflow", "Движение денежных средств", "in_out", {"date", "inflow", "outflow"}),
    ("accounting_cashflow", "Движение денежных средств", "signed", {"date", "cash_amount"}),
)
MONEY_ROLES = {"amount", "cash_amount", "debit_amount", "credit_amount", "inflow", "outflow", "opening", "closing"}


@dataclass(frozen=True)
class SheetLayout:
    kind: str
    title: str
    mode: str
    fields: dict[str, int]


def accounting_role(name):
    token, _ = name_parts(name)
    return ROLE_BY_NAME.get(token)


def accounting_fields(columns, proposals=None):
    explicit = Counter(accounting_role(name) for name, _ in columns)
    fields = bind_roles(columns, accounting_role, proposals)
    if "date" not in fields and not explicit["date"] and "period_date" in fields:
        fields["date"] = fields["period_date"]
    fields.pop("period_date", None)
    return fields


def detect_sheet(columns, proposals=None):
    if sales := sales_fields(columns):
        return SheetLayout("finance_sales", "Продажи и валовая прибыль", "sales", sales)
    if debt := debt_fields(columns):
        return SheetLayout("finance_debt", "Дебиторская и кредиторская задолженность", "debt", debt)
    if budget := budget_fields(columns, accounting_role):
        return SheetLayout("finance_budget", "План-факт бюджета", "budget", budget)
    if sum(accounting_role(name) == "currency" for name, _ in columns) > 1:
        return None
    fields = accounting_fields(columns, proposals)
    return next((SheetLayout(kind, title, mode, fields) for kind, title, mode, required in LAYOUTS
                 if required <= fields.keys()), None)


def missing_accounting_roles(fields):
    return {role for _, _, _, required in LAYOUTS if len(required - fields.keys()) == 1
            and (len(required) > 2 or "cash_amount" in fields) for role in required - fields.keys()}


def identifier(value):
    return str(value).strip() if value is not None else ""


def money(value, *, blank_zero=False):
    if value is None or isinstance(value, str) and not value.strip():
        return ZERO if blank_zero else None
    if isinstance(value, str):
        localized = " ".join(value.split())
        if not re.fullmatch(r"[+-]?(?:[0-9]{1,3}(?: [0-9]{3})+|[0-9]+)(?:[,.][0-9]+)?", localized):
            return None
        value = Decimal(localized.replace(" ", "").replace(",", "."))
    parsed = number(value)
    if parsed is None or parsed.adjusted() > 19 or parsed.as_tuple().exponent < -8:
        return None
    return parsed


def currency_code(value):
    code = identifier(value).upper()
    if code in {"₽", "РУБ", "РУБ.", "643"}:
        return BASE_CURRENCY
    return code if re.fullmatch(r"[A-Z]{3}", code) else None


def money_string(value):
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def summarize_journal(rows, layout, check, complete, *, preview=False):
    postings = []
    invalid = duplicates = lines = 0
    seen = set()
    amounts = defaultdict(lambda: (ZERO, ZERO))
    incomplete = set()
    uncertain_documents = set()
    for row in rows:
        document, line = identifier(row.get("document")), identifier(row.get("line"))
        raw_date = row.get("date")
        observed = parse_observed_date(raw_date, compact=True)
        day = observed[1] if observed and observed[0] != "month" else None
        currency = row["currency"]
        key = (document, day, currency)
        if layout.mode == "split":
            debit = money(row["debit_amount"], blank_zero=True)
            credit = money(row["credit_amount"], blank_zero=True)
            valid = document and debit is not None and credit is not None and (debit == 0) != (credit == 0)
        else:
            debit = credit = money(row["amount"])
            valid = identifier(row["debit_account"]) and identifier(row["credit_account"]) and debit is not None
        if line and document and currency and ("date" not in layout.fields or day is not None):
            lines += 1
            duplicates += (key, line) in seen
            seen.add((key, line))
        if not (valid and currency and ("date" not in layout.fields or day is not None)):
            invalid += 1
            incomplete.add(key)
            if document and (not currency or ("date" in layout.fields and day is None)):
                uncertain_documents.add(document)
            continue
        if preview:
            postings.append((day.isoformat() if day else "", currency, document, line,
                             identifier(row.get("debit_account")), identifier(row.get("credit_account")), debit, credit))
        if layout.mode == "split":
            prev_debit, prev_credit = amounts[key]
            amounts[key] = (prev_debit + debit, prev_credit + credit)
    check("journal_row_inputs", "Неполные или некорректные строки проводок", layout.fields, len(rows), invalid)
    if lines:
        check("journal_duplicate_line", "Повтор номера строки в документе", ("document", "line", "date", "currency"),
              lines, duplicates)
    if complete and layout.mode == "split":
        valid_groups = [amount for key, amount in amounts.items()
                        if key not in incomplete and key[0] not in uncertain_documents]
        check("journal_balance", "Дебет и кредит расходятся по документу, дате и валюте",
              ("document", "debit_amount", "credit_amount", "date", "currency"),
              len(valid_groups), sum(debit != credit for debit, credit in valid_groups))
    return postings


def summarize_cashflow(rows, layout, check, *, preview=False, currencies=None):
    invalid = compared = mismatches = 0
    by_period = defaultdict(lambda: (ZERO, ZERO))
    row_counts = Counter()
    reasons = Counter()
    for row in rows:
        observed = parse_observed_date(row["date"], compact=True)
        currency = row["currency"]
        if preview and (not currency or currencies and currencies != {currency}):
            reasons["currency"] += 1
            continue
        if layout.mode == "signed":
            amount = money(row["cash_amount"])
            inflow, outflow = (None, None) if amount is None else (max(ZERO, amount), -min(ZERO, amount))
        else:
            inflow_raw, outflow_raw = row["inflow"], row["outflow"]
            if not (identifier(inflow_raw) or identifier(outflow_raw)):
                invalid += 1
                continue
            inflow, outflow = money(inflow_raw, blank_zero=True), money(outflow_raw, blank_zero=True)
        if not observed or not currency or inflow is None or outflow is None or inflow < ZERO or outflow < ZERO:
            invalid += 1
            continue
        period = observed[1].isoformat()
        if not preview or observed[0] == "month":
            period = period[:7]
        key = period, currency
        if preview:
            row_counts[key] += 1
        earlier_in, earlier_out = by_period[key]
        by_period[key] = earlier_in + inflow, earlier_out + outflow
        opening, closing = money(row.get("opening")), money(row.get("closing"))
        if opening is not None and closing is not None:
            compared += 1
            mismatches += opening + inflow - outflow != closing
        elif preview and "opening" in layout.fields and "closing" in layout.fields:
            reasons["incomplete"] += 1
    check("cashflow_row_inputs", "Неполные или некорректные строки ДДС", ("date", "currency", "inflow", "outflow", "cash_amount"),
          len(rows), invalid)
    if "opening" in layout.fields and "closing" in layout.fields:
        check("cashflow_balance", "Входящий остаток плюс чистый поток расходится с исходящим",
              ("opening", "inflow", "outflow", "cash_amount", "closing"), compared, mismatches)
    if preview:
        monthly = {(period, c) for period, c in by_period if len(period) == 7}
        daily = {(period[:7], c) for period, c in by_period if len(period) == 10}
        reasons.update(inputs=invalid, balance=mismatches, overlap=len(monthly & daily))
        return {"values": by_period, "counts": row_counts, "reasons": dict(+reasons)}
    return [{"month": month, "currency": currency, "inflow": money_string(inflow), "outflow": money_string(outflow),
             "net": money_string(inflow - outflow)}
            for (month, currency), (inflow, outflow) in sorted(by_period.items())]


def analyze_sheet(layout, columns, rows, *, complete, preview=False):
    names = {role: columns[index][0] for role, index in layout.fields.items()}
    checks = []

    def check(code, label, roles, evaluated, violations):
        checks.append({"id": code, "label": label, "columns": [names[role] for role in roles if role in names],
                       "evaluated": evaluated, "violations": violations})

    headers = {currency for role in names.keys() & (MONEY_ROLES | {"plan", "actual", "balance", "revenue", "cost", "profit"})
               if (currency := name_parts(names[role])[1]) is not None}
    fixed_currency = None
    if "currency" in layout.fields:
        currency_basis = "column"
    elif len(headers) == 1:
        currency_basis = "header"
        fixed_currency, = headers
    elif headers:
        currency_basis = "conflicting_headers"
    else:
        currency_basis = "default"
        fixed_currency = BASE_CURRENCY
    data = []
    for row in rows:
        cells = {role: row[index] for role, index in layout.fields.items()}
        cells["currency"] = currency_code(cells["currency"]) if currency_basis == "column" else fixed_currency
        data.append(cells)
    extra = {}
    if layout.mode == "budget":
        periods = []
        extra = analyze_budget(data, names, complete, check, limit=None if preview else 120)
    elif layout.mode == "sales":
        periods = []
        extra = analyze_sales(data, names, complete, check, preview=preview)
    elif layout.mode == "debt":
        periods = []
        extra = analyze_debt(data, names, complete, check, preview=preview)
    elif layout.kind == "accounting_journal":
        with localcontext() as ctx:
            ctx.prec = 64
            periods = summarize_journal(data, layout, check, complete, preview=preview)
        if preview and headers:
            check("journal_currency", "Валюта суммы не совпадает с заголовком", names, len(data),
                  sum(headers != {row["currency"]} for row in data))
    else:
        with localcontext() as ctx:
            ctx.prec = 64
            periods = summarize_cashflow(data, layout, check, preview=preview, currencies=headers)
    product = {"id": layout.kind, "product_id": layout.kind, "label": layout.title,
               "evidence": list(names.values()), "basis": "schema"}
    return {
        "product": product, "checks": checks, **extra,
        "accounting": {"mode": layout.mode, "rows": len(rows), "complete": complete,
                       "currency_defaulted": currency_basis == "default", "currency_basis": currency_basis,
                       "fixed_currency": fixed_currency, "periods": periods},
    }
