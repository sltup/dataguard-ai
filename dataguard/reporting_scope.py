"""Reporting regime is a dimension, independent of the issuing authority and of column codes."""
from collections import Counter
import re

RSBU="rsbu"
IFRS="ifrs_ru"
STANDARDS={RSBU:"РСБУ",IFRS:"МСФО · введено в РФ"}
RUSSIAN_FORMS=frozenset({"balance","profits","flow","links"})
COLUMNS=frozenset({"reporting_standard","accounting_standard","accounting_basis","reporting_basis",
                   "gaap","standard","стандарт","стандарт_отчетности","стандарт_учета","вид_стандарта"})
LABELS={
    "rsbu":RSBU,"рсбу":RSBU,"ras":RSBU,"russian gaap":RSBU,"ru gaap":RSBU,
    "ifrs":IFRS,"мсфо":IFRS,"ifrs_ru":IFRS,"ifrs (ru)":IFRS,"мсфо рф":IFRS,"мсфо (рф)":IFRS,
}
CHANGE="Изменилась привязка стандарта отчётности. Проверьте столбцы и подтвердите новую настройку."


def identify(value):
    """Only explicit labels. No fuzzy search, model calls, identifiers or guessed defaults."""
    if type(value) is str and len(value)<=48:
        return LABELS.get(re.sub(r"[ \t\r\n\f\u00a0\u202f]+"," ",value.lower()).strip(" "))


def requested(query):
    """Typos and aliases are search hints only. These must never select rows for accounting."""
    result=set()
    if re.search(r"(?<!\w)(?:р\s*с\s*б\s*у|rsbu|ras|russian\s+gaap|ru\s+gaap|"
                 r"ф\s*с\s*б\s*у|п\s*б\s*у|fsbu|pbu)(?![a-zа-яё])",query,re.I):
        result.add(RSBU)
    if re.search(r"(?<!\w)(?:м\s*(?:с\s*ф|ф\s*с)\s*о|msfo|ifrs|ias(?=\s*[-№]?\s*\d))(?![a-zа-яё])",query,re.I):
        result.add(IFRS)
    return result


_REFERENCE=re.compile(r"(?<!\w)(IAS|IFRS|Ф\s*С\s*Б\s*У|П\s*Б\s*У|FSBU|PBU|М\s*(?:С\s*Ф|Ф\s*С)\s*О|MSFO)"
                      r"\s*\)?\s*[№\-–]?\s*([0-9]{1,4})(?:\s*/\s*([0-9]{4}))?(?![0-9/])",re.I)
_FAMILY={"FSBU":"ФСБУ","PBU":"ПБУ","МФСО":"МСФО","MSFO":"МСФО"}
_CLAUSE=re.compile(r"(?<!\w)(?:пп?\.|пункт(?:а|е)?|para(?:graph)?\.?|§)\s*([0-9]{1,3}[a-z]?)\b",re.I)


def references(text):
    """Keep ambiguous МСФО 7 broad but never substitute IFRS 7 for IAS 7 (or vice versa)."""
    result=set()
    for family,number,year in _REFERENCE.findall(text):
        family="".join(family.upper().split())
        family=_FAMILY.get(family,family)
        for series in (("IAS","IFRS") if family=="МСФО" else (family,)):
            result.add((series,number,year))
    return result


def without_references(text):
    return _REFERENCE.sub(" ",text)


def matches_document(refs,title):
    return not refs or any((series,n,year) in refs or (series,n,"") in refs
                           for series,n,year in references(title))


def clauses(text):
    return {match.upper() for match in _CLAUSE.findall(text)}


def matches_clause(parts,clause):
    if not parts:
        return False
    for start,end in re.findall(r"([0-9]+[A-Z]?)(?:[–-]([0-9]+))?",clause.upper()):
        if start in parts or end and start.isdecimal() and any(
                v.isdecimal() and int(start)<=int(v)<=int(end) for v in parts):
            return True
    return False


def column(names):
    matches=[]
    for name in names:
        if not isinstance(name,str):
            continue
        # Flattened JSON and XML retain their parent path. A second marker is ambiguous.
        label=re.sub(r"[\s-]+","_",name.rsplit(".",1)[-1].strip().casefold().replace("ё","е"))
        if label in COLUMNS:
            matches.append(name)
        elif re.sub(r"_[0-9]+$","",label) in COLUMNS:
            raise ValueError(CHANGE)
    if len(matches)>1:
        raise ValueError(CHANGE)
    return matches[0] if matches else None


def compatible(rows,standard):
    """Single-report entry points cannot join a missing label to a labelled observation."""
    if not rows:
        return True
    key=column({name for row in rows for name in row})
    return key is None or all(identify(row.get(key))==standard for row in rows)


def resolve(form,standard):
    if form in RUSSIAN_FORMS and standard in (None,RSBU):
        return RSBU
    if form=="reporting" and standard in STANDARDS:
        return standard
    if form not in RUSSIAN_FORMS and form!="reporting" and standard is None:
        return None
    raise ValueError("Выберите стандарт, совместимый с формой и видом проверки.")


def survey(values):
    return summary(Counter(identify(v) or "unknown" for v in values))


def summary(counts):
    options=[key for key in STANDARDS if counts[key]]
    return dict(counts={key:counts[key] for key in (*STANDARDS,"unknown")},
                suggested=options,mixed=len(options)>1)


def expression(field):
    """Parameterized DuckDB projection equivalent to identify(). Only the known header is quoted."""
    from .excel_source import quoted
    value=f"CAST({quoted(field)} AS VARCHAR)"
    whitespace="[ \t\r\n\f\u00a0\u202f]+"
    label=f"trim(regexp_replace(lower({value}), ?, ' ', 'g'))"
    return (f"CASE WHEN length({value})<=48 THEN coalesce(map(?,?)[{label}], 'unknown') "
            "ELSE 'unknown' END",[list(LABELS),list(LABELS.values()),whitespace])
