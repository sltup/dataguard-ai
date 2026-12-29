"""Read-only, owner-scoped assembly of complete and partial financial disclosures.

Keep an ephemeral, indexed collection of cells. Do not join raw detail tables:
a repeated fact can only reduce the evidence available to a calculation.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date,datetime,timezone
from decimal import localcontext
import json
import re
import sqlite3

from . import finance_controls as finance, reporting_scope as scope, reporting_rules as reporting
from . import statement_links as links, statement_monitor as statements
from .properties import BALANCE_ROLES,REPORT_TOTALS,finance_case
from .reporting_examples import LABELS

MAX_SOURCES=8
MAX_FIELDS=8192
MAX_CELLS=2_000_000
MAX_ROWS=200_000
MAX_VIEW_CELLS=24000
MAX_VIEW_BYTES=1024*1024
WINDOWS={"valid_from","valid_to","recorded_at","superseded_at"}
DIMENSIONS=("entity_id","unit","currency","scope","perimeter","activity","version","report_id","period_start",
            "column","item_id","measurement","loss_bucket","branch_id","department_id","project_id")
FLAGS={"imputed","simplified","filed","totals_adjustment"}
CONTEXT=set(DIMENSIONS)|FLAGS|WINDOWS|{"date","form"}
CODE=re.compile(r"(?:r|line_)?([0-9]{4})\Z")
CALC_FIELDS={field for r in reporting.RULES.values() for field in r.fields if field not in CONTEXT}
LABELS_RU={"r2110":"Выручка","r2120":"Себестоимость продаж","r2210":"Коммерческие расходы",
    "r2220":"Управленческие расходы","r2310":"Доходы от участия","r2320":"Проценты к получению",
    "r2330":"Проценты к уплате","r2340":"Прочие доходы","r2350":"Прочие расходы",
    "r1210":"Запасы","r1230":"Дебиторская задолженность","r1520":"Кредиторская задолженность",
    "r1250":"Деньги и эквиваленты","r4450":"Деньги на начало периода","r4490":"Курсовой эффект",
    "r3300":"Капитал на конец периода","r3311":"Финансовый результат в изменениях капитала",
    **{"r"+k:v[1] for k,v in REPORT_TOTALS.items()}}
BANDS=("within","rounding","different","missing","review")


@dataclass(frozen=True)
class Sheet:
    columns:list
    rows:object
    aliases:dict


def workbook_rows(profile,table,headers):
    """Close each DuckDB cursor before opening the next one, including on early rejection."""
    from .excel_source import quoted
    with finance._sandbox(profile,table) as (db,fields):
        if fields!=headers:
            raise ValueError("Состав листа изменился. Откройте его заново.")
        cursor=db.execute(f"SELECT * FROM {quoted(table)} LIMIT {MAX_ROWS+1}")
        chunk=max(1,4096//len(fields))
        while rows:=cursor.fetchmany(chunk):
            yield from rows


def canonical(label):
    key=label.lower()
    code=CODE.fullmatch(key)
    if code:
        return "r"+code[1]
    if key in BALANCE_ROLES:
        return "r"+BALANCE_ROLES[key]
    return key if key in CALC_FIELDS else None


def allowed_fields():
    fields={k:LABELS_RU.get(k,LABELS.get(k,k)) for k in sorted(CALC_FIELDS|set(LABELS_RU)|(CONTEXT-FLAGS))}
    fields.update(code="Код строки",amount="Сумма по строке",valid_from="Период с",valid_to="Период до",
                  recorded_at="Версия известна с",superseded_at="Версия замещена в",form="Код формы",
                  scope="Область отчёта",report_id="Идентификатор отчёта",column="Графа",activity="Вид деятельности",
                  project_id="Идентификатор проекта",department_id="Подразделение",branch_id="Филиал")
    return fields


def _scalar(value):
    if value is None or isinstance(value,(bool,list,tuple,dict)):
        return None
    text=str(value).strip()
    return text if 0<len(text)<=200 else None


def _instant(value):
    try:
        stamp=datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (ValueError,TypeError,OverflowError):
        raise ValueError("Укажите момент с часовым поясом.") from None


def _calendar(value):
    point=date.fromisoformat(str(value))
    if point.isoformat()!=str(value):
        raise ValueError
    return point


def _window(row,stamp,as_of):
    inside=True
    for left,right,parse,point in (("valid_from","valid_to",_calendar,stamp),
                                   ("recorded_at","superseded_at",_instant,as_of)):
        if left not in row and right not in row:
            continue
        if left not in row or right not in row:
            raise ValueError
        start=parse(row[left])
        end=parse(row[right]) if row[right] not in ("",None) else None
        if end is not None and end<=start:
            raise ValueError
        inside=inside and start<=point and (end is None or point<end)
    return inside


def _equivalent(left,right):
    if left==right:
        return 1
    value=finance.amount(left)
    return int(value is not None and value==finance.amount(right))


def _scope(row,source,ordinal):
    dims={k:_scalar(row[k]) for k in DIMENSIONS if k in row}
    dims.setdefault("currency","RUB")
    dates=dims.get("period_start")
    bad=(any(x is None for x in dims.values()) or not re.fullmatch("[A-Z]{3}",dims.get("currency") or "")
         or "unit" in dims and dims["unit"] not in {"units","rubles","thousands","millions"}
         or dims.get("unit")=="rubles" and dims.get("currency")!="RUB"
         or dates and dates!=str(row["date"])[:4]+"-01-01"
         or "column" in dims and dims["column"] not in ("total","итого")
         or any(str(row[k]).strip().lower() not in (("1","1.0","true") if k=="filed" else ("0","0.0","false"))
                for k in FLAGS if k in row))
    # Missing entity IDs never identify one another. A missing unit forbids joining separate datasets.
    fragment=(source,ordinal) if bad or not dims.get("entity_id") else (source,) if not dims.get("unit") else ()
    identity={**dims}
    if dates and not bad:
        identity["period_start"]="annual"
    key=json.dumps([identity,fragment],separators=(",",":"),ensure_ascii=False)
    return key,dims,bool(bad)


def _mapping(columns,aliases,ordinal):
    if (not columns or any(type(k) is not str or not k or len(k)>256 for k in columns)
            or len({k.lower() for k in columns})!=len(columns)):
        raise ValueError("Нужны уникальные заголовки.")
    if not isinstance(aliases,dict) or not set(aliases)<=set(columns):
        raise ValueError("Проверьте привязку столбцов.")
    marker=scope.column(columns)
    keys=[]
    for col in columns:
        key=aliases.get(col,col.lower())
        if col in aliases:
            if (not isinstance(key,str) or not (key in CONTEXT- FLAGS or key in ("code","amount") or canonical(key)==key)
                    or col==marker or col.lower() in CONTEXT|{"amount","code"}):
                raise ValueError("Проверьте привязку показателя или измерения.")
        keys.append(key)
    if len(set(keys))!=len(keys):
        raise ValueError("Две колонки назначены одному полю.")
    marks=marker.lower() if marker else None
    long="code" in keys and "amount" in keys
    context=CONTEXT|{marks}
    direct={}
    for col,key in zip(columns,keys,strict=True):
        if key in context or long and key in ("amount","code"):
            continue
        direct[key]=canonical(key) or f"s{ordinal}:{col}"
    if aliases and len(set(direct.values()))!=len(direct):
        raise ValueError("Проверьте дублирующие привязки.")
    return keys,marks,long,direct


def _seen_metric(key):
    return dict(key=key,label=LABELS_RU.get(key,LABELS.get(key,key.split(":",1)[-1])),
                sources=set(),numeric=0,empty=0,other=0,duplicates=0,conflicts=0,
                calculated_by=[],used_by=[],related=[])


class Cells:
    """No client values on disk, in summaries, or in inference requests."""
    def __init__(self,db,standard,day,as_of):
        self.db=db
        self.as_of=as_of
        db.create_function("equivalent",2,_equivalent,deterministic=True)
        self.standard=standard
        self.day=day
        self.prev=str(int(day[:4])-1)+"-12-31" if day.endswith("-12-31") else None
        self.rows=self.cells=0
        self.metrics={}
        self.ids={}
        self.keys=[]
        self.sources=[]
        self.coordinates={}
        self.groups={}
        db.executescript("""
            PRAGMA temp_store=MEMORY;
            CREATE TABLE facts (
                grain INTEGER, prior INTEGER, metric INTEGER, raw TEXT, source INTEGER,
                copies INTEGER DEFAULT 1, conflict INTEGER DEFAULT 0, PRIMARY KEY(grain,prior,metric)
            ) WITHOUT ROWID;
        """)

    def register(self,key,source):
        if key not in self.ids:
            if len(self.keys)>=MAX_FIELDS:
                raise ValueError("Слишком много различных показателей для одного представления.")
            self.ids[key]=len(self.keys)
            self.keys.append(key)
            self.metrics[key]=_seen_metric(key)
        self.metrics[key]["sources"].add(source)
        return self.ids[key]

    def add(self,source,sheet):
        keys,mark,long,direct=_mapping(sheet.columns,sheet.aliases,source)
        summary=dict(index=source,columns=len(keys),rows=0,prior=0,other_standard=0,unknown_standard=0,other_window=0,
                     other_date=0,invalid=0,layout="long" if long else "wide",marked=bool(mark))
        self.sources.append(summary)
        for key in direct.values():
            self.register(key,source)
        batch=[]
        def flush():
            self.db.executemany("""INSERT INTO facts(grain,prior,metric,raw,source) VALUES(?,?,?,?,?)
                ON CONFLICT(grain,prior,metric) DO UPDATE SET copies=copies+1,
                  conflict=conflict OR NOT equivalent(facts.raw,excluded.raw)""",batch)
            batch.clear()
        for ordinal,values in enumerate(sheet.rows):
            self.cells+=len(keys)
            self.rows+=1
            if self.rows>MAX_ROWS or self.cells>MAX_CELLS:
                raise ValueError("Превышен объём объединения. Выберите более узкий срез.")
            row=dict(zip(keys,values,strict=True))
            if mark:
                selected=scope.identify(row[mark])
                if selected!=self.standard:
                    summary["unknown_standard" if not selected else "other_standard"]+=1
                    continue
            stamp=str(row.get("date",""))
            if stamp!=self.day and stamp!=self.prev:
                try:
                    valid=date.fromisoformat(stamp).isoformat()==stamp
                except ValueError:
                    valid=False
                summary["other_date" if valid else "invalid"]+=1
                continue
            prior=int(stamp!=self.day)
            if WINDOWS.intersection(row):
                try:
                    if not _window(row,_calendar(stamp),self.as_of):
                        summary["other_window"]+=1
                        continue
                except ValueError:
                    summary["invalid"]+=1
                    continue
            pairs=[(k,row[col]) for col,k in direct.items()]
            if long:
                code=_scalar(row.get("code"))
                if not code:
                    summary["invalid"]+=1
                    continue
                pairs.append((canonical(code) or f"s{source}:{code}",row["amount"]))
            identity,dims,unsafe=_scope(row,source,ordinal)
            if self.standard==scope.RSBU and dims.get("perimeter","separate")!="separate":
                unsafe=True
            if "form" in row and any(k.startswith("r") and k[1:2] in statements.FORMS and
                    statements.FORMS[k[1]]!=row["form"] for k,_ in pairs if CODE.fullmatch(k)):
                unsafe=True
            summary["prior" if prior else "rows"]+=1
            grain=self.coordinates.setdefault(identity,len(self.coordinates))
            if grain not in self.groups:
                self.groups[grain]=dict(dims=dims,blocked=False,prior_blocked=False,current=set(),previous=set())
            meta=self.groups[grain]
            if not prior:
                meta["dims"]=dims
            meta["previous" if prior else "current"].add(source)
            if unsafe:
                meta["prior_blocked" if prior else "blocked"]=True
            for key,raw in pairs:
                idx=self.register(key,source)
                value=None if raw is None or not str(raw).strip() else str(raw)
                if value is not None and len(value)>65536:
                    raise ValueError("Слишком длинное значение для представления.")
                if not prior:
                    band="empty" if value is None else "numeric" if finance.amount(value) is not None else "other"
                    self.metrics[key][band]+=1
                batch.append((grain,prior,idx,value,source))
                if len(batch)>=4096:
                    flush()
        flush()

    def observations(self):
        for grain,meta in self.groups.items():
            if not meta["current"]:
                continue
            current,before={},{}
            duplicates,old_duplicates=set(),set()
            origins,old_origins={},{}
            for prior,idx,raw,source,copies,conflict in self.db.execute(
                    "SELECT prior,metric,raw,source,copies,conflict FROM facts WHERE grain=?",(grain,)):
                key=self.keys[idx]
                if copies>1:
                    (old_duplicates if prior else duplicates).add(key)
                    if not prior:
                        self.metrics[key]["duplicates"]+=1
                        self.metrics[key]["conflicts"]+=int(conflict)
                (before if prior else current)[key]=raw if copies==1 else None
                (old_origins if prior else origins)[key]=source
            yield meta,current,before,duplicates,old_duplicates,origins,old_origins


def _recipes(standard,day,org,available):
    rows=[]
    def add(key,kind,title,target,inputs,source,*,prior=False,operation=None):
        keys=[target,*inputs]
        if not any(k in available for k in keys):
            return
        rows.append(dict(key=key,kind=kind,title=title,target=target,inputs=inputs,source=source,
                         input_day=str(int(day[:4])-1)+"-12-31" if prior else day,
                         absent=[k for k in keys if k not in available],operation=operation,
                         **dict.fromkeys(BANDS,0)))
    if standard==scope.RSBU and day in reporting.DAYS and org=="commercial":
        for form in ("balance","profits","flow"):
            for target,op,terms in finance.formulas(form):
                key=form+":"+("identity" if op=="equal" else target)
                case=finance_case(form,target,op,terms)
                add(key,"comparison" if op=="equal" else "calculation",case["property"]["title"],
                    "r"+target,["r"+k for k in terms],finance.DOCUMENTS["fsbu"]["url"],operation=op)
    if standard==scope.RSBU and day.endswith("-12-31") and 2020<=int(day[:4])<=2026:
        for key,link in links.for_year(int(day[:4])).items():
            if (statements.organization(key)!=org or
                    key=="cash.movement" and day in reporting.DAYS):
                continue
            add("link:"+key,"comparison",link.title,"r"+link.left,["r"+k for k in link.terms],
                link.edition(int(day[:4])),prior=link.previous,operation=link)
    if day in reporting.DAYS and org=="commercial":
        for key,rule in reporting.RULES.items():
            fields=rule.fields[:len(rule.amounts)]
            if rule.standard==standard and (fields[0] in available or set(fields[1:]).issubset(available)):
                add("reporting:"+key,"calculation",rule.principle.title,fields[0],list(fields[1:]),
                    rule.source.url,operation=rule)
    return rows


def _outcome(check,day,meta,values,prior,duplicates,old_duplicates):
    target,inputs,op=check["target"],check["inputs"],check["operation"]
    previous=check["input_day"]!=day
    terms=prior if previous else values
    if target not in values and not any(k in terms for k in inputs):
        return None
    if (meta["blocked"] or previous and meta["prior_blocked"] or target in duplicates or
            any(k in (old_duplicates if previous else duplicates) for k in inputs)):
        return "review"
    if isinstance(op,reporting.Rule):
        row={**values,**meta["dims"],"date":day}
        if not reporting._identity(row,op,day):
            return "review"
        result=reporting.assess(op,row)
        return {"outside":"different","invalid":"review"}.get(result,result)
    if isinstance(op,links.Link):
        if not meta["dims"].get("unit") or not meta["dims"].get("entity_id"):
            return "review"
        if op.forbidden and "r"+op.forbidden in duplicates:
            return "review"
        current={k[1:]:v for k,v in values.items() if k.startswith("r")}
        past={k[1:]:v for k,v in prior.items() if k.startswith("r")} if previous else None
        status=links.assess(op,current,past)
        return {"matched":"within","one_unit":"rounding","zero":"within","different":"different",
                "missing":"missing","prior_missing":"missing"}.get(status,"review")
    if check["key"].startswith("flow:") and finance.additional_lines(
            "flow",target[1:],[k[1:] for k in inputs],{k[1:]:v for k,v in values.items()
                                                         if v is not None and k.startswith("r")}):
        return "review"
    numbers=[values.get(k) for k in [target,*inputs]]
    if any(v is None for v in numbers):
        return "missing"
    amounts=[finance.amount(v) for v in numbers]
    if None in amounts:
        return "review"
    delta=abs(amounts[0]-sum(amounts[1:]))
    return "within" if delta==0 else "rounding" if delta==1 else "different"


def _summarize(cells,org,include_rows,offset,limit):
    from .report_insights import Interpretations
    from .report_patterns import Discovery
    checks=_recipes(cells.standard,cells.day,org,cells.metrics)
    insight=Interpretations(cells.standard,cells.day,org,checks)
    discovery=Discovery(cells)
    display=[]
    groups=joined=0
    size=bytes_used=0
    full=False
    for meta,values,prior,dupes,old_dupes,origins,old_origins in cells.observations():
        outcomes={}
        for check in checks:
            outcome=_outcome(check,cells.day,meta,values,prior,dupes,old_dupes)
            if outcome:
                check[outcome]+=1
                outcomes[check["key"]]=outcome
        visible=include_rows and groups>=offset and not full and len(display)<limit
        evidence=insight.observe(meta,values,prior,origins,old_origins,outcomes,visible)
        discovery.collect(meta,values)
        if visible:
            row=dict(dimensions=meta["dims"],values=values,sources=sorted(meta["current"]),blocked=meta["blocked"],
                     origins={k:v for k,v in origins.items() if k not in dupes},
                     duplicates=sorted(dupes),evidence=evidence)
            if prior:
                row["prior"]=dict(day=cells.prev,values=prior,duplicates=sorted(old_dupes),
                                  origins={k:v for k,v in old_origins.items() if k not in old_dupes})
            row_bytes=len(json.dumps(row,ensure_ascii=False,separators=(",",":")).encode())
            n=len(values)+len(prior)
            if row_bytes+bytes_used>MAX_VIEW_BYTES or size+n>MAX_VIEW_CELLS:
                if not display:
                    raise ValueError("Одна строка слишком велика для просмотра. Сократите число полей.")
                full=True
            else:
                display.append(row)
                size+=n
                bytes_used+=row_bytes
        groups+=1
        joined+=len(meta["current"])>1
    for check in checks:
        del check["operation"]
        for k in (check["target"],*check["inputs"]):
            if k not in cells.metrics:
                continue
            relation=("related" if check["kind"]=="comparison" else
                      "calculated_by" if k==check["target"] else "used_by")
            cells.metrics[k][relation].append(check["key"])
    for metric in cells.metrics.values():
        metric["sources"]=sorted(metric["sources"])
    counts={band:sum(check[band] for check in checks) for band in BANDS}
    coverage=dict(metrics=len(cells.metrics),columns=sum(s["columns"] for s in cells.sources),
                  groups=groups,joined=joined,duplicates=sum(m["duplicates"] for m in cells.metrics.values()),
                  conflicts=sum(m["conflicts"] for m in cells.metrics.values()),**counts)
    discovered=discovery.results()
    findings=insight.results()+discovered
    if discovered and display:
        counted=0
        for index,row in enumerate(display):
            discovery.trace(row,discovered)
            counted+=len(json.dumps(row,ensure_ascii=False,separators=(",",":")).encode())
            if counted>MAX_VIEW_BYTES:
                if not index:
                    raise ValueError("Слишком много деталей для одной строки. Сократите число полей.")
                del display[index:]
                break
    return dict(day=cells.day,as_of=cells.as_of.isoformat(),standard=cells.standard,coverage=coverage,
                sources=cells.sources,discovery=discovery.summary,
                checks=checks,metrics=list(cells.metrics.values()),rows=display,insights=findings,skipped=not findings,
                next_offset=offset+len(display) if display and offset+len(display)<groups else None)


def combine(sheets,*,standard,day,organization="commercial",include_rows=False,offset=0,limit=10,as_of=None):
    if (standard not in scope.STANDARDS or organization not in ("commercial","nonprofit") or
            not 1<=len(sheets)<=MAX_SOURCES or not isinstance(day,str) or date.fromisoformat(day).isoformat()!=day
            or type(offset) is not int or type(limit) is not int or type(include_rows) is not bool
            or not 0<=offset<=MAX_ROWS or not 1<=limit<=25):
        raise ValueError("Проверьте стандарт, источники, дату и размер страницы.")
    with closing(sqlite3.connect(":memory:")) as db,localcontext() as ctx:
        ctx.prec=96
        cells=Cells(db,standard,day,_instant(as_of) if as_of is not None else datetime.now(timezone.utc))
        for i,sheet in enumerate(sheets,1):
            cells.add(i,sheet)
        return _summarize(cells,organization,include_rows,offset,limit)
