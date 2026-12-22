"""Optional local scan recognition. Produces a separate, version-bound search layer."""
import argparse
import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing

from . import cbr


def recognize(path, start, end):
    result = subprocess.run([str(cbr.ROOT / "vision"), str(path), str(start), str(end)],
                            check=True, capture_output=True, timeout=300)
    return [json.loads(line) for line in result.stdout.splitlines()]


def run(root, numbers, limit):
    if not 1 <= limit <= 5000 or not numbers:
        raise ValueError("Specify document numbers and a bounded page limit")
    with cbr.connection(root) as index, closing(sqlite3.connect(root / "ocr.sqlite3")) as db:
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS ocr USING fts5(
            body, digest UNINDEXED, page UNINDEXED)""")
        for number in numbers:
            rows = index.execute("""SELECT id,url,digest FROM acts
                WHERE number=? AND status IN ('scan','pdf')""", (number.upper(),)).fetchall()
            if len(rows) != 1:
                raise ValueError("No unique standalone PDF for " + number)
            doc,url,digest = rows[0]
            path = cbr.local_path(dict(id=doc,url=url), root)
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Changed PDF")
            done = {r[0] for r in db.execute("SELECT page FROM ocr WHERE digest=?", (digest,))}
            for start in range(1, limit+1, 8):
                end = min(limit, start+7)
                if all(n in done for n in range(start, end+1)):
                    continue
                batch = recognize(path, start, end)
                with db:
                    for n, body in batch:
                        if not start <= n <= end or not isinstance(body, str):
                            raise ValueError("Invalid OCR result")
                        if n not in done:
                            db.execute("INSERT INTO ocr VALUES(?,?,?)", (body,digest,n))
                            done.add(n)
                print(number, len(done), flush=True)
                if not batch or batch[-1][0] < end:
                    break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("numbers", nargs="+")
    parser.add_argument("--limit", type=int, default=5)
    options = parser.parse_args()
    run(cbr.ROOT, options.numbers, options.limit)
