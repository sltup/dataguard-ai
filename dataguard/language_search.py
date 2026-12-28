"""Bilingual search expansions are for recall only. Do not feed translated tokens into a rule parser."""
import re

from . import translation

_CODES={"fsbu":"ФСБУ","pbu":"ПБУ","kvr":"КВР","kosgu":"КОСГУ","obas":"ОБАС"}
_SUFFIX={"i":"И","p":"П","u":"У","fz":"ФЗ","mr":"МР","or":"ОР"}


def canonical(query):
    """Only explicit labels and code spelling. Never infer a number, term, scope or date."""
    query=re.sub(r"(?<!\w)(fsbu|pbu|kvr|kosgu|obas)(?=$|[\W\d])",
                 lambda m:_CODES[m[1].lower()],query,flags=re.I|re.ASCII)
    query=re.sub(r"(?<=\d)([ \t\u00a0]{0,8}[-‐‑–—−][ \t\u00a0]{0,8})(fz|mr|or|i|p|u)(?![a-zA-Z0-9])",
                 lambda m:m[1]+_SUFFIX[m[2].lower()],query,flags=re.I|re.ASCII)
    return re.sub(r"\b(?:clause|paragraph|para\.?)\s+(?=\d)","п. ",query,flags=re.I)


# Financial terminology is often ambiguous in a general-purpose machine translation model.
# Map useful variants in both directions. Limit expansions to the additional lexical query.
LEXICON=(
    ("cash and cash equivalents","денежные средства эквиваленты"),
    ("cash equivalents","денежные эквиваленты"),
    ("cash flow","денежные потоки движение денежных средств"),
    ("capital adequacy","достаточность капитала"),
    ("liquidity coverage","покрытия ликвидности"),
    ("net stable funding","стабильного фондирования"),
    ("short term liquidity","краткосрочная ликвидность"),
    ("current liquidity","текущая ликвидность"),
    ("instant liquidity","мгновенная ликвидность"),
    ("large exposures","крупные кредитные риски"),
    ("credit risk","кредитный риск"),("market risk","рыночный риск"),
    ("operational risk","операционный риск"),("interest rate","процентная ставка"),
    ("payment order","платежное поручение"),
    ("borrower","заемщик"),("lending","кредитование"),("loan","ссуда"),
    ("fixed assets","основные средства"),("depreciation","амортизация"),
    ("net realisable value","чистая стоимость продажи"),("impairment","обесценение"),
    ("inventory","запасы"),("inventories","запасы"),("leases","аренда"),
    ("financial statements","бухгалтерская отчетность"),
    ("balance sheet","бухгалтерский баланс"),("income statement","финансовых результатах"),
    ("gross profit","валовая прибыль"),("cost of sales","себестоимость продаж"),
    ("revenue","выручка"),("profit tax","налог прибыль"),("value added tax","ндс"),
    ("vat","ндс"),("tax deductions","налоговые вычеты"),("tax refund","возмещение налога"),
    ("budget","бюджет"),("expenditure","расходы"),("accounting policy","учетная политика"),
    ("financial investments","финансовые вложения"),("retained earnings","нераспределенная прибыль"),
    ("reporting date","отчетная дата"),("foreign currency","иностранной валюте"),
)


def equivalent(text, direction):
    clean=" "+" ".join(re.findall(r"[a-zа-я]+",text.casefold().replace("ё","е")))+" "
    terms=[]
    for en,ru in LEXICON:
        a,b=(en,ru) if direction=="en_ru" else (ru,en)
        if " "+a+" " in clean:
            terms+=b.split()
    return list(dict.fromkeys(terms))


def direction(text):
    en=len(re.findall(r"[a-zA-Z]",text))
    ru=len(re.findall(r"[а-яёА-ЯЁ]",text))
    return "en_ru" if en>ru else "ru_en"


def field_names(query):
    """Keep identifier spelling and acronym boundaries intact in technical searches."""
    identifiers = re.findall(r"(?<!\w)[a-zA-Z][a-zA-Z0-9]{3,47}(?!\w)",query)
    return list(dict.fromkeys(t.lower() for t in identifiers if re.search("[a-z][A-Z]",t)))[:4]


def expansion(query,authority=None):
    """Offer alphabetic search terms only. Keep the primary query and filters separately."""
    from .property_search import CODE,words
    from .minfin_subjects import requested
    key=direction(query)
    if requested(query) or not re.search("[а-яёa-z]{3}",query,re.I):
        return []
    if CODE.search(query):
        remainder=re.sub(r"\b(?:и|или|с|vs|and|or|versus)\b"," ",CODE.sub(" ",query),flags=re.I)
        if not re.search("[а-яёa-z]",remainder,re.I):
            return []
    terms=equivalent(query,key)
    # The Russian collection is already in its source language. Only the Basel branch needs
    # English expansion for Russian requests. Do not run neural inference on every keystroke.
    use_model=key=="en_ru" or authority=="basel" or re.search(r"\b(?:basel|базел\w*)\b",query,re.I)
    if use_model and not terms and len(query)<=700 and not field_names(query):
        translated=translation.translate_many([query],key)[0]
        if translated:
            terms=words(translated)
    pattern=r"[а-яё]{3,48}" if key=="en_ru" else r"[a-z]{3,48}"
    return list(dict.fromkeys(w for w in terms if re.fullmatch(pattern,w)))[:7]


def alternate_question(question):
    """For the in-process lexical index only. Do not store translated questions or change project keys."""
    if (len(question)>700 or not re.search(r"[а-яёa-z]{3}",question,re.I)
            or re.search(r"[@«»“”\x00]|[0-9]{5,}|(?:secret|token|password|парол|секрет|токен|api.key)",question,re.I)):
        return None
    key=direction(question)
    terms=equivalent(question,key)
    if terms:
        return " ".join(terms)
    # A short, deterministic bilingual projection avoids a cold model load for common topics.
    from .agent_provider import TOPICS,topics
    subject=topics(question)
    if subject:
        return " ".join(TOPICS[t].split()[0] if key=="en_ru" else t for t in subject)
    # Avoid neural expansion for identifiers and acronyms.
    if not re.fullmatch(r"[a-zA-Zа-яёА-ЯЁ ?!.-]*",question) or len(question)<4:
        return None
    return translation.translate_many([question],key)[0]
