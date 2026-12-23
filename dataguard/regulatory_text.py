"""Conservative separation of excerpts and illustrations, without changing source files."""

import re

_MARKER = r"(?:например|допустим(?=,)|предположим(?=,)|пример(?:ы|а)?|образец|иллюстративный пример|for example|for instance|illustrative examples?|examples?)\b"
_START = re.compile(r"^(?:\d+(?:\.\d+)*\.\s*)?" + _MARKER, re.I)
_INLINE = re.compile(r"\(\s*(?:например|for example|e\.g\.)[^()]{0,800}\)", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=(?:[А-ЯЁA-Z]|\d+\.))")
_REMOVED = re.compile(r"\b(?:утратил[аио]? силу|абзац исключен|пункт исключен|отменен[ао]?\.|repealed|deleted paragraph)\b",re.I)
_GRID = re.compile(r"[│┌┐└┘┬┴├┤─_]{3,}|(?:│\s*){3,}")
_EXAMPLE_TITLE = re.compile(r"^(?:\d+(?:\.\d+)*\.\s*)?(?:пример(?:ы)?(?: расчета)?|образец|illustrative example|example)(?:\s+№?\d+)?[.:]?(?:\s|$)",re.I)


_CONTINUATION = re.compile(
    r"^(?:тогда|в (?:нашем|данном|этом) примере|в результате|таким образом|при этих условиях|"
    r"получаем|следовательно|итого|in this example|therefore|thus|in this case|then)\b", re.I)


def separate(raw):
    """Return a marked excerpt and an illustration. Never infer applicability from either."""
    text = " ".join(raw.split())
    if not text or _GRID.search(text) or not re.search(r"[а-яёa-z]", text, re.I):
        return "", ""
    if _REMOVED.search(text.replace("ё","е")):
        return "", ""
    if _START.match(text):
        return "", text
    pieces, samples = [], []
    following_example = False
    for part in _SENTENCE.split(text):
        if _START.match(part) or following_example and _CONTINUATION.match(part):
            following_example = True
            samples.append(part)
            # A standalone heading can introduce multiple subsequent sentences.
            if _EXAMPLE_TITLE.match(part) and len(part.split()) <= 4:
                return "", text
            pieces.append("[…]")
            continue
        following_example = False
        def omit(match):
            samples.append(match[0][1:-1])
            return "[…]"
        pieces.append(_INLINE.sub(omit, part))
    excerpt = " ".join(pieces)
    if re.search(r"\b(?:например|for example|for instance)\b", excerpt, re.I):
        # An unbalanced or inline illustration cannot be removed reliably.
        return "", text
    return excerpt, " ".join(samples)


def remember(examples, fact, sample):
    if examples is None or not sample or len(examples) >= 3:
        return
    summary = sample[:480] + ("…" if len(sample) > 480 else "")
    if any(entry["summary"] == summary for entry in examples):
        return
    item = {key: fact[key] for key in ("title", "url", "clause", "sha256", "page", "framework") if key in fact}
    examples.append(dict(item, kind="illustration", summary=summary))


def excerpt(raw, terms, fact, examples, limit=350):
    """Inspect context before cutting a page down to the search window."""
    body, sample = separate(raw)
    terms = [t.casefold() for t in terms]
    if sample and (not terms or any(t in sample.casefold() for t in terms)):
        remember(examples, fact, sample)
    if not body:
        return ""
    folded = body.casefold()
    positions = [folded.find(t) for t in terms]
    if any(pos < 0 for pos in positions):
        return ""
    start = max(0, min(positions,default=0)-75)
    end = start + limit
    if positions and max(positions) >= end:
        return ""
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")
