"""Public, workspace-wide archive, refreshed only by committed monitor creation.

The outbox has no foreign keys to owners or connections. The worker knows the
three public homes but receives no profile, secret, table name, prompt or row.
"""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time

import httpx

from . import basel, basel_edition, minfin_archive, publications, source_markdown
from .public_ocr import atomic, sha
from .rule_graph import fingerprint

ORDER = ("basel", "cbr", "minfin")
BATCH = {"basel": 4, "cbr": 3, "minfin": 2}
MIN_FREE = 512 * 1024**2
RULE_WORD = re.compile(r"\b(?:shall|must|required|minimum|maximum|at least|at most|may not|not exceed|"
                       r"no more than|no less than|cannot exceed|prohibited|should|withdrawn|repealed|"
                       r"не менее|не более|не ниже|не выше|не может превышать|не позднее|не вправе|"
                       r"не допускается|долж(?:ен|на|но|ны)|обязан(?:а|ы|о)?|"
                       r"запрещ\w*|минимальн\w*|максимальн\w*|норматив\w*|утрач\w* силу)\b|[≥≤]", re.I)
AMBIGUOUS = re.compile(r"\b(?:unless|except|or|exempt\w*|does not apply|may not|should|no longer|"
                       r"за исключением|если иное|кроме|или|либо|не применя\w*|утрач\w* силу)\b", re.I)
BOUND = re.compile(r"(?P<op>≥|≤|must not exceed|cannot exceed|at most|no more than|at least|"
                   r"no less than|не менее|не ниже|не выше|не более|не может превышать)"
                   r"\s*(?P<value>\d{1,8}(?:[.,]\d{1,8})?)\s*(?P<unit>%|per cent\b|percent\b|процент\w*\b|"
                   r"дней\b|дня\b|день\b|days?\b)", re.I)
METRIC = re.compile(r"(?<!\w)(?:Н\d{1,2}(?:\.\d{1,2})?|CET1|LCR|NSFR|TLAC|TIER1|LR)(?!\w)", re.I)

DDL = """
CREATE TABLE IF NOT EXISTS archive_queue (
    id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL, requested TEXT NOT NULL, finished TEXT);
CREATE TABLE IF NOT EXISTS archive_feeds (
    authority TEXT PRIMARY KEY, checked TEXT NOT NULL, state TEXT NOT NULL, last_ok TEXT,
    size INTEGER, sampled INTEGER, indexed INTEGER, candidates INTEGER, errors INTEGER, digest TEXT);
CREATE TABLE IF NOT EXISTS archive_links (
    authority TEXT NOT NULL, ref TEXT NOT NULL, number TEXT NOT NULL, url TEXT NOT NULL,
    stamp TEXT, metadata TEXT NOT NULL, first_seen TEXT NOT NULL, seen TEXT NOT NULL,
    attempted TEXT, indexed_metadata TEXT, head TEXT, issue TEXT,
    PRIMARY KEY(authority,ref));
CREATE TABLE IF NOT EXISTS archive_versions (
    version TEXT PRIMARY KEY, authority TEXT NOT NULL, ref TEXT NOT NULL, metadata TEXT NOT NULL,
    number TEXT NOT NULL, url TEXT NOT NULL, stamp TEXT, observed TEXT NOT NULL,
    original TEXT NOT NULL, content TEXT NOT NULL, manifest TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS archive_by_ref ON archive_versions(authority,ref,observed);
CREATE TABLE IF NOT EXISTS archive_history (
    id INTEGER PRIMARY KEY, authority TEXT NOT NULL, ref TEXT NOT NULL, observed TEXT NOT NULL,
    previous TEXT, version TEXT NOT NULL REFERENCES archive_versions(version));
CREATE VIRTUAL TABLE IF NOT EXISTS archive_text USING fts5(
    body,version UNINDEXED,document UNINDEXED,clause UNINDEXED,url UNINDEXED,digest UNINDEXED);
CREATE TABLE IF NOT EXISTS archive_reviews (
    id INTEGER PRIMARY KEY, revision TEXT NOT NULL UNIQUE, version TEXT NOT NULL REFERENCES archive_versions(version),
    event INTEGER NOT NULL REFERENCES archive_history(id), source TEXT NOT NULL, suggestion TEXT NOT NULL,
    draft TEXT, status TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    actor INTEGER, policy TEXT, series TEXT);
CREATE INDEX IF NOT EXISTS archive_review_status ON archive_reviews(status,id);
CREATE INDEX IF NOT EXISTS archive_review_series ON archive_reviews(series,id);
CREATE TABLE IF NOT EXISTS archive_actions (
    id INTEGER PRIMARY KEY, review_id INTEGER NOT NULL REFERENCES archive_reviews(id), admin_id INTEGER NOT NULL,
    action TEXT NOT NULL, revision TEXT NOT NULL, recorded TEXT NOT NULL, draft TEXT, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS regulatory_admins (user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def request(state, db):
    """Call inside the same transaction that creates the schedule."""
    db.execute("""INSERT INTO archive_queue VALUES(1,'queued',?,NULL)
                  ON CONFLICT(id) DO UPDATE SET state='queued',requested=excluded.requested,finished=NULL
                  WHERE state!='queued'""", (now(),))
    # Claim starts with BEGIN IMMEDIATE. Even a wake before commit cannot see an uncommitted event.
    state.archive_wake.set()


def folder(state):
    return state.path.with_name(state.path.name + ".public")


def store(root, raw, category="original"):
    digest = sha256(raw).hexdigest()
    directory = root / category / digest[:2]
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = directory / digest
    if file.is_symlink() or file.exists() and sha(file) != digest:
        raise ValueError("Invalid archive object")
    if not file.exists():
        if shutil.disk_usage(directory).free < MIN_FREE + len(raw):
            raise OSError("Archive storage reserved")
        atomic(file, raw)
    return digest


def verify_objects(root, manifest):
    if (not isinstance(manifest, list) or not 2 <= len(manifest) <= 512
            or any(not isinstance(obj,list) or len(obj)!=2 or not all(isinstance(s,str) for s in obj)
                   for obj in manifest)
            or {obj[0] for obj in manifest} != {"original","markdown"}):
        return False
    for category, digest in manifest:
        if category not in ("original", "markdown") or not re.fullmatch("[a-f0-9]{64}", digest):
            return False
        path = root / category / digest[:2] / digest
        if path.is_symlink() or not path.is_file() or sha(path) != digest:
            return False
    return True


def suggestion(text):
    """Conservative hints. No inferred jurisdiction, period or applicability."""
    if source_markdown.EXAMPLE.search(text):
        return {}
    bounds = list(BOUND.finditer(text))
    codes = {m.group().upper() for m in METRIC.finditer(text)}
    hint = {"field": codes.pop()} if len(codes) == 1 else {}
    if len(bounds) == 1 and not AMBIGUOUS.search(text):
        match = bounds[0]
        op = "≥" if match["op"].lower() in ("≥", "at least", "no less than", "не менее", "не ниже") else "≤"
        hint.update(op=op, value=match["value"].replace(",", "."),
                    unit="days" if match["unit"].lower().startswith(("д", "day")) else "pct")
    return hint


class Interrupted(Exception):
    pass


FRAGMENT = " · фрагмент "
SUPPLEMENT = re.compile(r"[A-Z]{3}\d{2}\.(?:TABLE\.\d+|H\d{3,}|\d+\(3\))")


def located_basel(pages):
    """Keep the original BIS anchor, disambiguating rows within its unnumbered sections.

    Earlier local baselines stored every row under the same table reference. Apply
    the same numbering to them in insertion order without rewriting their evidence.
    Never repair a duplicate numbered paragraph or a non-BIS document this way.
    """
    counts = Counter()
    for document, clause, url, digest, text in pages:
        if SUPPLEMENT.fullmatch(clause):
            key = document, clause
            counts[key] += 1
            if counts[key] > 1:
                clause += FRAGMENT + str(counts[key])
        yield document, clause, url, digest, text


def read_publication(root, row, fetch):
    """Read an entire edition before publishing any page or advancing a head."""
    authority, ref, number, url = (row[k] for k in ("authority", "ref", "number", "url"))
    if not re.fullmatch({"cbr": publications.CBR, "minfin": publications.MINFIN,
                         "basel": publications.BIS}[authority], url, re.I):
        raise ValueError("Unrecognised document URL")
    raw = fetch(url)
    original = store(root, raw)
    manifest = [["original", original]]
    pages = []
    if authority == "basel":
        html = raw.decode("utf-8-sig")
        parts = basel.web_passages(ref, html)
        extra = basel_edition.supplements(ref, html)
        baseline = basel_edition.chapters().get(ref)
        # BCP02.11 precedes BCP02.10 in the official HTML. Preserve the published
        # order in the digest, but check for gaps, duplicates and a truncated tail.
        if (not re.search(r"</html\s*>\s*$", html, re.I) or "chapters-content" not in html
                or not parts and ref != "SCO95" or len(parts) > 2000
                or {k for k, _ in parts} != {f"{ref}.{i}" for i in range(1, len(parts)+1)}
                or baseline and url == baseline["url"] and len(parts) < baseline["paragraphs"]):
            raise ValueError("Incomplete Basel chapter")
        body = "".join(k + "\t" + text + "\n" for k, text in parts)
        content = fingerprint([sha256(body.encode()).hexdigest(), basel_edition.supplement_digest(extra)])
        pages.extend((number, k, url + "#" + k[3:], original, text) for k, text in parts)
        pages.extend(located_basel((number, k, url + ("#" + anchor if anchor else ""), original, text)
                                   for k, anchor, text in extra))
        md = source_markdown.markdown(original, [p[1] + " " + p[-1] for p in pages])
        manifest.append(["markdown", store(root, md.encode(), "markdown")])
    elif authority == "cbr":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Not a PDF")
        md = publications.convert_public(raw)
        if not md.startswith("# SHA-256 " + original + "\n"):
            raise ValueError("Wrong PDF version")
        pages.extend((number, "с. " + str(i), url + "#page=" + str(i), original, text)
                     for i, text in source_markdown.read_pages(md))
        manifest.append(["markdown", store(root, md.encode(), "markdown")])
        content = original
    else:
        attachments = minfin_archive.attachments(raw.decode("utf-8-sig"))
        if not 1 <= len(attachments) <= 16:
            raise ValueError("Incomplete publication")
        size = 0
        parts = []
        for link in attachments:
            data = fetch(link)
            size += len(data)
            if size > 32*1024**2:
                raise ValueError("Oversized attachments")
            digest = store(root, data)
            manifest.append(["original", digest])
            for _, title, part, md, _, kind in minfin_archive.article_sources(root / "minfin", url, link, data, parts, {}):
                if len(parts) > 128:
                    raise ValueError("Too many attachments")
                manifest.append(["markdown", store(root, md.encode(), "markdown")])
                pages.extend((title, ("лист " if kind == "worksheet" else "фрагмент ") + str(i), link, part, text)
                             for i, text in source_markdown.read_pages(md))
        content = fingerprint(sorted((r["url"], r["parent"], r["member"], r["digest"]) for r in parts))
    if (not pages or len(pages) > 5000 or sum(len(p[-1]) for p in pages) > 16*1024**2
            or not any(p[-1].strip() for p in pages)):
        raise ValueError("Empty or excessive public text")
    return original, content, manifest, pages


def candidate_rows(authority, pages, known):
    seen = set()
    for document, clause, url, digest, text in pages:
        if not text.strip() or fingerprint([document, clause, text]) in known:
            continue
        if source_markdown.quality(text, authority == "basel") != "text":
            continue
        for line in re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z0-9])|\n\s*\n", text):
            quote = " ".join(line.split())
            match = RULE_WORD.search(quote)
            if not match or source_markdown.EXAMPLE.search(quote):
                continue
            start = max(0, match.start()-150)
            quote = quote[start:start+800]
            signature = document, clause, quote
            if signature in seen:
                continue
            seen.add(signature)
            yield dict(authority=authority, document=document, clause=clause, url=url, digest=digest, quote=quote)


def excerpt(text, other=""):
    """Keep enough context around the first difference, even inside long PDF pages."""
    text, other = (" ".join(t.split()) for t in (text, other))
    changed = next((i for i,(l,r) in enumerate(zip(text, other)) if l!=r), min(len(text),len(other)))
    start = max(0, min(len(text)-800, changed-220))
    return text[start:start+800]


def compare(authority, pages, known, earlier, pending, url, original):
    """Compare at the same document/locator only. Lost text is never a rule of its own."""
    old = {(d,c):(u,h,t) for d,c,u,h,t in earlier}
    new = {(d,c):(u,h,t) for d,c,u,h,t in pages}
    if len(new)!=len(pages) or len(old)!=len(earlier):
        raise ValueError("Ambiguous document locator")

    def evidence(key, current):
        link, digest, text = old[key]
        return dict(authority=authority, document=key[0], clause=key[1], url=link, digest=digest,
                    quote=excerpt(text, current))

    emitted = set()
    for candidate in candidate_rows(authority, pages, known):
        key = candidate["document"], candidate["clause"]
        emitted.add(key)
        if key in old:
            current = new[key][2]
            if old[key][2] != current:
                candidate.update(change="modified", before=evidence(key, current))
            else:
                candidate.update(change="carried" if key in pending else "edition")
        else:
            candidate.update(change="added" if earlier else "first")
        yield candidate
    for key, (_,_,text) in old.items():
        if key in emitted or key in new and text == new[key][2]:
            continue
        # A change can remove the mandatory verb, a table row, or the whole clause.
        # Direct the reviewer to the evidence without treating removal as a repeal.
        if (key not in pending and not RULE_WORD.search(text)
                and not (authority=="basel" and re.search(r"\d\s*(?:%|basis points?)",text,re.I))):
            continue
        if key not in pending and source_markdown.EXAMPLE.match(text.lstrip()):
            continue
        link, digest, current = new.get(key,(url,original,""))
        yield dict(authority=authority,document=key[0],clause=key[1],url=link,digest=digest,
                   change="recheck" if current else "missing",advisory=True,
                   before=evidence(key,current),quote=excerpt(current,text))


def _seed(row):
    if row["authority"] == "basel":
        info = basel_edition.chapters().get(row["ref"])
        if info and row["url"] == info["url"]:
            return fingerprint([info["text_sha256"], info["supplement_sha256"]])
    return None


def _dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def publish(state, row, bundle):
    """Atomically index the new edition, invalidate old drafts and route new clauses."""
    original, content, manifest, pages = bundle
    authority, ref = row["authority"], row["ref"]
    previous = row["head"]
    version = fingerprint([authority, ref, row["metadata"], content])
    stamp = now()
    known, pending, earlier = set(), set(), []
    with state.transaction() as db:
        if previous and previous != version:
            before = db.execute("SELECT stamp,url FROM archive_versions WHERE version=?", (previous,)).fetchone()
            earlier = db.execute("SELECT document,clause,url,digest,body FROM archive_text WHERE version=? ORDER BY rowid",
                                 (previous,)).fetchall()
            if authority == "basel":
                earlier = list(located_basel(earlier))
            for raw, in db.execute("SELECT source FROM archive_reviews WHERE version=? AND status='pending'",
                                   (previous,)):
                source = json.loads(raw)
                if not source.get("advisory"):
                    pending.add((source["document"],source["clause"]))
            if before == (row["stamp"], row["url"]):
                known.update(fingerprint([d,c,t]) for d,c,_,_,t in earlier if (d,c) not in pending)
    baseline = previous is None and _seed(row) == content
    proposals = []
    if not baseline and previous != version:
        for item in compare(authority,pages,known,earlier,pending,row["url"],original):
            proposals.append(item)
            if len(proposals) > 1024:
                raise ValueError("Too many candidate clauses for automatic review")
    with state.transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""UPDATE archive_links SET attempted=?, indexed_metadata=metadata, issue=NULL, head=?
                               WHERE authority=? AND ref=? AND metadata=? AND head IS ?""",
                             (stamp, version, authority, ref, row["metadata"], previous))
        if not changed.rowcount:
            raise ValueError("Superseded archive observation")
        if previous == version:
            return 0, 0
        added = db.execute("""INSERT OR IGNORE INTO archive_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                           (version, authority, ref, row["metadata"], row["number"], row["url"], row["stamp"],
                            stamp, original, content, _dump(manifest)))
        if added.rowcount:
            db.executemany("INSERT INTO archive_text VALUES(?,?,?,?,?,?)",
                           [(text, version, doc, clause, url, digest) for doc, clause, url, digest, text in pages])
        event = db.execute("INSERT INTO archive_history(authority,ref,observed,previous,version) VALUES(?,?,?,?,?)",
                           (authority, ref, stamp, previous, version)).lastrowid
        if previous:
            # Review-only notices remain visible until acknowledged. A later source
            # revision cannot turn a missing clause into an executable condition.
            db.execute("""UPDATE archive_reviews SET status='superseded',updated=?
                          WHERE version=? AND status='pending' AND coalesce(json_extract(source,'$.advisory'),0)=0""",
                       (stamp, previous))
        for candidate in proposals:
            source = dict(candidate, version=version)
            revision = fingerprint([event, source])
            db.execute("""INSERT INTO archive_reviews(revision,version,event,source,suggestion,status,created,updated)
                          VALUES(?,?,?,?,?,'pending',?,?)""",
                       (revision, version, event, _dump(source),
                        _dump({} if source.get("advisory") else suggestion(source["quote"])), stamp, stamp))
    return 1, len(proposals)


def discover(state, authority, fetch):
    raw = fetch(publications.HOMES[authority])
    found = publications.discover(authority, raw.decode("utf-8-sig"))
    if authority == "basel" and not set(basel_edition.chapters()).issubset({r[0] for r in found}):
        raise ValueError("Missing chapters")
    digest = store(folder(state), raw)
    stamp = now()
    with state.transaction() as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT size FROM archive_feeds WHERE authority=?", (authority,)).fetchone()
        if last and last[0] and len(found) < .9 * last[0]:
            raise ValueError("Incomplete publication list")
        db.executemany("""INSERT INTO archive_links(authority,ref,number,url,stamp,metadata,first_seen,seen)
                          VALUES(?,?,?,?,?,?,?,?)
                          ON CONFLICT(authority,ref) DO UPDATE SET
                          number=excluded.number, url=excluded.url, stamp=excluded.stamp,
                          metadata=excluded.metadata, seen=excluded.seen,
                          attempted=CASE WHEN metadata=excluded.metadata THEN attempted END,
                          issue=CASE WHEN metadata=excluded.metadata THEN issue END""",
                       [(authority, *r, stamp, stamp) for r in found])
        rows = [dict(r) for r in db.execute("SELECT * FROM archive_links WHERE authority=?", (authority,))]
    def priority(item):
        ref = item["ref"]
        changed = item["head"] and item["metadata"] != item["indexed_metadata"]
        priority = ("RBC20", "SRP36", "SCO40", "OPE25", "RBC90", "DIS51", "LEX20", "LCR20")
        if authority == "basel" and not item["head"] and _seed(item) is None:
            changed = True
        # Avoid starving other documents when one public file consistently fails.
        rank = 0 if changed and not item["issue"] else 1 if not item["attempted"] else 2
        if authority == "basel":
            order = priority.index(ref) if ref in priority else len(priority)
        else:
            order = -int(ref.removeprefix("official")[:18])
        return rank, item["attempted"] or "", order, ref
    return digest, len(found), sorted(rows, key=priority)[:BATCH[authority]]


def refresh(state, authority, fetch):
    """A small rolling batch also rechecks links whose public metadata did not change."""
    root = folder(state)
    try:
        digest, size, rows = discover(state, authority, fetch)
    except Interrupted:
        raise
    except Exception:
        # Keep the last complete feed, links and index, including on 503 / HTML challenges.
        with state.transaction() as db:
            db.execute("""INSERT INTO archive_feeds(authority,checked,state) VALUES(?,?,'unavailable')
                          ON CONFLICT(authority) DO UPDATE SET checked=excluded.checked,state=excluded.state""",
                       (authority, now()))
        return "unavailable"
    errors = indexed = candidates = 0
    for row in rows:
        try:
            count, created = publish(state, row, read_publication(root, row, fetch))
            indexed += count
            candidates += created
        except Interrupted:
            raise
        except Exception as exc:
            errors += 1
            # Never persist arbitrary error text, paths or HTML from the network.
            issue = "network" if isinstance(exc, httpx.HTTPError) else "review"
            with state.transaction() as db:
                db.execute("""UPDATE archive_links SET attempted=?,issue=?
                              WHERE authority=? AND ref=? AND metadata=?""",
                           (now(), issue, authority, row["ref"], row["metadata"]))
    result = "partial" if errors else "ok"
    stamp = now()
    with state.transaction() as db:
        db.execute("""INSERT INTO archive_feeds VALUES(?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(authority) DO UPDATE SET checked=excluded.checked,state=excluded.state,
                      last_ok=coalesce(excluded.last_ok,last_ok),size=excluded.size,sampled=excluded.sampled,
                      indexed=excluded.indexed,candidates=excluded.candidates,errors=excluded.errors,digest=excluded.digest""",
                   (authority, stamp, result, None if errors else stamp, size, len(rows), indexed, candidates,
                    errors, digest))
    return result


class ArchiveWorker(threading.Thread):
    """A single durable, coalescing outbox. No calendar, startup crawl or repeat polling."""
    def __init__(self, state, stop, transport=None):
        super().__init__(name="dataguard-public-archive", daemon=True)
        self.state, self.stop, self.transport = state, stop, transport
        with state.transaction() as db:
            # WorkspaceServer holds the exclusive instance lock.
            db.execute("UPDATE archive_queue SET state='queued' WHERE state='running'")
            if db.execute("SELECT 1 FROM archive_queue WHERE state='queued'").fetchone():
                state.archive_wake.set()
        self.start()

    def fetch(self, url):
        if self.stop.is_set():
            raise Interrupted()
        if self.transport is None:
            elapsed = time.monotonic() - getattr(self, "previous_request", 0)
            if elapsed < 1 and self.stop.wait(1-elapsed):
                raise Interrupted()
            self.previous_request = time.monotonic()
        return publications.get(url, self.transport)

    def consume(self):
        with self.state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("UPDATE archive_queue SET state='running' WHERE state='queued'").rowcount:
                return
        result = "failed"
        try:
            reports = [refresh(self.state, authority, self.fetch) for authority in ORDER]
            result = "complete" if all(r == "ok" for r in reports) else "partial"
        except Interrupted:
            result = "queued"
        finally:
            with self.state.transaction() as db:
                db.execute("UPDATE archive_queue SET state=?,finished=? WHERE state='running'",
                           (result, None if result == "queued" else now()))

    def run(self):
        wake = self.state.archive_wake
        while not self.stop.is_set():
            wake.wait()
            wake.clear()
            if self.stop.is_set():
                break
            try:
                self.consume()
            except sqlite3.OperationalError:
                if not self.stop.wait(1):
                    wake.set()
