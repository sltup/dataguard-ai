"""Restricted single-day RUB exchange formats shared by file imports and the demo."""

import csv
import io
import re
from collections import Counter
from datetime import datetime
from typing import NamedTuple

LEDGER = "client account date document number direction amount currency posted row_count".split()
MART = "client account date number direction amount currency row_count".split()


class Movement(NamedTuple):
    day: str
    number: str
    direction: str
    amount: int


def cents(text):
    if not re.fullmatch(r"[0-9]{1,12}\.[0-9]{2}", text):
        raise ValueError("Ожидается сумма с точностью до копейки.")
    return int(text.replace(".", ""))


def totals(rows, opening):
    incoming = sum(r.amount for r in rows if r.direction == "in")
    outgoing = sum(r.amount for r in rows if r.direction == "out")
    return {"count": len(rows), "incoming": incoming, "outgoing": outgoing, "closing": opening + incoming - outgoing}


def parse_statement(data):
    """Strict single-account educational subset of ClientBankExchange 1.03."""
    lines = None
    for codec, label in (("cp1251", "Windows"), ("cp866", "DOS")):
        try:
            candidate = data.decode(codec).splitlines()
        except UnicodeDecodeError:
            continue
        if candidate[:3] == ["1CClientBankExchange", "ВерсияФормата=1.03", f"Кодировка={label}"]:
            lines = candidate
            break
    if not lines or lines[-1] != "КонецФайла":
        raise ValueError("Выписка неполна или формат не поддерживается.")
    stream = iter(lines[1:])

    def fields(end):
        result = {}
        for line in stream:
            if line == end:
                return result
            key, sep, value = line.partition("=")
            if not sep or not key or key in result or key.startswith("Секция"):
                raise ValueError("Нарушена структура выписки.")
            result[key] = value
        raise ValueError("Секция выписки оборвана.")

    try:
        header = fields("СекцияРасчСчет")
        section = fields("КонецРасчСчет")
        account = section["РасчСчет"]
        day_text = header["ДатаНачала"]
        try:
            date = datetime.strptime(day_text, "%d.%m.%Y").date()
            if date.strftime("%d.%m.%Y") != day_text:
                raise ValueError
        except ValueError:
            raise ValueError("Некорректная дата выписки.") from None
        day = date.isoformat()
        if (not re.fullmatch(r"[0-9]{20}", account) or header["РасчСчет"] != account
                or any(s[k] != day_text for s in (header, section) for k in ("ДатаНачала", "ДатаКонца"))):
            raise ValueError("Выписка относится к другому срезу.")
        rows = []
        for line in stream:
            if line == "КонецФайла":
                if next(stream, None) is not None:
                    raise ValueError("Лишние данные после конца выписки.")
                break
            if line != "СекцияДокумент=Платежное поручение":
                raise ValueError("Неизвестный тип банковской операции.")
            entry = fields("КонецДокумента")
            incoming = entry["ПолучательСчет"] == account
            outgoing = entry["ПлательщикСчет"] == account
            key = "ДатаПоступило" if incoming else "ДатаСписано"
            if incoming == outgoing or entry[key] != day_text or not entry["Номер"]:
                raise ValueError("Неоднозначная операция или другой день исполнения.")
            check_number(entry["Номер"])
            rows.append(Movement(day, entry["Номер"], "in" if incoming else "out", cents(entry["Сумма"])))
        opening = cents(section["НачальныйОстаток"])
        result = totals(rows, opening)
        for key, name in (("incoming", "ВсегоПоступило"), ("outgoing", "ВсегоСписано"), ("closing", "КонечныйОстаток")):
            if result[key] != cents(section[name]):
                raise ValueError("Контрольные суммы выписки расходятся.")
    except KeyError as exc:
        raise ValueError("В выписке нет обязательного поля.") from exc
    return {"day": day, "opening": opening, "account": account, "rows": rows}


def check_number(number):
    if not re.fullmatch(r"[\w./-]{1,48}", number):
        raise ValueError("Проверь номер операции.")


def read_csv(raw, account, client, day, *, mart=False):
    schema = MART if mart else LEDGER
    source = "DWH" if mart else "1С"
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter=";", strict=True)
    if next(reader, None) != schema:
        raise ValueError(f"Проверь заголовок CSV {source}.")
    posted, pending = [], []
    expected = None
    for fields in reader:
        if len(fields) != len(schema) or not all(fields):
            raise ValueError(f"Неполная строка CSV {source}.")
        row = dict(zip(schema, fields))
        expected = expected or row["row_count"]
        if (row["client"] != client or row["account"] != account or row["currency"] != "RUB"
                or row["date"] != day or row.get("posted", "1") not in ("0", "1")
                or row["direction"] not in ("in", "out") or row["row_count"] != expected):
            raise ValueError(f"Проверь клиента, счёт, период и полноту выгрузки {source}.")
        check_number(row["number"])
        entry = Movement(day, row["number"], row["direction"], cents(row["amount"]))
        (pending if row.get("posted") == "0" else posted).append(entry)
    if expected != str(len(posted) + len(pending)):
        raise ValueError(f"Не совпало число строк в выгрузке {source}.")
    return posted, pending


def compare(left, right, edge, pending=()):
    expected, actual = Counter(left), Counter(right)
    pending = set(pending)
    differences = []
    for row in sorted(expected.keys() | actual.keys()):
        gap = actual[row] - expected[row]
        if gap:
            kind = ("unposted" if row in pending else "missing") if gap < 0 else (
                "duplicate" if row in expected else "extra")
            differences.append({"edge": edge, "number": row.number, "amount": row.amount, "direction": row.direction,
                                "kind": kind, "expected": expected[row], "actual": actual[row]})
    return differences


def result(base, opening, bank, posted, pending, mart):
    sources = {"bank": totals(bank, opening), "one_c": totals(posted, opening), "dwh": totals(mart, opening)}
    first = compare(bank, posted, "bank_one_c", pending)
    second = compare(posted, mart, "one_c_dwh")
    edge = "both" if first and second else "bank_one_c" if first else "one_c_dwh" if second else None
    return {**base, "status": "mismatch" if edge else "matched", "break_at": edge, "sources": sources,
            "opening": opening, "delta": sources["dwh"]["closing"] - sources["bank"]["closing"],
            "differences": first + second}


def reconcile(client, bank, one_c, dwh):
    statement = parse_statement(bank)
    account, day = statement["account"], statement["day"]
    try:
        posted, pending = read_csv(one_c, account, client, day)
        mart, _ = read_csv(dwh, account, client, day, mart=True)
    except (UnicodeError, csv.Error):
        raise ValueError("Проверь формат и кодировку CSV. Нужен UTF-8.") from None
    return account, reconcile_rows(statement, posted, pending, mart)


def reconcile_rows(statement, posted, pending, mart):
    base = {"date": statement["day"], "account": "•••• " + statement["account"][-4:], "currency": "RUB"}
    report = result(base, statement["opening"], statement["rows"], posted, pending, mart)
    if any(abs(v) > 2**53 - 1 for values in report["sources"].values() for v in values.values()):
        raise ValueError("Обороты превышают лимит файловой сверки.")
    return report
