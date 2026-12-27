"""Local mention detection. Numeric spans compete for the same suffix.

The tokenizer only proposes candidates. A logistic ranker trained on artificial
page boundaries and hard negatives selects a span or abstains. Never change a
digit or replace one act type by another, even for an absent document.
"""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import re

WEIGHTS = Path(__file__).with_name("act_ranker.json")
SPACE = r"[\s\u200b\u2060\ufeff]"
DASH = r"[-‐‑‒–—−﹣－\u00ad]"
SEAM = re.compile(r"(?<=[0-9])"+SPACE+r"{0,10}"+DASH+SPACE+r"{0,10}"
                  r"(?P<kind>Ф"+SPACE+r"{0,4}З|[МО]"+SPACE+r"{0,4}Р|[ИПУ])",re.I)
GAP = re.compile(SPACE)
COUNTER = re.compile(r"(?<!\w)(?:пп?|пункт\w*|подпункт\w*|глав\w*|стр(?:аниц\w*)?|ст(?:ать\w*)?|"
                     r"част\w*|ч|раздел\w*|приложени\w*|табл\w*|форм\w*|абзац\w*|лист\w*|граф\w*)\.?\s*$",re.I)
NUMBER_BEFORE = re.compile(r"(?<!\w)([0-9]{1,6})"+SPACE+r"{1,8}$")
DATE_END = re.compile(r"(?:\d[./,]\d{1,2}[./,]|\d[.,])$")
SUFFIX = re.compile(r"[\w]{1,24}")
FEATURES = ("complete", "embedded", "fragments", "too_long", "left_number", "join_counter", "skip_counter",
            "join_year", "skip_year", "join_date", "skip_date", "leading_zero", "title_glue", "sentence_glue",
            "lowercase_glue", "other_glue", "digits", "marker", "thin", "newline", "in_list")


@dataclass(frozen=True)
class Hit:
    number: str
    start: int
    end: int
    score: float


def windows(text):
    """Bounded enumerator, independent of the set of acts installed on the host."""
    for match in SEAM.finditer(text):
        end=match.end()
        kind=GAP.sub("",match["kind"])
        tail=SUFFIX.match(text,end)
        following=tail[0] if tail else ""
        glued=kind.isupper() and following.isalpha()
        title=bool(glued and following.istitle() and len(following)>1)
        sentence=bool(glued and following.islower() and len(following)>1)
        lowercase=bool(not kind.isupper() and following)
        other=bool(following and not (title or sentence or lowercase))
        pos=match.start()
        bits=[]
        options=[]
        while pos and len(bits)<6:
            last=pos
            while pos and text[pos-1] in "0123456789" and last-pos<=6:
                pos-=1
            if pos==last:
                break
            bits.insert(0,text[pos:last])
            digits="".join(bits)
            if len(digits)>6:
                break
            before=text[max(0,pos-60):pos]
            previous=NUMBER_BEFORE.search(before)
            older=before[:previous.start()] if previous else ""
            multi=len(bits)>1
            is_year=lambda s: len(s)==4 and "1900"<=s<="2100"
            feat=(
                not following, bool(before and (before[-1].isalnum() or before[-1]=="_")),
                min(len(bits)-1,2), len(digits)>4, bool(previous),
                multi and bool(COUNTER.search(before)), bool(previous and COUNTER.search(older)),
                multi and is_year(bits[0]), bool(previous and is_year(previous[1])),
                multi and bool(DATE_END.search(before)), bool(previous and DATE_END.search(older)),
                digits.startswith("0"), title, sentence, lowercase, other,
                min(len(digits),3), before.rstrip().endswith("№"),
                bool(re.search("[\u00a0\u202f\u200b]",text[pos:match.start()])),
                "\n" in text[pos:match.start()], bool(re.search(r"\d\s*[,;]\s*$",before)))
            options.append((digits+"-"+kind.upper(),pos,end,feat))
            if not previous:
                break
            pos-=len(previous[0])-len(previous[1])
        if options:
            yield options


@lru_cache(maxsize=1)
def model():
    data=json.loads(WEIGHTS.read_text(encoding="utf-8"))
    if tuple(data["features"])!=FEATURES or len(data["weights"])!=len(FEATURES):
        raise ValueError("Act model feature mismatch")
    return data["intercept"], data["weights"]


def rank_spans(text):
    bias,weights=model()
    groups=[]
    for group in windows(text):
        options=[]
        for number,start,end,features in group:
            z=bias+sum(w*f for w,f in zip(weights,features,strict=True))
            options.append(Hit(number,start,end,1/(1+math.exp(-z))))
        groups.append(sorted(options,key=lambda h:-h.score))
    return groups


def accepted(text):
    for ranked in rank_spans(text):
        if ranked[0].score>=.8 and (len(ranked)==1 or ranked[0].score-ranked[1].score>=.3):
            yield ranked[0]


def replace_spans(text, *, remove=False):
    """Normalize on a working copy only. Offsets always refer to the original."""
    parts=[]
    last=0
    for hit in accepted(text):
        parts.append(text[last:hit.start])
        if not remove:
            parts.append(hit.number)
        if remove or text[hit.end:hit.end+1].isalpha():
            parts.append(" ")
        last=hit.end
    parts.append(text[last:])
    return "".join(parts)
