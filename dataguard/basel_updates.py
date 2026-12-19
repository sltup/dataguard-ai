"""Compare BIS chapter metadata with the frozen PDF. No user query is sent to BIS."""

import argparse
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .basel import INDEX, ROOT, attach_web, chapter_links


def compare_catalog(path, home):
    links = chapter_links(home)
    if not path.is_file() or not links:
        raise ValueError("Нет оглавления BIS или локального снимка")
    with closing(sqlite3.connect(path)) as db, db:
        chapters = dict(db.execute("SELECT ref,effective FROM basel WHERE source='pdf' AND length(ref)=5"))
        if not chapters or len(links.keys() & chapters.keys()) < 0.9 * len(chapters):
            raise ValueError("Слишком мало совпадающих глав BIS. Проверьте структуру сайта.")
        baseline = dict(db.execute("""SELECT substr(ref,1,5),url FROM basel WHERE source='bis'
                                      GROUP BY substr(ref,1,5)"""))
        changes = []
        for ref in sorted(links.keys() | chapters.keys()):
            url, stamp = links.get(ref, (ROOT, None))
            old = chapters.get(ref)
            previous = baseline.get(ref, "").split("#")[0]
            if old != stamp or (previous and previous != url):
                changes.append({"chapter": ref, "pdf": old, "web": stamp, "url": url,
                                "published": url.rsplit("/", 1)[-1] if stamp else None})
        report = {"checked": datetime.now(timezone.utc).isoformat(), "count": len(links),
                  "sha256": hashlib.sha256(home.encode()).hexdigest(), "changes": changes}
        db.execute("CREATE TABLE IF NOT EXISTS bis_checks (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("INSERT INTO bis_checks(payload) VALUES (?)", (json.dumps(report),))
        return report


def update_facts(path=INDEX):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            row = db.execute("SELECT payload FROM bis_checks ORDER BY id DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return []
    if not row:
        return []
    report = json.loads(row[0])
    changes = report["changes"]
    prefix = f'{report["checked"][:10]} · глав BIS {report["count"]}, отличий {len(changes)}. '
    facts = []
    for item in changes[:5] or [None]:
        summary = (f'{item["chapter"]} · PDF {item["pdf"] or "—"}, BIS {item["web"] or "—"}, '
                   f'публикация {item["published"] or "—"}. Проверь редакцию вручную.' if item else
                   "Даты действия глав совпадают. Содержание и будущие редакции отдельно не проверялись.")
        facts.append(dict(kind="publication", project="Архив публикаций", title="Basel Framework",
                          clause="Оглавление BIS", url=item["url"] if item else ROOT,
                          indexed=report["checked"], sha256=report["sha256"], summary=prefix + summary))
    return facts


def fetch(url):
    with httpx.stream("GET", url, follow_redirects=False, timeout=30) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            if len(data) + len(chunk) > 10_000_000:
                raise ValueError("Превышен лимит HTML")
            data.extend(chunk)
        return data.decode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Cache BIS HTML once in a new directory and index it")
    parser.add_argument("--offline", type=Path, help="Index a saved BIS HTML directory without network access")
    args = parser.parse_args()
    folder = args.offline or args.archive
    home = (folder / "index.html").read_text(encoding="utf-8") if args.offline else fetch(ROOT)
    report = compare_catalog(INDEX, home)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not folder or report["changes"]:
        return
    if not args.offline:
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "index.html").write_text(home, encoding="utf-8")
        for code, (url, _) in chapter_links(home).items():
            time.sleep(1)
            (folder / f"{code}.html").write_text(fetch(url), encoding="utf-8")
    chapters = {c: (folder / f"{c}.html").read_text(encoding="utf-8") for c in chapter_links(home)}
    print("BIS HTML", attach_web(INDEX, home, chapters))


if __name__ == "__main__":
    main()
