"""Synthetic bank, 1C export and mart. No live credentials or client files."""

import argparse
import csv
import io
import json
import re
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1] / "configs" / "one_c"
SQL = ROOT / "dwh.sql"
DAY = "2026-11-30"
BANK_DAY = "30.11.2026"
CLIENTS = {"north": "Север", "vector": "Вектор"}
SCENARIOS = {"lost": "Потерян платёж", "offset": "Пропуск и дубль", "unposted": "Документ не проведён",
             "incomplete": "Обрыв выписки", "clean": "Полная поставка"}
# Bank data is separate from the CSV and SQL fixtures. The account numbers are fictional.
BANK = {
    "north": ("00000000000000000001", 100000000, (30000000, -12000000, -3000000)),
    "vector": ("00000000000000000002", 5000000, (2800000, -200000, -100000)),
}


class Movement(NamedTuple):
    day: str
    number: str
    direction: str
    amount: int


def cases():
    for case in SCENARIOS:
        yield "north", case
    yield "north", "offset_fixed"
    yield "vector", "clean"


def validate(client, case):
    if (client, case) not in cases():
        raise ValueError("Этот сценарий недоступен для выбранного клиента.")


def money(n):
    return f"{n // 100}.{n % 100:02d}"


def cents(text):
    if not re.fullmatch(r"[0-9]{1,12}\.[0-9]{2}", text):
        raise ValueError("Ожидается сумма с точностью до копейки.")
    return int(text.replace(".", ""))


def bank_file(client, case):
    validate(client, case)
    account, opening, values = BANK[client]
    if case in ("offset", "offset_fixed"):
        values += (-3000000,)
    scope = [f"ДатаНачала={BANK_DAY}", f"ДатаКонца={BANK_DAY}", f"РасчСчет={account}"]
    lines = ["1CClientBankExchange", "ВерсияФормата=1.03", "Кодировка=Windows", "Получатель=DataGuard",
             *scope, "СекцияРасчСчет", *scope, f"НачальныйОстаток={money(opening)}",
             f"ВсегоПоступило={money(sum(n for n in values if n > 0))}",
             f"ВсегоСписано={money(-sum(n for n in values if n < 0))}",
             f"КонечныйОстаток={money(opening + sum(values))}", "КонецРасчСчет"]
    for i, amount in enumerate(values, 101):
        other = f"{i:020d}"
        incoming = amount > 0
        lines.extend(["СекцияДокумент=Платежное поручение", f"Номер={i}", "Дата=29.11.2026",
                      f"Сумма={money(abs(amount))}", f"ПлательщикСчет={other if incoming else account}",
                      "ПлательщикИНН=0000000000", f"ПолучательСчет={account if incoming else other}",
                      "ПолучательИНН=0000000000", ("ДатаПоступило=" if incoming else "ДатаСписано=") + BANK_DAY,
                      "НазначениеПлатежа=Учебная операция", "КонецДокумента"])
    if case != "incomplete":
        lines.append("КонецФайла")
    return ("\r\n".join(lines) + "\r\n").encode("cp1251")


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
        if (not re.fullmatch(r"[0-9]{20}", account) or header["РасчСчет"] != account
                or any(s[k] != BANK_DAY for s in (header, section) for k in ("ДатаНачала", "ДатаКонца"))):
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
            if incoming == outgoing or entry[key] != BANK_DAY or not entry["Номер"]:
                raise ValueError("Неоднозначная операция или другой день исполнения.")
            day = datetime.strptime(entry[key], "%d.%m.%Y").date().isoformat()
            rows.append(Movement(day, entry["Номер"], "in" if incoming else "out", cents(entry["Сумма"])))
        opening = cents(section["НачальныйОстаток"])
        result = totals(rows, opening)
        for key, name in (("incoming", "ВсегоПоступило"), ("outgoing", "ВсегоСписано"), ("closing", "КонечныйОстаток")):
            if result[key] != cents(section[name]):
                raise ValueError("Контрольные суммы выписки расходятся.")
    except KeyError as exc:
        raise ValueError("В выписке нет обязательного поля.") from exc
    return {"opening": opening, "account": account, "rows": rows}


def one_c_file(client, case):
    validate(client, case)
    text = (ROOT / f"{client}.csv").read_text(encoding="utf-8")
    if case == "unposted":
        text = text.replace("120000.00;RUB;1;3", "120000.00;RUB;0;3")
    if case in ("offset", "offset_fixed"):
        text = text.replace(";1;3\n", ";1;4\n")
        text += "north;00000000000000000001;2026-11-30;Списание-004;104;out;30000.00;RUB;1;4\n"
    return text.encode("utf-8")


def read_ledger(raw, account, client):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";", strict=True)
    records = list(reader)
    if not records or reader.fieldnames != "client account date document number direction amount currency posted row_count".split():
        raise ValueError("Не хватает данных выгрузки 1С.")
    posted, pending = [], []
    for row in records:
        if (None in row or not all(row.values()) or row["client"] != client or row["account"] != account
                or row["currency"] != "RUB" or row["date"] != DAY or row["posted"] not in ("0", "1")
                or row["direction"] not in ("in", "out") or row["row_count"] != str(len(records))):
            raise ValueError("Проверь клиента, период и полноту выгрузки 1С.")
        entry = Movement(row["date"], row["number"], row["direction"], cents(row["amount"]))
        (posted if row["posted"] == "1" else pending).append(entry)
    return posted, pending


def mart_rows(client, account, case, postgres):
    query = """SELECT business_day, doc_no, direction, kopecks FROM dg_demo_movements
               WHERE client=? AND account=? AND version=? AND business_day=? AND currency='RUB'"""
    params = (client, account, case, DAY)
    if postgres is not None:
        postgres.execute(query.replace("?", "%s"), params)
        records = postgres.fetchall()
    else:
        import duckdb
        with closing(duckdb.connect(config={"threads": 1})) as db:
            db.execute(SQL.read_text(encoding="utf-8"))
            records = db.execute(query, params).fetchall()
    return [Movement(d.isoformat(), number, direction, amount) for d, number, direction, amount in records]


def compare(left, right, edge, pending=()):
    expected, actual = Counter(left), Counter(right)
    differences = []
    for row in sorted(expected.keys() | actual.keys()):
        gap = actual[row] - expected[row]
        if gap:
            kind = ("unposted" if row in pending else "missing") if gap < 0 else (
                "duplicate" if row in expected else "extra")
            differences.append({"edge": edge, "number": row.number, "amount": row.amount, "direction": row.direction,
                                "kind": kind, "expected": expected[row], "actual": actual[row]})
    return differences


def replay(client, case, *, postgres=None):
    validate(client, case)
    account, opening, _ = BANK[client]
    base = {"case": case, "date": DAY, "account": "•••• " + account[-4:], "currency": "RUB"}
    try:
        statement = parse_statement(bank_file(client, case))
        if statement["account"] != account or statement["opening"] != opening:
            raise ValueError("Контрольный срез банка не совпал.")
        posted, pending = read_ledger(one_c_file(client, case), account, client)
    except ValueError as exc:
        return {**base, "status": "incomplete", "detail": str(exc), "break_at": None,
                "sources": {}, "differences": [], "delta": None}
    bank = statement["rows"]
    mart = mart_rows(client, account, case, postgres)
    sources = {"bank": totals(bank, opening), "one_c": totals(posted, opening), "dwh": totals(mart, opening)}
    first = compare(bank, posted, "bank_one_c", pending)
    second = compare(posted, mart, "one_c_dwh")
    edge = "both" if first and second else "bank_one_c" if first else "one_c_dwh" if second else None
    return {**base, "status": "mismatch" if edge else "matched", "break_at": edge, "sources": sources,
            "opening": opening, "delta": sources["dwh"]["closing"] - sources["bank"]["closing"],
            "differences": first + second}


def export(root):
    root.mkdir(exist_ok=True, parents=True)
    with (root / "dwh.sql").open("xb") as file:
        file.write(SQL.read_bytes())
    for client, case in cases():
        folder = root / client / case
        folder.mkdir(parents=True)
        (folder / "bank.txt").write_bytes(bank_file(client, case))
        (folder / "one_c.csv").write_bytes(one_c_file(client, case))
        (folder / "result.json").write_text(json.dumps(replay(client, case), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, required=True)
    export(parser.parse_args().export)
