"""Align English evidence and unofficial Russian candidates without changing the source.

Spans never cross paragraph boundaries. The unconstrained contextual draft and the
terminology-aware draft are evaluated independently. A failed check is retained for
human review, never indexed as an accepted translation or used to configure rules.
"""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import re

from . import basel_language as language, translation as tr
from .basel_lexicon import LEX, TINY

PROTECTED = re.compile(tr._BASEL_CITATION+r"|\b(?:FAQ\d*|[A-Z]{2,6}\d{0,2}(?:/\d+)?)\b(?![a-z])"
                       r"|\.{4,}|\b19/12/2026\s+\d+\s*/\s*1430\b")
TERMS = re.compile(r"\b(?:"+"|".join(re.escape(k) for k in sorted(LEX,key=len,reverse=True))+
                   r")\b|(?:"+tr._LITERAL.pattern+")",re.I)
ACRONYM = re.compile(r"(?<![A-Za-z0-9])(?:[GD]-SIB|[A-Z]{2,8}[0-9]{0,2})(?=s?(?![A-Za-z0-9]))")


def codes(text):
    return ACRONYM.findall(text.replace("‐","-").replace("‑","-"))


FALSE_FRIENDS = (
    (r"\bdefault(?:s|ed)?\b",r"по умолчанию|неявк[аи]"),
    (r"\bhaircuts?\b",r"стрижк|прич[её]ск|волос"),
    (r"\btrading desks?\b",r"письменн\w* стол|рабоч\w* стол"),
    (r"\b(?:banking|trading) book\b",r"книг\w*|банковск\w* сч[её]т"),
    (r"\boutput floor\b",r"(?:уров\w*|пол\w*) выпуск|выходн\w+ (?:этаж|дн[аое]|доно|пол|площадк)"),
    (r"\b(?:netting|netted)\b",r"сетк[аи]|сеточн"),
    (r"\btier [12]\b",r"ярус"),
    (r"\bexposure at default\b",r"воздействие"),
    (r"\bcollateral\b",r"побочн"),
    (r"\boptions?\b",r"опци[яию]"),
    (r"\bsupervisor[s]?\b",r"начальник|руководител"),
    (r"\bVM\b",r"виртуальн\w* машин"),
    (r"\bPLA\b",r"освободительн\w* арми"),
    (r"\bPillar [123]\b",r"столб\w*|колонн\w*"),
)
FALSE_FRIENDS = tuple((re.compile(x,re.I),re.compile(y,re.I)) for x,y in FALSE_FRIENDS)
LATIN = re.compile(r"(?<![a-zA-Z])[a-zA-Z]{5,}(?![a-zA-Z])")
ENGLISH = re.compile("[a-zA-Z]")
ALIASES = {"КПК":"CCP","ПД":"PD","ЛГД":"LGD","ТЛАК":"TLAC","КСО":"CSR","ИКТ":"ICT",
           "ИМ":"IM","ФСБ":"FSB","ФСАП":"FSAP","АЧС":"ASF","НОАК":"PLA","ЭПЭ":"EPE","ДРК":"DRC",
           "ФАТФ":"FATF","ИТ":"IT","МСФО":"IFRS","ЭКАИ":"ECAI","МБР":"MDB","МВФ":"IMF",
           "МСП":"SME","ЕC":"EU","ЕС":"EU","ААА":"AAA","АА":"AA"}
ABBREVIATION = re.compile(r"\b(?:"+"|".join(ALIASES)+r")\b")
BOOKS = {
    "банковской книге":"банковском портфеле", "банковской книги":"банковского портфеля",
    "банковскую книгу":"банковский портфель", "банковской книгой":"банковским портфелем",
    "банковская книга":"банковский портфель", "банковских книгах":"банковских портфелях",
    "банковских книг":"банковских портфелей", "банковским книгам":"банковским портфелям",
    "торговой книге":"торговом портфеле", "торговой книги":"торгового портфеля",
    "торговую книгу":"торговый портфель", "торговой книгой":"торговым портфелем",
    "торговая книга":"торговый портфель", "торговых книгах":"торговых портфелях",
    "торговых книг":"торговых портфелей", "торговым книгам":"торговым портфелям",
}
SUPERVISORS = {"руководитель":"надзорный орган","руководители":"надзорные органы",
               "руководителем":"надзорным органом","руководителями":"надзорными органами",
               "руководителю":"надзорному органу","руководителей":"надзорных органов",
               "руководителя":"надзорного органа","руководителям":"надзорным органам"}
DEFAULTS = {"риск по умолчанию":"риск дефолта","риска по умолчанию":"риска дефолта",
            "рисков по умолчанию":"рисков дефолта","риском по умолчанию":"риском дефолта",
            "риски по умолчанию":"риски дефолта","вероятности по умолчанию":"вероятности дефолта",
            "вероятность по умолчанию":"вероятность дефолта","потерь по умолчанию":"потерь при дефолте",
            "потери по умолчанию":"потери при дефолте","убытки по умолчанию":"убытки при дефолте",
            "фонд по умолчанию":"гарантийный фонд","фонда по умолчанию":"гарантийного фонда",
            "фонды по умолчанию":"гарантийные фонды","подверженность по умолчанию":"сумма требований при дефолте",
            "экспозиция по умолчанию":"величина требования при дефолте"}
DOMAINS = (
    (r"\b(?:banking|trading) books?\b",BOOKS),
    (r"\bsupervisors?\b",SUPERVISORS),
    (r"\bdefault\b",DEFAULTS),
    (r"\bhaircuts?\b",{"стрижек":"дисконтов","стрижками":"дисконтами","стрижкам":"дисконтам",
                       "стрижку":"дисконт","надзорные стрижки":"надзорные дисконты",
                       "для стрижки":"для дисконта","размер стрижки":"размер дисконта"}),
    (r"\b(?:in addition|moreover|furthermore|further|also|additionally)\b",{"кроме того":"помимо этого"}),
    (r"\bPillar [123]\b",{"столпу":"компоненту","столпа":"компонента","столпе":"компоненте",
                           "столп":"компонент"}),
)
DOMAINS = tuple((re.compile(en,re.I),re.compile(r"\b(?:"+"|".join(map(re.escape,ru))+r")\b",re.I),ru)
                for en,ru in DOMAINS)
MANAGEMENT = re.compile(r"\b(?:manag\w*|director\w*|officer\w*|executive\w*|head\w*|chief|lead\w*)\b",re.I)
PROPER = {"Euribor","Brent","LIBOR","Nasdaq","Nasdaq100"}
RECOMMENDATION = re.compile(r"\b(?:следует|рекомендуется|рекомендуют|рекомендовано|целесообразно)\b",re.I)


def break_text(text):
    """Protect section references, abbreviations, and punctuation from re-tokenisation."""
    start=0
    for m in PROTECTED.finditer(text):
        yield from chunks(text[start:m.start()])
        yield m[0],False
        start=m.end()
    yield from chunks(text[start:])


def chunks(text):
    while text:
        size=len(text)
        if size>320:
            size=320
            for delim in (r"(?<=[.!?;])\s+",r"(?<=,)\s+",r"\s+"):
                cuts=[m.end() for m in re.finditer(delim,text[:320]) if m.end()>85]
                if cuts:
                    size=cuts[-1]
                    break
        piece,text=text[:size],text[size:]
        alpha=ENGLISH.search(piece)
        if alpha is None:
            yield piece,False
            continue
        a,b=alpha.start(),len(piece.rstrip())
        if a:
            yield piece[:a],False
        yield piece[a:b],True
        if b<len(piece):
            yield piece[b:],False


def prose(text):
    letters=list(ENGLISH.finditer(text))
    if not letters:
        if text:
            yield text,text
        return
    a,b=letters[0].start(),letters[-1].end()
    if a:
        yield text[:a],text[:a]
    words=text[a:b]
    if words.lower() in TINY:
        yield words,TINY[words.lower()]
    elif len(words)==1:
        yield words,words
    else:
        pos=0
        for m in re.finditer(r"[,;:]\s+|(?<=\.)\s+",words):
            if m.start()-pos>=70 and len(words)-m.end()>=15:
                yield words[pos:m.start()],None
                yield m[0],m[0]
                pos=m.end()
        if pos<len(words):
            yield words[pos:],None
    if b<len(text):
        yield text[b:],text[b:]


def guide(text):
    start=0
    for m in TERMS.finditer(text):
        yield from prose(text[start:m.start()])
        yield m[0],LEX.get(m[0].lower(),m[0])
        start=m.end()
    yield from prose(text[start:])


@lru_cache(maxsize=131072)
def reason(source, target):
    issue=tr.rejection(source,target,"en_ru")
    if issue:
        return issue
    if not tr.same_anchors(source,target):
        return "citation"
    if codes(source)!=codes(target):
        return "acronym"
    if any(a.search(source) and b.search(target) for a,b in FALSE_FRIENDS):
        return "terminology"
    if any(not m[0].isupper() and not (m[0] in PROPER and m[0] in source)
           and not (m[0]=="passu" and "pari passu" in target and "pari passu" in source)
           for m in LATIN.finditer(target)):
        return "untranslated"
    return ""


def restored(source,target):
    """Source-bound terminology corrections on a draft. Never invent a number or code."""
    if not target:
        return ""
    if ABBREVIATION.search(target):
        expected = codes(source)
        converted = ABBREVIATION.sub(lambda m:ALIASES[m[0]] if ALIASES[m[0]] in expected else m[0],target)
        if codes(converted)==expected:
            target = converted
    for en,ru,table in DOMAINS:
        if not en.search(source):
            continue
        if table is SUPERVISORS and MANAGEMENT.search(source):
            continue
        if table is DEFAULTS and re.search(r"\bby default\b",source,re.I):
            continue
        def substitute(match):
            term=table[match[0].lower()]
            return term[0].upper()+term[1:] if match[0][0].isupper() else term
        target=ru.sub(substitute,target)
    return tr._original_spelling(source,target) or target


@dataclass(frozen=True)
class Span:
    source: str
    target: str
    method: str
    issues: tuple


def candidate(source, target, method):
    target = restored(source,target)
    problem = reason(source,target)
    if not problem and language.recommendation(source) and not RECOMMENDATION.search(target):
        problem = "modality"
    return Span(source,target,method,(problem,) if problem else ())


def rank(item):
    critical = {"empty","literal","citation","acronym","operator","obligation","modality","period","unit","repeat","length"}
    weights = {"context":0,"hybrid":1,"model":2,"lexicon":3,"original":4}
    return (any(err in critical for err in item.issues),len(item.issues),weights[item.method])


def complete(segments):
    return "".join(segment.target for segment in segments)


def combine(context, pieces):
    """Alternative spans must cover the exact same bytes at both ends.

    A fragment assembled from isolated dictionary words can never be promoted by
    embedding it in an otherwise fluent sentence or partially passing a paragraph.
    """
    a=b=left=right=0
    while a<len(context) and b<len(pieces):
        i,j=a,b
        while True:
            if left<=right:
                left+=len(context[a].source)
                a+=1
            else:
                right+=len(pieces[b].source)
                b+=1
            if left==right:
                break
        first,second=context[i:a],pieces[j:b]
        if "".join(s.source for s in first)!="".join(s.source for s in second):
            raise ValueError("Incompatible language spans")
        if any(s.issues or not s.target for s in first) and all(
                not s.issues and s.target and s.method!="lexicon" for s in second):
            yield from second
        else:
            yield from first
    if a!=len(context) or b!=len(pieces):
        raise ValueError("Incomplete alignment")


class Aligner:
    def __init__(self, base, guided, contextual):
        self.base = base
        self.guided = guided
        self.contextual = contextual
        self.memo = {}

    def best(self, source):
        if source in self.memo:
            return self.memo[source]
        direct = candidate(source,self.base.get(source),"model")
        choice = direct
        if direct.issues:
            plan=list(guide(source))
            if "".join(s for s,_ in plan)!=source:
                raise ValueError("Invalid source partition")
            parts=[]
            missing=False
            for token,translation in plan:
                if translation is None:
                    translation = self.guided.get(token) or self.base.get(token)
                    if not translation:
                        translation=token
                        missing=True
                parts.append(translation)
            alternate=candidate(source,"".join(parts),"lexicon")
            if not missing:
                choice=min([direct,alternate],key=rank)
        if not choice.target.strip():
            choice=Span(source,source,"original",("empty",))
        self.memo[source]=choice
        return choice

    def assemble(self, text):
        pieces = [self.best(s) if inference else Span(s,s,"original",()) for s,inference in break_text(text)]
        context = [candidate(s,self.contextual.get(s),"context") if inference else Span(s,s,"original",())
                   for s,inference in language.sentences(text)]
        variants = []
        for plan,name in ((context,"context"),(pieces,"model"),(list(combine(context,pieces)),"hybrid")):
            if "".join(p.source for p in plan)!=text:
                raise ValueError("Lost material while assembling draft")
            if any(not p.target for p in plan):
                continue
            target=complete(plan)
            problem=reason(text,target)
            errors={e for p in plan for e in p.issues}
            if problem:
                errors.add(problem)
            if name=="model" and any(p.method=="lexicon" for p in plan):
                name="lexicon"
            if name=="hybrid" and {p.method for p in plan}.issubset({"model","original"}):
                name="model"
            variants.append(Span(text,target,name,tuple(sorted(errors))))
        return min(variants,key=rank)


def pending(base, guided):
    for source,target in base.items():
        if reason(source,restored(source,target)):
            for s,t in guide(source):
                if t is None and not base.get(s) and s not in guided:
                    yield s
