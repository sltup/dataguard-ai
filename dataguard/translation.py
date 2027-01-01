"""Offline Russian ⇄ English retrieval aids. Never send text, fetch weights or execute a model package."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile
from threading import BoundedSemaphore, Lock
import zipfile


ROOT = Path("var/translation")
PACKAGES = {
    "ru_en": (156239112, "e9ba8bf722d10a4a4c39f74289d5938fd47eac08dbe4ed0afd22d89445a5c3ac"),
    "en_ru": (195746693, "591d743ae103752b88ffc38785c50421320f4eff93c8967e0d3d2e14d4e27811"),
}
FILES = ("sentencepiece.model", "model/config.json", "model/shared_vocabulary.json", "model/model.bin")
VERSION = "argos-1.9-r2"
_LOCK = Lock()
_SLOTS = BoundedSemaphore(2)


def package_path(root, direction):
    if direction not in PACKAGES:
        raise ValueError("Unsupported translation direction")
    return root / ("translate-" + direction + "-1_9.argosmodel")


def install(root, direction):
    """Explicit administrator command only. The runtime has no download fallback."""
    import httpx
    path = package_path(root, direction)
    size, digest = PACKAGES[direction]
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.is_file() and not path.is_symlink() and path.stat().st_size==size:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest()==digest:
                return path
    checksum = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=root) as work:
        tmp = Path(work)/path.name
        with httpx.stream("GET", "https://argos-net.com/v1/"+path.name, follow_redirects=False,
                          trust_env=False, timeout=70) as response, tmp.open("xb") as out:
            if response.status_code != 200:
                raise ValueError("Translation package unavailable")
            for block in response.iter_bytes(65536):
                if out.tell()+len(block)>size:
                    raise ValueError("Oversized translation package")
                out.write(block)
                checksum.update(block)
            if out.tell()!=size or checksum.hexdigest()!=digest:
                raise ValueError("Invalid translation package")
        os.chmod(tmp,0o600)
        os.replace(tmp,path)
    return path


class Runtime:
    """Open four assets from an exact archive in memory. In particular never load Stanza pickles."""
    def __init__(self, root, direction):
        path = package_path(root, direction)
        size, digest = PACKAGES[direction]
        if not path.is_file() or path.is_symlink() or path.stat().st_size != size:
            raise ValueError("Missing or changed language package")
        with path.open("rb") as file:
            data = file.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Unverified language package")
        import ctranslate2
        import sentencepiece
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts = {name.split("/")[-1]: archive.read(path.stem + "/" + name) for name in FILES}
        del data
        self.codec = sentencepiece.SentencePieceProcessor(model_proto=parts.pop("sentencepiece.model"))
        supported = ctranslate2.get_supported_compute_types("cpu")
        self.engine = ctranslate2.Translator(
            direction, files=parts, device="cpu", compute_type="int8" if "int8" in supported else "float32",
            inter_threads=1, intra_threads=1, max_queued_batches=2,
        )

    def __call__(self, texts):
        tokens = self.codec.encode(texts, out_type=str, num_threads=1)
        if any(len(row) > 510 for row in tokens):
            raise ValueError("Too many pieces")
        # A decoder loop on a two-word column heading should not keep 100 unrelated
        # cells busy for 512 steps. Bucket similar lengths without reordering callers.
        buckets = {}
        output = [""] * len(tokens)
        for i,row in enumerate(tokens):
            limit = next(k for k in (36,96,224,512) if k>=min(512,2*len(row)+12))
            if row:
                buckets.setdefault(limit,[]).append(i)
        for limit,ids in buckets.items():
            outputs = self.engine.translate_batch(
                [tokens[i] for i in ids], beam_size=1, max_batch_size=640, batch_type="tokens",
                max_input_length=0, max_decoding_length=limit, disable_unk=True,
            )
            for i,item in zip(ids,outputs,strict=True):
                prediction = item.hypotheses[0]
                if len(prediction)<limit:
                    output[i] = self.codec.decode(prediction)
        return output


@lru_cache(maxsize=2)
def _load(root, key, fingerprint):
    return Runtime(root, key)


def runtime(direction):
    path = package_path(ROOT, direction)
    info = path.lstat()
    with _LOCK:
        return _load(ROOT, direction, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


# Exact strings are stronger than parsed values here. Do not repair a translated number by guessing.
_BASEL_CITATION = (
    r"(?<!\w)(?:SCO|CAP|RBC|CRE|MAR|OPE|LEV|LCR|NSF|LEX|MGN|SRP|DIS|BCP)"
    r"[ \t]*[0-9]{2}(?:\.(?:TABLE\.|H)?[0-9]+)*(?:\([0-9]+\))*(?!\w)"
    r"|(?<!\w)[A-Z]{2,5}[0-9]{1,2}(?:[ \t]*:[ \t]*|[ \t]+)[0-9]{1,3}[a-z]?/[a-z]\b"
)
_ANCHOR = re.compile(_BASEL_CITATION,re.I)


def same_anchors(original,copy):
    return _ANCHOR.findall(original)==_ANCHOR.findall(copy)


_LITERAL = re.compile(
    _BASEL_CITATION + r"|(?<!\w)(?:ФСБУ|ПБУ|FSBU|PBU|IAS|IFRS|LCR|NSFR|CET|Н|H|N(?=\d)|LEX|LEV|CAP|RBC)"
    r"[\s.]*\d+(?:[.,/]\d+)*"
    r"|(?<!\d)(?:\d[ \t\u00a0\u202f]{0,2}){2,6}[-–—‑][ \t]*(?:ФЗ|МР|ОР|И|У|П|P|I|U)"
    # The hyphen in "end-2026" connects a year to its qualifier. A standalone minus is a sign.
    r"|[<>≥≤]=?|(?!(?<=\bend)-(?=(?:19|20)\d{2}\b))[+\-−]?\d+(?:[.,:/‑-]\d+)*(?:[ \u00a0\u202f]\d{3})*(?:[ \u00a0]?%)?|[%₽$€]",
    re.I,
)
_CYR = re.compile("[а-яё]", re.I)
_LAT = re.compile("[a-z]", re.I)
_RU = (
    ("exception", r"если иное не|если не установлено иное|за исключением|кроме"),
    ("shorter", r"более коротк\w*"),
    ("<=", r"до (?=(?:\d+|одн\w*|двух|тр[её]х|четыр[её]х|пяти|шести|семи|восьми|девяти|десяти|двенадцати) (?:рабочих |календарных )?(?:месяц\w*|дн\w*|лет|год\w*))"),
    (">=", r"неснижаем\w*|минимальн\w+"),
    ("<=", r"максимальн\w+"),
    (">=",r"не (?:менее|меньше|ниже)|как минимум|по крайней мере|минимум(?:а|у|е|ом)?|не должен быть ниже|(?:равен|равн[аоы]) или выше"),
    ("<=",r"не (?:более|больше|выше)|не (?:долж\w+ )?превыш\w*|максимум(?:а|у|е|ом)?"),
    ("larger_of",r"бо[́]?льш(?:ая|ей|ую|ее|его|ему|им) из"),
    ("smaller_of",r"меньш(?:ая|ей|ую|ее|его|ему|им) из"),
    ("higher",r"более высок\w*(?!\w| чем)"), ("lower",r"более низк\w*(?!\w| чем)"),
    ("wider",r"более широк\w*(?!\w| чем)"), ("longer",r"более (?:длительн|долг)\w*(?!\w| чем)"),
    (">",r"более|больше|выше|превышает"), ("<",r"менее|меньше|ниже"),
    ("-",r"не|нет|ни|без|нельзя|запрещ\w+|отсутств\w+|недоступн\w*"),
    ("1k",r"тыс|тысяч\w*"), ("1m",r"млн|миллион\w*"), ("1b",r"млрд|миллиард\w*"),
)
_EN = (
    ("exception",r"unless(?: otherwise)?|except(?: for)?|excluding|with the exception of"),
    ("shorter",r"shorter"),
    (">=",r"(?:not|no) (?:less|lower|fewer) than|(?:greater|higher) than or equal to|equal to or (?:above|greater than|higher than)|at least|minimum|not below"),
    ("<=",r"(?:not|no) (?:more|greater|higher) than|(?:less|lower) than or equal to|at most|up to|maximum|not exceed\w*|not above"),
    (">",r"more than|above|higher than|greater than|exceeds"), ("<",r"less than|fewer than|lower than|below"),
    ("larger_of",r"(?:higher|larger|greater) of"), ("smaller_of",r"(?:lower|smaller|lesser) of"),
    ("-",r"no longer(?! than)|non[-‐‑] ?risk[-‐‑]based"),
    ("higher",r"higher"), ("lower",r"lower"), ("wider",r"wider|broader"), ("longer",r"longer"),
    ("-",r"not|no|never|cannot|without|neither|prohibited|forbidden|absen\w*|lack\w*"),
    ("1k",r"thousands?"), ("1m",r"millions?"), ("1b",r"billions?|bn"),
)


def _operators(text, rules):
    result = []
    text = " ".join(text.lower().split())
    if rules is _EN:
        text = re.sub(r"\bno\.\s*(?=\d)", " ",text)
        text = re.sub(r"(?<=\d)bn\b", " bn",text)
    for name, expression in rules:
        def remember(match):
            result.append((match.start(),name))
            return " " * len(match.group())
        text = re.sub(r"\b(?:" + expression + r")\b", remember, text)
    return [name for _,name in sorted(result)]


_CONDITIONS = (
    (r"рубл\w*|руб|rub",r"rubles?|roubles?|rub"),
    (r"доллар\w*|usd",r"dollars?|usd"),
    (r"евро|eur",r"euros?|eur"),
    (r"рабоч\w+ (?:дн\w*|день)",r"(?:working|business) days?"),
    (r"календарн\w+ (?:дн\w*|день)",r"calendar days?"),
    (r"долж(?:ен|на|но|ны)|обязан(?:а|ы|о)?",r"shall|must|(?:(?:is|are)(?: also)?|(?:will|would)(?: also)? be) required to"),
)
_PERIODS = (
    ("два|две|двух","two"),("три|тр[её]х","three"),("четыре|четыр[её]х","four"),
    ("пять|пяти","five"),("шесть|шести","six"),("семь|семи","seven"),
    ("восемь|восьми","eight"),("девять|девяти","nine"),("десять|десяти","ten"),
    ("двенадцать|двенадцати","twelve"),
)
_COUNTS = [(re.compile(r"\b(?:"+ru+r")\b",re.I),re.compile(r"\b(?:"+en+r")\b",re.I))
           for ru,en in _CONDITIONS+tuple(
               (r"(?:"+ru+r") (?:рабочих |календарных )?(?:месяц\w*|дн\w*|лет|год\w*)",
                en+r" (?:working |business |calendar )?(?:months?|days?|years?)")
               for ru,en in _PERIODS)]


def _literal_key(value):
    value = value.upper().translate(str.maketrans("ИПУН","IPUH")).replace(" ","")
    # A three-place decimal can also be a thousands separator. Do not equate them.
    return re.sub(r",(?=\d{1,2}%?$)",".",value)


def _original_spelling(part,body):
    literals = _LITERAL.findall(part)
    if list(map(_literal_key,literals)) != list(map(_literal_key,_LITERAL.findall(body))):
        return None
    originals = iter(literals)
    return _LITERAL.sub(lambda _:next(originals),body)


def _repetitive(text):
    tokens = re.findall(r"\w+",text.casefold())
    return any(tokens[i:i+5*n]==tokens[i:i+n]*5
               for n in range(1,min(9,len(tokens)//5+1)) for i in range(len(tokens)-5*n+1))


def rejection(source, translated, direction):
    """Return one bounded reason for a rejected pair. Never expose the text in diagnostics."""
    if not isinstance(translated,str) or not translated.strip():
        return "empty"
    if len(translated)>4*len(source)+40 or len(translated)*5<len(source) or "\x00" in translated:
        return "length"
    if _LITERAL.findall(source)!=_LITERAL.findall(translated):
        return "literal"
    ru, en = (source, translated) if direction == "ru_en" else (translated, source)
    target, other = (_LAT, _CYR) if direction == "ru_en" else (_CYR, _LAT)
    clean = _LITERAL.sub("", translated)
    if not target.search(clean) or len(other.findall(clean)) > len(target.findall(clean)):
        return "language"
    if _repetitive(translated) and not _repetitive(source):
        return "repeat"
    if _operators(ru, _RU) != _operators(en, _EN):
        return "operator"
    for i,(a,b) in enumerate(_COUNTS):
        if len(a.findall(ru))!=len(b.findall(en)):
            return "unit" if i<3 else "obligation" if i==5 else "period"
    return None


def consistent(source, translated, direction):
    """Conservative checks for obvious drift. Passing them never proves equivalence."""
    return rejection(source,translated,direction) is None


def _chunks(text):
    """Prefer natural sentence boundaries. Never pass a substring cut off at a token limit."""
    while len(text) > 480:
        positions = [m.end() for m in re.finditer(r"[.?!;]\s+", text[:480])]
        end = positions[-1] if positions else text.rfind(" ", 0, 480)
        if end < 1:
            raise ValueError("Oversized unsplittable token")
        yield text[:end].strip()
        text = text[end:].lstrip()
    if text:
        yield text


def _literal_plan(original, direction):
    """Keep the original literals and positions. Only text between them may be translated."""
    if len(_LITERAL.findall(original))>24:
        return None
    marker = _CYR if direction == "ru_en" else _LAT
    parts, spans = [], []
    def add(piece):
        if marker.search(piece):
            spans.append(piece.strip())
            parts.append(len(spans)-1)
        elif piece.strip():
            parts.append(piece.strip())
    pos = 0
    for hit in _LITERAL.finditer(original):
        add(original[pos:hit.start()])
        parts.append(hit.group())
        pos = hit.end()
    add(original[pos:])
    if not 1 <= len(spans) <= 24:
        return None
    return parts,spans


def _repair_literals(parts, answers, translate, direction):
    """Batch shared spans within one request. A failed span invalidates only its own rows."""
    outputs=list(answers)
    plans={}
    for i,(part,answer) in enumerate(zip(parts,answers,strict=True)):
        if not isinstance(answer,str) or not answer.strip() or _LITERAL.findall(part)==_LITERAL.findall(answer):
            continue
        outputs[i]=_original_spelling(part,answer)
        if outputs[i] is None and (plan:=_literal_plan(part,direction)):
            plans[i]=plan
    unique=list(dict.fromkeys(span for _,spans in plans.values() for span in spans))
    translations={}
    for start in range(0,len(unique),256):
        names=unique[start:start+256]
        values=translate(names)
        if len(values)==len(names):
            for name,value in zip(names,values,strict=True):
                # Whole-sentence counts cannot detect negation moved across a threshold.
                if consistent(name,value,direction):
                    translations[name]=value.strip()
    for i,(pieces,spans) in plans.items():
        if all(span in translations for span in spans):
            outputs[i]=" ".join(translations[spans[p]] if isinstance(p,int) else p for p in pieces)
    return outputs


def enabled():
    return os.environ.get("DATAGUARD_TRANSLATION","local") == "local"


def translate_many(texts, direction, *, translator=None):
    """Bounded, ordered batch. A failed result is None. Inputs never enter caches, errors or logs."""
    if (direction not in PACKAGES or not isinstance(texts, (list, tuple)) or len(texts)>256
            or any(not isinstance(t,str) or len(t)>8192 for t in texts) or sum(map(len,texts))>131072):
        raise ValueError("Invalid translation batch")
    missing = [None]*len(texts)
    if not texts or not enabled() or not _SLOTS.acquire(blocking=False):
        return missing
    try:
        translator = translator or runtime(direction)
        parts, indexes = [], []
        for raw in texts:
            start = len(parts)
            try:
                split = list(_chunks(raw.strip()))
            except ValueError:
                split = []
            parts.extend(split)
            indexes.append((start,len(parts)))
        if not parts:
            return missing
        answers = translator(parts)
        if len(answers) != len(parts):
            return missing
        answers = _repair_literals(parts,answers,translator,direction)
        result = []
        for raw,(start,end) in zip(texts,indexes):
            output = []
            for part,body in zip(parts[start:end],answers[start:end]):
                if not isinstance(body,str) or not body.strip():
                    break
                if not consistent(part,body,direction):
                    break
                output.append(body.strip())
            text = " ".join(output)
            result.append(text if len(output)==end-start and consistent(raw,text,direction) else None)
        return result
    except (ValueError,TypeError,KeyError,IndexError,RuntimeError,ImportError,OSError,zipfile.BadZipFile):
        return missing
    finally:
        _SLOTS.release()


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install",action="store_true",required=True,
                        help="Download and verify the two public language packages")
    parser.parse_args()
    for key in PACKAGES:
        print(install(ROOT,key).name, "verified")
