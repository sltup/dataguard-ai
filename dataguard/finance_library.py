"""Local FTS5 index of versioned text snapshots. No external retrieval at query time."""

import hashlib
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .regulatory_text import remember, separate
from .reporting_guides import GUIDES, simple_request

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
    from .properties import BALANCE, BALANCE_ROLES, finance_case
    examples = []
    meaning = []
    if code:
        for form, (source, _) in FORMS.items():
            if source != key:
                continue
            for target, op, parts in formulas(form):
                if target.split("_")[0] != code or column and not target.endswith("_c"+column):
                    continue
                formula, _ = compare(target, op, parts, dict.fromkeys([target, *parts]))
                if op!="equal":
                    examples.append(formula)
                    meaning.append(finance_case(form,target,op,parts)["property"]["statement"].rstrip("."))
        if not examples:
            return []
    if key=="fsbu" and code in BALANCE_ROLES.values():
        meaning.insert(0,BALANCE.title+". Сравните суммы одной организации за одну дату в одной версии и единицах. "
                       "В форме итог актива указан в позиции 1600, итог пассива в позиции 1700")
    text = ". ".join([*dict.fromkeys(meaning),*(["Проверка по полям формы"]+examples if examples else []),CARDS[key]])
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


_CLAUSE = re.compile(r"^(?:\d+(?:\.\d+)*|[IVX]+)\.(?:\s|$)")
_ILLUSTRATION = re.compile(r"^(?:пример(?:ы)?|например|образец|иллюстративный пример)\b", re.I)


def _inside_example(db, key, rowid, body):
    if _CLAUSE.match(body):
        return False
    for previous, in db.execute("""SELECT body FROM acts WHERE rowid<? AND source=?
                                    ORDER BY rowid DESC LIMIT 8""", (rowid,key)):
        if _CLAUSE.match(previous):
            break
        if _ILLUSTRATION.match(previous):
            return True
    return False


def _paragraph(root, source, number, examples):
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
        heading_only = text.strip() == number + "."
        collecting = False
        for n, body in db.execute("""SELECT line,body FROM acts WHERE rowid>? AND source=? AND digest=?
                                     AND line<=? ORDER BY rowid LIMIT 8""", (rowid, source, digest, stop)):
            if _CLAUSE.match(body):
                break
            if collecting or _ILLUSTRATION.match(body):
                collecting = True
                sample = separate(body)
                if any(sample):
                    remember(examples, _fact(source, f"п. {number} · строка снимка {n}", "", digest),
                             sample[1] or sample[0])
            elif heading_only and len(text) < 480:
                text += " " + body
        if text.strip() == number + ".":
            return []
        fact = _fragment(source, line, text, digest, examples, point=number)
        return [fact] if fact else []


def lookup_finance(question, root=ROOT, *, examples=None):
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
            facts = _paragraph(root, source, points[0], examples)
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
    if source in GUIDES and simple_request(question, source):
        title, guide, note = GUIDES[source]
        fact = _fact(source, "Разбор DataGuard", guide)
        return [dict(fact, guide=True, title=title, summary=guide, next_step=note)], None
    if not code and re.search(r"\bприбыл\w*", question):
        return [], "Уточни вид прибыли. Например, валовая, от продаж или чистая."
    prefer_card = bool(inferred or column or re.search(r"формул|провер|счита|расчет", question))
    facts = _retrieve(root, source, cleaned, code, column, prefer_card, examples)
    return facts, None if facts else MISSING


def search(question, root=ROOT):
    result = lookup_finance(question, root)
    return result[0] if result is not None else []


def _retrieve(root, source, cleaned, code, column, prefer_card, examples):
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
    # Search all significant words, then recheck them after removing illustrations.
    keywords = [code] if code else list(dict.fromkeys(t for t in terms if t not in {
        "покажи","найди","расскажи","пример","примеры","образец","показатель","указать"}))
    if not keywords or len(keywords) > 8:
        return cards
    query = " AND ".join('"'+term+'"' for term in keywords)
    facts, seen = [], set()
    try:
        with closing(sqlite3.connect((root/"library.sqlite3").resolve().as_uri()+"?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT rowid,source,line,body,digest FROM acts
                 WHERE acts MATCH ? AND (? IS NULL OR source=?) AND line BETWEEN ? AND ?
                 ORDER BY CASE WHEN ? IS NOT NULL AND body LIKE '%строке ' || ? || ' %' THEN 0 ELSE 1 END,
                          CASE WHEN body GLOB '[0-9]*.*' THEN 0 ELSE 1 END, rank LIMIT 48""",
                              (query, source, source, start, end, code, code))
            for rowid,key,line,body,digest in rows:
                if key not in DOCUMENTS or digest != DOCUMENTS[key]["sha256"]:
                    continue
                if _inside_example(db,key,rowid,body):
                    clean, sample = separate(body)
                    remember(examples, _fact(key, f"строка снимка {line}", "", digest), sample or clean)
                    continue
                fact = _fragment(key, line, body, digest, examples, keywords=keywords)
                if fact and (key, fact["summary"].split(". ",1)[-1]) not in seen:
                    seen.add((key, fact["summary"].split(". ",1)[-1]))
                    facts.append(fact)
    except sqlite3.Error:
        return cards
    facts = facts[:4]
    if prefer_card:
        return cards + facts
    return facts[:1] + cards + facts[1:]


def _fragment(key, line, raw, digest, examples, *, point=None, keywords=()):
    # These boundaries belong to the exact editions verified above.
    clause = (f"п. {point} · " if point else "") + f"строка снимка {line}"
    body, sample = separate(raw)
    if key == "fsbu" and 399 <= line < 4576:
        # Appendices 1–9 contain sample forms, including rows without the word "образец".
        sample, body = sample or body, ""
    elif key == "vat" and not 4547 <= line <= 5229:
        return None
    elif key == "budget" and not 73 <= line < 2029:
        return None
    if sample:
        remember(examples, _fact(key, clause, "", digest), sample)
        clause += " · пример отдельно"
    if not body or any(word not in body.casefold().replace("ё","е") for word in keywords):
        return None
    if keywords and not point:
        directory = key == "fsbu" and re.search(r"\|\s*\d{4}\b", body)
        if directory:
            clause += " · код показателя"
        elif not re.match(r"^\d+(?:\.\d+)*\.\s", body) and len(body.split()) < 6:
            return None
    if key == "income":
        clause += " · письмо, требуется ручная сверка"
    if len(body) > 470:
        center = body.casefold().find(keywords[0]) if keywords else 0
        start = max(0,center-100)
        body = ("…" if start else "") + body[start:start+465] + ("…" if start+465 < len(body) else "")
    return _fact(key,clause,body,digest)


if __name__ == "__main__":
    print(f"Проиндексировано строк с текстом: {build()}")
