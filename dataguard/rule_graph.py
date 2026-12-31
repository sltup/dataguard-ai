"""Directed graph compiled from the executable catalog. No SQL or code from publications."""
import hashlib
import json
from contextlib import closing
from datetime import date, timedelta
from decimal import localcontext
from functools import lru_cache

from . import regulations as ratios, product_controls as products, finance_controls as finance
from .structured_source import TYPES, records, flatten
from . import reporting_scope,reporting_rules
from .properties import (BALANCE, BALANCE_ROLES, REPORT_DIMENSIONS, finance_case, ratio_case, product_case)


def fingerprint(spec):
    return hashlib.sha256(json.dumps(spec,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def catalog():
    result = {}
    def add(authority, scope, code, **spec):
        key = f"{authority}:{scope}:{code}"
        if key in result:
            raise ValueError("Duplicate rule identity")
        spec.update(authority=authority,scope=scope,code=code)
        if spec["kind"]=="formula":
            if scope in reporting_scope.RUSSIAN_FORMS:
                spec["standard"]=reporting_scope.RSBU
            first,last={"vat":(2026,2026),"f0503737":(2025,2025)}.get(scope,(2025,2026))
            start,end=f"{first}-01-01",f"{last+1}-01-01"
            if scope=="f0503737":
                start,end=finance.BUDGET_DATES[0],"2026-01-02"
                spec["report_dates"]=list(finance.BUDGET_DATES)
        else:
            start,inclusive=spec.pop("period")
            end=(date.fromisoformat(inclusive)+timedelta(days=1)).isoformat()
        spec.update(valid_from=start,valid_to=end,period_kind="configuration")
        result[key] = dict(spec, revision=fingerprint(spec))
    for scope, rules in ratios.RULES.items():
        for rule in rules:
            card = rule.card()
            add(card["framework"],scope,rule.code,kind="threshold",title=rule.title,
                document=card["document"],url=card["url"],clause=rule.clause,**ratio_case(scope,rule),
                fields=[rule.code],bound=rule.bound,signals="benchmark" if scope=="basel" else "regulatory_threshold",
                period=[ratios.START.isoformat(),ratios.SNAPSHOT.isoformat()])
    for form,(source,name) in finance.FORMS.items():
        doc=finance.DOCUMENTS[source]
        for line,op,parts in finance.formulas(form):
            fields = [line,*parts]
            label,_=finance.compare(line,op,parts,dict.fromkeys(fields))
            case=finance_case(form,line,op,parts)
            add("fns" if form=="vat" else "minfin",form,"-".join([line,op,*parts]),kind="formula",
                title=case["property"]["title"],product=form,fields=fields,operation=op,document=doc["title"],
                expression=label,url=doc["url"],edition=doc["sha256"],signals="review",**case)
    add("cbr","payment_days","presentation",kind="payment",product="payments",fields=list(products.PAYMENTS),
        **product_case("payment","payment_days",list(products.PAYMENTS)),
        title=products.PRODUCT_SCOPES["payment_days"],document="762-П",clause="5.4, 7.7, 9.5",
        url=products.PAYMENT_URL,period=["2026-01-01","2026-12-31"],signals="review",
        edition=hashlib.sha256((products.SQL/"payment_days.sql").read_bytes()).hexdigest())
    for scope in ("mpl_universal","mpl_mfo"):
        for segment,name in products.SEGMENTS.items():
            if scope=="mpl_mfo" and segment not in ("card","cash","car","other_car"):
                continue
            add("cbr",scope,segment,kind="mpl",product=segment,fields=list(products.BUCKETS),
                **product_case("mpl",scope,list(products.BUCKETS),segment),
                title=name+" · "+products.PRODUCT_SCOPES[scope],document="Решение ЦБ от 24.07.2026",
                clause="1",url=products.MPL_URL,period=["2026-10-01","2026-12-31"],
                signals="regulatory_threshold",edition=hashlib.sha256((products.SQL/"mpl_limits.sql").read_bytes()).hexdigest())
    for item in reporting_rules.RULES.values():
        add("minfin",item.standard,item.property,**reporting_rules.graph_fields(item))
    return result


def graph(product=None,day=None,standard=None):
    if standard is not None and standard not in reporting_scope.STANDARDS:
        raise ValueError("Неизвестный стандарт отчётности.")
    if day is not None:
        try:
            if date.fromisoformat(day).isoformat()!=day:
                raise ValueError
        except ValueError:
            raise ValueError("Проверьте отчётную дату.") from None
    nodes,edges={},set()
    def node(kind,label):
        key=kind+":"+label
        nodes[key]=dict(id=key,kind=kind,label=label)
        return key
    for key,s in catalog().items():
        if standard is not None and s.get("standard")!=standard:
            continue
        if product and product!=s["product"]:
            continue
        if day is not None:
            if not s["valid_from"]<=day<s["valid_to"]:
                continue
            if s.get("report_dates") and day not in s["report_dates"]:
                continue
            if s["kind"]=="formula":
                try:
                    finance.perimeter("budget" if s["scope"]=="f0503737" else "commercial",s["scope"],day)
                except ValueError:
                    continue
        prop=s["property"]
        identity=prop["id"]
        if nodes.setdefault(identity,prop)!=prop:
            raise ValueError("Inconsistent property definition")
        nodes[key]=dict(id=key,**{k:v for k,v in s.items() if k!="property"})
        edges.add((identity,"tested_by",key))
        if s.get("standard"):
            edges.add((key,"reporting_standard",node("standard",reporting_scope.STANDARDS[s["standard"]])))
        if s.get("order"):
            edges.add((key,"introduced_by",node("order",s["order"])))
        for stamp in s.get("report_dates",[]):
            edges.add((key,"report_date",node("report_date",stamp)))
        for role, inputs in s["mapping"].items():
            role_id=node("role",s["property_id"]+":"+role)
            edges.add((identity,"requires",role_id))
            for name in inputs:
                field=node("field",s["scope"]+":"+name)
                edges.add((key,"binds:"+role,field))
        doc=node("document",s["document"])
        clause=node("clause",s["document"]+" § "+s["clause"])
        edges.update([(node("authority",s["authority"]),"published",doc),(doc,"contains",clause),
                      (clause,"supports",key),(key,"applies_to",node("product",s["product"])),
                      (key,"scope",node("scope",s["scope"]))])
        for name in s["fields"]:
            edges.add((key,"requires",node("field",s["scope"]+":"+name)))
        for method in ("completeness",s.get("operation",s["kind"])):
            edges.add((key,"checked_by",node("check",method)))
        for layout in ("wide","long"):
            edges.add((key,"accepts",node("layout",layout)))
    return dict(nodes=list(nodes.values()),edges=[{"from":a,"type":b,"to":c} for a,b,c in sorted(edges)])


def mapped(spec,fmt,payload,fields,layout,day):
    if fmt=="table" and isinstance(payload,list):
        rows=payload
    elif fmt in TYPES and isinstance(payload,str) and len(payload)<=65536:
        rows=[{".".join(path):value for path,value in flatten(row)} for row in records(fmt,payload)]
    else:
        raise ValueError
    if not 1<=len(rows)<=128 or not all(isinstance(row,dict) for row in rows):
        raise ValueError
    if spec.get("standard") and not reporting_scope.compatible(rows,spec["standard"]):
        return None
    names=spec["fields"]
    financial = spec["kind"]=="formula"
    identity = spec["property_id"]==BALANCE.key
    fields = dict(fields)
    if spec["kind"]=="reporting":
        # A dry run is one observation. Context is optional here, but any explicit context must agree.
        for row in rows:
            if (any(k in row and row[k]!=day for k in ("date","report_date","as_of"))
                    or "period_start" in row and row["period_start"]!=day[:4]+"-01-01"
                    or "perimeter" in row and row["perimeter"] not in (
                        ("separate",) if spec["standard"]=="rsbu" else ("separate","consolidated"))):
                return None
    if financial:
        selected={fields[k] for k in REPORT_DIMENSIONS if k in fields}
        dims = {k:fields.pop(k,k) for k in REPORT_DIMENSIONS}
        if len(set(dims.values()))!=len(dims) or set(dims.values()) & set(fields.values()):
            raise ValueError
        for row in rows:
            if not selected<=row.keys() or any(k in row and k!=path for k,path in dims.items()):
                return None
            context={k:row[v] for k,v in dims.items() if v in row}
            if (finance.context(context) is None or ("date" in context and context["date"]!=day)
                    or ("entity_id" in context and not str(context["entity_id"] or "").strip())):
                return None
    elif spec["kind"]=="threshold":
        stamp=fields.pop("date",None)
        if stamp is not None and (not stamp or stamp in fields.values() or any(stamp not in r for r in rows)):
            return None
        for row in rows:
            if any(row[key]!=day for key in ("date","as_of","report_date",stamp) if key in row):
                return None
    if layout=="long":
        code,value=fields.get("code","code"),fields.get("value","value")
        if code==value or set(fields)-{"code","value"}:
            raise ValueError
        data={}
        reference=None
        for row in rows:
            name=row.get(code)
            if spec["kind"]=="reporting":
                context={k:v for k,v in row.items() if k not in (code,value)}
                if reference is not None and context!=reference:
                    return None
                reference=context
            if financial:
                if {value,code} & set(dims.values()):
                    raise ValueError
                scope={k:v for k,v in row.items() if k not in (code,value)}
                if reference is not None and reference!=scope:
                    return None
                reference=scope
                if isinstance(name,(str,int)):
                    name=str(name).lower().removeprefix("r")
                    if identity:
                        name=BALANCE_ROLES.get(name,name)
            elif spec["kind"]=="threshold" and isinstance(name,str):
                name=ratios.canonical(name)
            if name not in names or name in data or value not in row:
                return None
            data[name]=row[value]
        return data
    if identity and len(rows)==1:
        for role,code in BALANCE_ROLES.items():
            if role in fields:
                if code in fields:
                    raise ValueError
                fields[code]=fields.pop(role)
            if code not in fields:
                present = [k for k in (role,code,"r"+code) if k in rows[0]]
                if len(present)>1:
                    return None
                if present:
                    fields[code]=present[0]
    if layout!="wide" or len(rows)!=1 or set(fields)-set(names):
        raise ValueError
    if spec["kind"]=="threshold" and not fields:
        # Preserve *all* original aliases so compare() sees duplicate columns too.
        return rows[0]
    paths=[fields.get(name,name) for name in names]
    if len(set(paths))!=len(paths):
        raise ValueError
    data={name:rows[0].get(path) for name,path in zip(names,paths)}
    if financial:
        for key in rows[0]:
            canonical=key.lower().removeprefix("r")
            if canonical not in names and canonical[:3]==names[0][:3] and canonical.isdigit():
                data[canonical]=None
    return data


def run(key,day,fmt,payload,fields=None,layout="wide",organization=None):
    """Dry run for exactly one report / observation. Never return submitted values."""
    if key in (BALANCE.key,"minfin:balance:1600-sum-1700"):
        key="minfin:balance:1600-equal-1700"
    spec=catalog().get(key)
    if not spec or day!=date.fromisoformat(day).isoformat():
        raise ValueError("Неизвестный ключ или дата.")
    if spec["kind"]=="formula":
        finance.perimeter(organization,spec["scope"],day)
    elif spec["kind"]=="reporting":
        reporting_rules.select(spec["standard"],organization,spec["link"],day)
    elif not spec["valid_from"]<=day<spec["valid_to"]:
        raise ValueError("Период вне проверенной конфигурации.")
    try:
        data=mapped(spec,fmt,payload,fields or {},layout,day)
    except Exception:
        raise ValueError("Проверьте структуру одного наблюдения и привязку полей.") from None
    status="invalid"
    if data is not None:
        required=set(spec["fields"])
        if spec["kind"]=="mpl" and not (spec["scope"]=="mpl_universal" and spec["code"] in ("card","cash")):
            required.discard("long_part")
        if spec["kind"]=="threshold":
            rule=next(x for x in ratios.RULES[spec["scope"]] if x.code==spec["code"])
            status=ratios.compare(rule,data)["status"]
        elif spec["kind"]=="reporting":
            status=reporting_rules.assess(reporting_rules.RULES[spec["link"]],data)
        elif any(data.get(k) in (None,"") for k in required):
            status="missing"
        elif spec["kind"]=="formula":
            values={k:finance.amount(v) for k,v in data.items()}
            with localcontext() as ctx:
                ctx.prec=96
                line,*parts=spec["fields"]
                _,ok=finance.compare(line,spec["operation"],parts,values)
                if finance.additional_lines(spec["scope"],line,parts,values):
                    status="review"
                elif ok is None and spec["basis"]=="interpretation" and all(values[k] is not None for k in required):
                    status="review"
                elif ok is not None:
                    status="within" if ok else "outside"
        else:
            status=product_status(spec,day,data)
    signal="data_quality" if status in ("missing","invalid") else spec["signals"] if status=="outside" else status
    if status=="rounding":
        signal="report_rounding"
    return dict(status=status,signal=signal,revision=spec["revision"])


def product_status(spec,day,data):
    import duckdb
    payment=spec["kind"]=="payment"
    if not payment and (data["segment"]!=spec["code"] or data["scope"]!=spec["scope"][4:] or data["report_date"]!=day):
        return "invalid"
    if payment and data["submitted"]!=day:
        return "invalid"
    with closing(duckdb.connect(config={"enable_external_access":"false","threads":1})) as db:
        # Column names come exclusively from the built-in role dictionaries.
        db.execute("CREATE TABLE sample ("+",".join('"'+k+'" VARCHAR' for k in spec["fields"])+")")
        db.execute("INSERT INTO sample VALUES ("+",".join("?" for _ in data)+")",list(data.values()))
        sql="SELECT * FROM sample"
        facts,_=products.payment_checks(db,sql,day) if payment else products.mpl_checks(db,sql,day,data["scope"])
    signals={f["signal"] for f in facts}
    if not signals or "data_quality" in signals:
        return "invalid"
    if "regulatory_threshold" in signals:
        return "outside"
    return "review" if "review" in signals else "within"


def export(folder):
    """Portable graph of the built-in catalog only. No account data or network requests."""
    from . import catalog_archive
    import base64
    import os
    import sqlite3
    from pathlib import Path
    from tempfile import TemporaryDirectory
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=graph()
    with TemporaryDirectory(dir=folder) as temp:
        path=Path(temp)/"graph.sqlite3"
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript("""
                CREATE TABLE nodes(id PRIMARY KEY,kind TEXT,payload TEXT NOT NULL);
                CREATE TABLE edges(origin TEXT,relation TEXT,target TEXT,PRIMARY KEY(origin,relation,target));
                CREATE INDEX inbound ON edges(target,relation);
            """)
            catalog_archive.previous(db, folder/path.name)
            catalog_archive.record(db,data)
            db.executemany("INSERT INTO nodes VALUES(?,?,?)",
                [(n["id"],n["kind"],json.dumps(n,ensure_ascii=False)) for n in data["nodes"]])
            db.executemany("INSERT INTO edges VALUES(:from,:type,:to)",data["edges"])
        from .casebook import explorer
        assets=Path(__file__).parent/"workspace_assets"
        engine=(assets/"rules_engine.mjs").read_text().replace("export function ","function ")
        template=(assets/"rules.html").read_text().replace("@ENGINE@",engine)
        script=template.split("<script>")[1].split("</script>")[0]
        safe=json.dumps(explorer(),ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c")
        html=template.replace("@HASH@",base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()).replace("@RULES@",safe)
        target=Path(temp)/"rules.html"
        target.write_text(html,encoding="utf-8")
        os.replace(path,folder/path.name)
        os.replace(target,folder/target.name)


if __name__=="__main__":
    from pathlib import Path
    export(Path("var/knowledge"))
