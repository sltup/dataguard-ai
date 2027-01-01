"""Offline inventory of public listing rows. A catalogue hit is never executable policy."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from .publications import public_file

CATALOG = "https://minfin.gov.ru/ru/document/"
HISTORY = "https://minfin.gov.ru/ru/ministry/historylib/"
TOPICS = (
    "Банки и финансовая отчётность", "Учёт и аудит", "Финансовые рынки и контроль",
    "Государственные финансы и налоги", "Прочие публикации", "Статистика и обзоры",
    "Историческая библиотека",
)
BANK = re.compile(r"\b(?:банк(?:и|а|у|е|ом|ов|ам|ами|ах|овск\w*)?|кредитн\w+ организаци\w*|"
                  r"некредитн\w+ финансов\w+ организаци\w*|финансов\w+ организаци\w*|"
                  r"мсфо|ifrs|ias|финансов\w+ отчетност\w*|фсбу|пбу|базель\w*)\b")
ACCOUNT = re.compile(r"бух\w*учет|бухгалтер\w*|аудит|отчетност|инвентаризац|план\w* счетов")
FINANCE = re.compile(r"платеж|финансов\w+ (?:контрол|рынк|инструмент)|страхов|ценны\w* бумаг|"
                     r"противодействи\w+ легализац|отмыван|валютн|финмониторинг|финансов\w+ мониторинг|инвестиц")
BUDGET = re.compile(r"налог|бюджет|казначей|косгу|госдолг|акциз|классификац")
SERIES = re.compile(r"статистик|^обзор |^объем |^итоги |^результаты аукциона|^структура |^график аукционов")
ACT = re.compile(r"приказ|закон|указ|постановление|положение|стандарт|нормативн")
SIZE = re.compile(r"(?<![\d.,])(\d{1,12}(?:[.,]\d{1,6})?)\s*([kmgtкмгт]?)[bб]\b", re.I)


def priority(row, history=False):
    """Topic first, then instruments before commentary. Relevance is not legal force."""
    title = row["title"].lower().replace("ё", "е")
    text = " ".join((title, *row["tags"])).lower().replace("ё", "е")
    if history:
        return 6
    if row["kind"] in {"Статистика", "Видео", "Презентация"} or SERIES.search(title):
        return 5
    return next((i for i, pattern in enumerate((BANK, ACCOUNT, FINANCE, BUDGET)) if pattern.search(text)), 4)


def approx_bytes(label):
    m = SIZE.search(label)
    if m:
        power=(m[2].lower() or " ").translate(str.maketrans("кмгт","kmgt"))
        return round(float(m[1].replace(",", ".")) * 1024**" kmgt".index(power))


def _id(row):
    parsed = urlsplit(row["url"])
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or any(ord(c)<32 or c=="\\" for c in row["url"])):
        raise ValueError("Invalid catalogue URL")
    if parsed.netloc == "minfin.gov.ru" and parsed.path.rstrip("/") == "/ru/document":
        match = re.match(r"id_4=(\d{1,12})(?:-|$|&)", parsed.query)
        if match:
            return match[1]
    # Some external links are shared by several publications. Keep those rows distinct.
    key = json.dumps([row[k] for k in ("url", "title", "date")], ensure_ascii=False)
    return "link-" + hashlib.sha256(key.encode()).hexdigest()[:24]


def _date(label, text):
    hit = re.search(label + r"\s*:?\s*(\d{2}\.\d{2}\.\d{4})", text)
    if hit:
        try:
            return datetime.strptime(hit[1], "%d.%m.%Y").date().isoformat()
        except ValueError:
            pass
    return ""


def _attachment(url, label):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "minfin.gov.ru" or not parsed.path.startswith("/common/")
            or ".." in unquote(parsed.path).split("/")
            or any(ord(c)<32 or c=="\\" for c in unquote(url))):
        return None
    return dict(url=url, label=label, size=approx_bytes(label), supported=public_file(url))


def batches(folder, names):
    for name in names:
        if not re.fullmatch(r"batch-[0-9a-f]{16}\.json", name):
            raise ValueError("Invalid batch")
        path = folder / name
        if path.is_symlink() or path.stat().st_size > 6_000_000:
            raise ValueError("Unsafe batch")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest()[:16] != name[6:22]:
            raise ValueError("Changed catalogue batch")
        yield from json.loads(raw)


def collect(sources, verified=None):
    """Preserve first appearance, all provenance and file variants, including conflicts."""
    verified = verified or {}
    merged, counts = {}, Counter()
    for source, rows in sources.items():
        for position, row in enumerate(rows, 1):
            counts[source] += 1
            key = _id(row)
            record = merged.setdefault(key, dict(
                id=key, title=row["title"], url=row["url"], kind=row["kind"], tags=row["tags"],
                published=_date("Опубликовано", row["date"]), modified=_date("Изменено", row["date"]),
                raw_date=row["date"], appearances={}, files={}, issues=[], variants=[]))
            record["appearances"].setdefault(source, []).append(position)
            if (row["title"], row["url"], row["date"]) != (record["title"], record["url"], record["raw_date"]):
                variant = {k: row[k] for k in ("title", "url", "date")}
                if variant not in record["variants"]:
                    record["variants"].append(variant)
            for url, label in row["files"]:
                file = _attachment(url, label)
                if file is None:
                    if [url, label] not in record["issues"]:
                        record["issues"].append([url, label])
                    continue
                if url in verified and re.fullmatch(r"[a-f0-9]{64}",verified[url]):
                    file["sha256"] = verified[url]
                record["files"].setdefault(url, file)
    for row in merged.values():
        row["files"] = list(row["files"].values())
        row["priority"] = priority(row, bool({"history","extra_history"} & row["appearances"].keys()))
        row["topic"] = TOPICS[row["priority"]]
        row["instrument"] = bool(ACT.search(row["kind"].lower()))
        row["project"] = ("projects" in row["appearances"] or "проект" in row["kind"].lower()
                          or row["title"].lower().startswith(("проект ","проекты ")))
    return list(merged.values()), dict(counts)


def queue(cards):
    """One entry per URL with all referring IDs. Never fetch external or unvetted links."""
    files = {}
    chronological = sorted(cards, key=lambda x: x["published"], reverse=True)
    for card in sorted(chronological, key=lambda x: (x["priority"], x["project"], not x["instrument"])):
        for f in card["files"]:
            info = files.setdefault(f["url"], dict(f, priority=card["priority"], topic=card["topic"], cards=[]))
            info["cards"].append(card["id"])
    return list(files.values())


def next_files(cards, *, count=20, budget=64*1024**2, max_file=32*1024**2, skipped=()):
    """Offer a bounded download batch. Never fetch, open, or execute a URL here."""
    ignored=set(skipped)
    if not (1<=count<=500 and 0<max_file<=32*1024**2 and budget>0):
        raise ValueError("Invalid batch limits")
    pending=[]
    for row in queue(cards):
        size=row.get("size")
        if ("sha256" in row or not row["supported"] or not public_file(row["url"])
                or not size or size>min(budget,max_file) or row["url"] in ignored
                or not any(c.isdigit() for c in row["cards"])):
            continue
        pending.append(row)
        budget-=size
        if len(pending)==count:
            break
    return pending


def summary(cards, counts):
    files = queue(cards)
    return dict(positions=counts, unique_cards=len(cards),
                unique_by_source={s: sum(s in c["appearances"] for c in cards) for s in counts},
                no_attached_files=sum(not c["files"] for c in cards),
                ambiguous_links=sum(len(c["issues"]) for c in cards), variants=sum(bool(c["variants"]) for c in cards),
                distinct_files=len(files), supported=sum(f["supported"] for f in files),
                with_local_sha256=sum("sha256" in f for f in files),
                known_bytes=sum(f["size"] or 0 for f in files), unknown_size=sum(f["size"] is None for f in files),
                by_topic={name: sum(c["topic"] == name for c in cards) for name in TOPICS})
