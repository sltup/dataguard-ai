"""Cross-check budget codes against a selected Ministry publication, without inferring legality."""
from collections import Counter
import re

from . import budget_reference
from .rule_graph import fingerprint

PREFIX = "minfin:budget:"


def definitions():
    for key, source in budget_reference.SOURCES.items():
        kind, year = key.split("-")
        region = kind == "region"
        interval = f"{year}–{int(year)+2}" if region else year
        title = "Раздел и подраздел × КВР" if region else "КВР × КОСГУ"
        card = dict(authority="minfin", scope="budget", code=key, kind="budget",
                    title=f"{title} · {year}", document="Минфин России · " + source.name,
                    fields=["entity_id", "date", "line_id", "year", "kvr", "section" if region else "kosgu"],
                    method=f"{title} · соответствие по таблице на {interval} г.",
                    clause=f"таблица № {source.article}", url=source.url, digest=source.sha,
                    valid_from=f"{year}-01-01", valid_to=f"{int(year)+(3 if region else 1)}-01-01",
                    review="Бюджеты субъектов РФ. " if region else "Сверьте вид расходов и операцию. ",
                    edition=budget_reference.INDEX_DIGEST)
        card["review"] += (f"Год строки — {interval}. Сноски и неизвестные пары требуют проверки "
                           "по оригиналу. По ним инцидент не открывается.")
        yield PREFIX+key, dict(card, revision=fingerprint(card))


def lookup(data, kind, row, cycle):
    year, expense = str(row.get("year")), str(row.get("kvr"))
    section, code = str(row.get("section")), str(row.get("kosgu"))
    if not re.fullmatch("[0-9]{3}", expense) or not re.fullmatch("[0-9]{4}", year):
        return "invalid", ()
    if kind == "region":
        if not cycle <= int(year) <= cycle+2 or not re.fullmatch("[0-9]{4}", section):
            return "invalid", ()
        left, right = section, expense
    else:
        if int(year) != cycle or not re.fullmatch(r"[0-9]{3}|24[AВ]", code):
            return "invalid", ()
        left, right = expense, code
    group = data["pairs"].get(left, {})
    if right in group:
        lines, notes = group[right]
        return ("conditional" if notes else "within"), (*lines, *notes)
    # A starred heading is NOT an unconditional wildcard for its subarticles.
    if kind == "operations":
        for candidate in (code, code[:2]+"0*", code[0]+"00*"):
            if candidate in data["unbound"]:
                return "unbound", data["unbound"][candidate]
            if candidate in group:
                lines, notes = group[candidate]
                return "conditional", (*lines, *notes)
    return "absent", ()


def evaluate(card, rows, day):
    key = card["code"]
    kind, year = key.split("-")
    data = budget_reference.catalog()[key]
    counts, lines, identities = Counter(), set(), set()
    for row in rows:
        identity = tuple(str(row.get(k) or "").strip() for k in ("entity_id", "line_id"))
        if not all(identity) or identity in identities:
            counts["invalid"] += 1
            continue
        identities.add(identity)
        status, locations = lookup(data, kind, row, int(year))
        counts[status] += 1
        if status != "within":
            lines.update(locations)
    pending = counts["absent"] + counts["conditional"] + counts["unbound"]
    bad = not identities or bool(counts["invalid"])
    message = (f"Совпало {counts['within']}. Нет точной пары {counts['absent']}. "
               f"С условиями {counts['conditional']}. Без однозначной привязки {counts['unbound']}.")
    if bad:
        message += " Проверьте год, формат кодов и уникальность строки. Ведущие нули обязательны."
    if pending:
        message += " Нужна ручная сверка."
    if lines:
        message += " Строки оригинала и примечания — " + ", ".join(map(str, sorted(lines)[:10])) + "."
    return dict(status="unknown" if bad else "review" if pending else "pass",
                checks=[dict(formula=card["method"], passed=counts["within"], failed=0,
                             unknown=counts["invalid"], review=pending)], detail=message,
                signals=[], incomplete=bad, baseline=fingerprint([key, day, sorted(identities)]))
