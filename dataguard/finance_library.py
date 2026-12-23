"""Local FTS5 index of versioned text snapshots. No external retrieval at query time."""

import hashlib
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path("var/finance")
DOCUMENTS = {
    "income": {
        "title": "Минфин России · Письмо № 23-01-12/111739 от 14.11.2026 · ГАДБ",
        "edition": "2026-11-14",
        "url": "https://minfin.gov.ru/common/upload/library/2026/12/main/Pismo_Minfina_Rossii_ot_14.11.2026_N_23-01-12_111739.pdf",
        "sha256": "e204cb0ce32cf20d95285cf07caba13a2fbdcb0941048ad2e011838f77d8a01e"
    },
    "fsbu": {
        "title": "Минфин России · Приказ № 157н от 04.10.2023 · ФСБУ 4/2023",
        "edition": "2025-11-07",
        "url": "https://legalacts.ru/doc/prikaz-minfina-rossii-ot-04102023-n-157n-ob-utverzhdenii/",
        "sha256": "049b9a6781758e5a1137f0671a0b73210a06ecbc885018498e7d34484966ca0e"
    },
    "budget": {
        "title": "Минфин России · Приказ № 33н от 25.03.2011 · отчётность учреждений",
        "edition": "2025-08-04",
        "url": "https://legalacts.ru/doc/prikaz-minfina-rf-ot-25032011-n-33n/",
        "sha256": "3889cf84820c1fa5d8f3df8407610abeba795f158bb2579466a1b5986173bbb4"
    },
    "vat": {
        "title": "ФНС России · Приказ № ЕД-7-3/989@ от 05.11.2024 · НДС",
        "edition": "2025-12-18",
        "url": "https://legalacts.ru/doc/prikaz-fns-rossii-ot-05112024-n-ed-7-3989-ob-utverzhdenii/",
        "sha256": "307b859f2650f9956e65d9e812494234f51225f574018c2ce45ba5bbf8586355"
    }
}
CARDS = {
    "income": "ГАДБ. Письмо о контроле полномочий администраторов доходов с 01.01.2027. Сверить внутренний акт, мероприятия и периодичность по приказу 176н. Только ручная проверка.",
    "fsbu": "ФСБУ 4/2023. Полные годовые формы коммерческой организации за 2025–2026 годы. Уменьшающие показатели вводятся со знаком минус.",
    "budget": "Форма 0503737. Бюджетные и автономные учреждения за 2025 год. Сверка плана, исполнения и остатка по графам.",
    "vat": "НДС. Раздел 3 декларации за кварталы 2026 года. Суммы в целых рублях. Строка 125 отдельно в итог 190 не прибавляется.",
}
TERMS = {
    "income": r"\b111739\b|гадб|администратор\w* доходов",
    "fsbu": r"\b(?:офр|оддс|ддс)\b|фсбу|\b157н\b|бухгалтерск\w* баланс|баланс\w*.*\b1[1-7]00\b|\b1[1-7]00\b.*баланс|финансовых результат\w*|отч[её]т\w* о движении денежных средств",
    "budget": r"0503737|\b33н\b|бюджетн\w* учрежден|автономн\w* учрежден",
    "vat": r"\bндс\b|ед-7-3/989|налог\w* на добавленную стоимость",
}


def build(root=ROOT, expected=None):
    if expected is None:
        expected = {key: doc["sha256"] for key, doc in DOCUMENTS.items()}
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        path = Path(folder)/"library.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE VIRTUAL TABLE acts USING fts5(body, source UNINDEXED, line UNINDEXED, digest UNINDEXED)")
            for key, fingerprint in expected.items():
                if key not in DOCUMENTS:
                    raise ValueError("Неизвестный документ.")
                raw = (root/(key+".txt")).read_bytes()
                if not raw.strip() or hashlib.sha256(raw).hexdigest() != fingerprint:
                    raise ValueError("Проверь целостность снимка "+key)
                db.executemany("INSERT INTO acts VALUES(?,?,?,?)", (
                    (line,key,n,fingerprint) for n,line in enumerate(raw.decode().splitlines(),1) if line.strip()))
            count = db.execute("SELECT COUNT(*) FROM acts").fetchone()[0]
        path.chmod(0o600)
        os.replace(path, root/"library.sqlite3")
        return count


def _fact(key, clause, text, digest=None):
    doc = DOCUMENTS[key]
    fact = {"kind": "publication", "framework": "fns" if key == "vat" else "minfin",
            "title": doc["title"], "project": "Финансовая отчётность", "url": doc["url"],
            "clause": f"{clause} · редакция {doc['edition']}",
            "summary": text[:480] if not digest else f"{clause}. {text[:480]}"}
    if digest:
        fact["sha256"] = digest
    return fact


def _card(key, code, column):
    # Derive explanations from the executable rules so descriptions stay in sync.
    from .finance_controls import FORMS, compare, formulas
    examples = []
    if code:
        for form, (source, _) in FORMS.items():
            if source != key:
                continue
            for target, op, parts in formulas(form):
                if target.split("_")[0] != code or column and not target.endswith("_c"+column):
                    continue
                formula, _ = compare(target, op, parts, dict.fromkeys([target, *parts]))
                examples.append(formula)
        if not examples:
            return []
    text = ". ".join([*examples, CARDS[key]])
    return [_fact(key, "Карточка DataGuard", text)]


# Prefer explicit codes. Only unambiguous aliases can supply a missing code.
INDICATORS = {
    "fsbu": {
        "1100": r"\bвнеоборотн\w* актив",
        "1200": r"\bоборотн\w* актив",
        "1400": r"\bдолгосрочн\w* обязательств",
        "1500": r"\bкраткосрочн\w* обязательств",
        "1600": r"\bактив(?:а|е|у)? баланс",
        "1700": r"\bпассив(?:а|е|у)? баланс",
        "2100": r"\bвалов\w* прибыл",
        "2200": r"\bприбыл\w* от продаж",
        "2300": r"\bприбыл\w* до налогообложен",
        "2400": r"\bчист\w* прибыл",
        "2500": r"\bсовокупн\w* финансов\w* результат",
        "4110": r"\bпоступлен\w* от текущих операц",
        "4210": r"\bпоступлен\w* от инвестиционных операц",
        "4310": r"\bпоступлен\w* от финансовых операц",
        "4500": r"\bостат\w* (?:денег|денежных средств) на конец",
    },
    "vat": {
        "190": r"\b(?:сумм\w*|итог\w*) (?:налоговых )?вычетов",
        "200": r"\bк уплате\b",
        "210": r"\bк возмещению\b",
    },
}
AMBIGUOUS = "Уточни один документ, раздел и показатель. Например, «НДС раздел 3 строка 190»."
MISSING = "Для запроса нет точного совпадения в локальной библиотеке. Проверь редакцию и код строки."


def _paragraph(root, source, number):
    # FTS narrows candidates, then match the complete heading rather than a prefix.
    query = '"' + number + '"'
    # The order, the attached standard and templates restart clause numbering.
    # These line ranges apply only to the pinned text editions.
    ranges = {"fsbu": (51, 398), "budget": (73, 2028), "vat": (4547, 5229)}
    start, stop = ranges.get(source, (1, 1000000))
    if source == "budget" and int(number.split(".")[0]) < 34:
        stop = 520
    with closing(sqlite3.connect((root/"library.sqlite3").resolve().as_uri()+"?mode=ro", uri=True)) as db:
        matches = db.execute("""SELECT rowid, line, body, digest FROM acts
            WHERE acts MATCH ? AND source=? AND (body=? OR body LIKE ?)
                  AND digest=? AND line BETWEEN ? AND ? LIMIT 2""",
            (query, source, number+".", number+". %", DOCUMENTS[source]["sha256"], start, stop)).fetchall()
        if len(matches) != 1:
            return []
        rowid, line, text, digest = matches[0]
        if text.strip() == number + ".":
            for body, in db.execute("""SELECT body FROM acts WHERE rowid>? AND source=? AND digest=?
                                        ORDER BY rowid LIMIT 3""", (rowid, source, digest)):
                if re.match(r"^(?:\d+(?:\.\d+)*|[IVX]+)\.(?:\s|$)", body):
                    break
                text += " " + body
        if text.strip() == number + ".":
            return []
        return [_fact(source, f"п. {number} · строка снимка {line}", text, digest)]


def lookup_finance(question, root=ROOT):
    """None delegates to other libraries. A recognized but unsupported request stays here."""
    question = question.casefold().replace("ё","е")
    if re.search(r"\b(?:цбр?|банк[а]? россии|bis|bcbs|basel|базел\w*)\b", question):
        return None
    sources = {key for key, pattern in TERMS.items() if re.search(pattern, question)}
    aliases = [(key, code) for key, patterns in INDICATORS.items()
               for code, pattern in patterns.items() if re.search(pattern, question)
               and (key != "vat" or key in sources)]
    if not sources and aliases:
        sources = {key for key, code in aliases}
    if not sources and "минфин" not in question:
        return None
    if len(sources) > 1:
        return [], AMBIGUOUS
    source = next(iter(sources), None)
    if any(n != "4/2023" for n in re.findall(r"фсбу\s*(\d+/\d+|\d{1,2}\b)", question)):
        return [], MISSING
    section = re.search(r"\bраздел[аеу]?\s*№?\s*(\d+)", question)
    if source == "vat" and section and section[1] != "3":
        return [], "В этой версии поддержан раздел 3 декларации НДС."
    points = re.findall(r"\b(?:пункт[аеу]?|п\.)\s*(\d+(?:\.\d+)*)", question)
    if points:
        if (len(points) != 1 or not source or re.search(r"\b(?:строк\w*\s*\d|приложени)", question)
                or source == "vat" and section and points[0].split(".")[0] not in ("37", "38")):
            return [], AMBIGUOUS
        try:
            facts = _paragraph(root, source, points[0])
        except sqlite3.Error:
            facts = []
        return facts, None if facts else "Пункт не найден. Проверь номер и наличие локального текстового снимка."

    cleaned = re.sub(r"4/2023|0503737|23-01-12/111739|111739|ед-7-3/989|\b20\d\d\b", " ", question)
    lines = set(re.findall(r"\b(?:r)?(\d{3,4})(?=\b|_c)", cleaned))
    columns = set(re.findall(r"(?:\bграф[аеуы]\s*№?\s*|_c)(\d+)\b", cleaned))
    if len(lines) > 1 or len(columns) > 1 or (not lines and len(aliases) > 1):
        return [], AMBIGUOUS
    column = next(iter(columns), None)
    if column and (source != "budget" or column not in {"4","5","6","7","8","9","10"}):
        return [], MISSING
    code = next(iter(lines), None)
    if code and any(key == source and alias != code for key, alias in aliases):
        return [], "Название показателя расходится с кодом. Сверь форму и строку."
    inferred = not code and bool(aliases) and aliases[0][0] == source
    if inferred:
        code = aliases[0][1]
    if code and source == "fsbu":
        for form, prefix in ((r"\bофр\b|финансовых результат", "2"),
                             (r"\b(?:оддс|ддс)\b|движении денежных средств", "4"),
                             (r"\bбаланс\w*", "1")):
            if re.search(form, question) and not code.startswith(prefix):
                return [], AMBIGUOUS
    if not code and re.search(r"\bприбыл\w*", question):
        return [], "Уточни вид прибыли. Например, валовая, от продаж или чистая."
    prefer_card = bool(inferred or column or re.search(r"формул|провер|счита|расчет", question))
    facts = _retrieve(root, source, cleaned, code, column, prefer_card)
    return facts, None if facts else MISSING


def search(question, root=ROOT):
    result = lookup_finance(question, root)
    return result[0] if result is not None else []


def _retrieve(root, source, cleaned, code, column, prefer_card):
    # Restrict code matches to the relevant instructions of these pinned editions.
    start, end = {"vat": (4825, 4890), "budget": (521, 718)}.get(source, (1, 1000000)) if code else (1,1000000)
    cards = _card(source, code, column) if source else []
    if column and not cards:
        return []
    tokens = re.findall(r"[а-яёa-z0-9]+", cleaned)
    terms = [t for t in tokens if len(t) > 3 and not t.startswith(("строк","граф","минфин","приказ","фсбу"))
             and t not in ("номер","пункт","текст","какие","проверить","раздел")]
    if not code and not terms:
        return cards
    if not code and any(t not in {"гадб","форма","федеральный","стандарт","декларация",
                                  "отчет","бухгалтерский","баланс","приказа"} for t in terms):
        cards = []
    query = '"'+code+'"' if code else " OR ".join('"'+term+'"' for term in terms[:8])
    try:
        with closing(sqlite3.connect((root/"library.sqlite3").resolve().as_uri()+"?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT source,line,snippet(acts,0,'','','…',48),digest FROM acts
                 WHERE acts MATCH ? AND (? IS NULL OR source=?) AND line BETWEEN ? AND ?
                 ORDER BY CASE WHEN ? IS NOT NULL AND body LIKE '%строке ' || ? || ' %' THEN 0 ELSE 1 END,
                          CASE WHEN ? IS NOT NULL AND body GLOB '[0-9]*.*' THEN 0 ELSE 1 END, rank LIMIT 4""",
                              (query, source, source, start, end, code, code, code)).fetchall()
    except sqlite3.Error:
        return cards
    facts = [_fact(key, f"строка снимка {line}", body, digest)
             for key, line, body, digest in rows
             if key in DOCUMENTS and digest == DOCUMENTS[key]["sha256"]]
    if prefer_card:
        return cards + facts
    return facts[:1] + cards + facts[1:]


if __name__ == "__main__":
    print(f"Проиндексировано строк с текстом: {build()}")
