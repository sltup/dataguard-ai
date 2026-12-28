"""Run edition-specific reconciliation probes on local RFSD data. Export counts only."""
import argparse
from contextlib import closing
import csv
import io
import json

import duckdb

from . import report_benchmark as benchmark, rfsd_download as archive, statement_links as spec
from .public_ocr import atomic

BANDS=("unchanged","adjusted","unknown","no_pair")
FULL="filed=1 AND imputed=0 AND simplified=0"


def _value(prefix,code):
    return prefix+"_"+code


def _case(link,change=False):
    """Compile only in-process constants. No column names or formulas are read from a request."""
    target=_value("a",link.left)
    terms=[_value("b" if link.previous else "a",k) for k in link.terms]
    other=_value("a",link.forbidden) if link.forbidden else None
    parts=["CASE"]
    if link.previous:
        parts.append("WHEN NOT has_prior THEN 'prior_missing'")
    flags=[target,*terms]+([other] if other else [])
    parts.append("WHEN "+" OR ".join(k+"_invalid" for k in flags)+" THEN 'invalid'")
    if change:
        target="("+target+" + 1)"
    if link.guard in ("loss","increase"):
        parts.append(f"WHEN {terms[0]} "+(">=0" if link.guard=="loss" else "<0")+" THEN 'outside'")
        parts.append(f"WHEN {target} "+(">0" if link.guard=="loss" else "<0")+" THEN 'scope'")
    if other:
        parts.append(f"WHEN {other} <> 0 THEN 'scope'")
    if link.guard=="spending":
        parts.append(f"WHEN {terms[-1]}>0 THEN 'scope'")
    fields=[target,*terms]
    parts.append("WHEN "+" OR ".join(k+" IS NULL" for k in fields)+" THEN 'missing'")
    parts.append("WHEN "+" AND ".join(k+"=0" for k in fields)+" THEN 'zero'")
    delta="("+target+" - ("+" + ".join(terms)+"))"
    parts.extend([f"WHEN {delta}=0 THEN 'matched'",f"WHEN abs({delta})=1 THEN 'one_unit'",
                  "ELSE 'different' END"])
    return " ".join(parts)


def _select(prefix,codes,columns):
    fields=[]
    for code in sorted(codes):
        field="line_"+code
        alias=_value(prefix,code)
        if field not in columns:
            fields.extend((f"NULL::DECIMAL(30,6) AS {alias}",f"false AS {alias}_invalid"))
            continue
        if not benchmark.LINE.fullmatch(field):
            raise ValueError("Invalid financial line")
        raw=prefix+"."+field
        # The source columns are doubles. Reject invalid or inexact amounts rather than rounding them.
        invalid=f"NOT isfinite({raw}) OR abs({raw})>9007199254740991 OR round({raw},6)<>{raw}"
        fields.extend((f"try_cast({raw} AS DECIMAL(30,6)) AS {alias}",
                       f"({raw} IS NOT NULL AND ({invalid})) AS {alias}_invalid"))
    return fields


def _scan(db,now,previous,links,temporal):
    path,cols,n=now
    results={name:dict(counts=dict.fromkeys(spec.STATES,0),bands={},detected=0) for name,_ in links}
    if not n:
        return results
    if temporal and previous is None:
        for report in results.values():
            report["counts"]["prior_missing"]=n
            report["bands"]["no_pair"]=report["counts"].copy()
        return results
    codes={code for _,link in links for code in link.current_fields}
    codes.update(link.forbidden for _,link in links if link.forbidden)
    projection=_select("a",codes,cols)
    files=[str(path)]
    source=f"FROM (SELECT * FROM read_parquet(?) WHERE {FULL}) a"
    if temporal:
        old,earlier,_=previous
        files.append(str(old))
        source+=f" LEFT JOIN (SELECT * FROM read_parquet(?) WHERE {FULL}) b ON a.inn=b.inn AND a.ogrn=b.ogrn"
        projection.append("b.ogrn IS NOT NULL AS has_prior")
        projection.extend(_select("b",{k for _,link in links for k in link.terms},earlier))
        band="""CASE WHEN b.ogrn IS NULL THEN 'no_pair'
                WHEN a.totals_adjustment=1 OR b.totals_adjustment=1 THEN 'adjusted'
                WHEN a.totals_adjustment=0 AND b.totals_adjustment=0 THEN 'unchanged'
                ELSE 'unknown' END"""
    else:
        band="CASE a.totals_adjustment WHEN 1 THEN 'adjusted' WHEN 0 THEN 'unchanged' ELSE 'unknown' END"
    cases=[]
    aggregates=[]
    for i,(_,link) in enumerate(links):
        cases.extend([f"{_case(link)} AS s{i}",f"{_case(link,True)} AS m{i}"])
        aggregates.extend(f"COUNTIF(s{i}='{status}')" for status in spec.STATES)
        aggregates.append(f"COUNTIF(s{i}='matched' AND m{i}='one_unit')")
    sql=f"""WITH input_rows AS (SELECT {band} AS band,{','.join(projection)} {source}),
        observations AS (SELECT band,{','.join(cases)} FROM input_rows)
        SELECT band,{','.join(aggregates)} FROM observations GROUP BY band"""
    for group,*row in db.execute(sql,files).fetchall():
        if group not in BANDS:
            raise ValueError("Unexpected adjustment flag")
        values=iter(row)
        for key,_ in links:
            item=results[key]
            block={status:next(values) or 0 for status in spec.STATES}
            item["bands"][group]=block
            for status,number in block.items():
                item["counts"][status]+=number
            item["detected"]+=next(values) or 0
    if any(sum(r["counts"].values())!=n or r["detected"]!=r["counts"]["matched"] for r in results.values()):
        raise ValueError("Failed denominator or mutation control")
    return results


def generate(years,root=archive.ROOT,*,verbose=False):
    data={"release":"3.1.0","revision":archive.REVISION,"years":{}}
    with closing(duckdb.connect(config=benchmark.CONFIG)) as db:
        previous=None
        last_year=None
        for year in reversed(benchmark.validate(years)):
            path=archive.verified(year,root)
            columns=benchmark.attributes(db,path)
            if "ogrn" not in columns:
                raise ValueError("Both reporting identifiers are required")
            full=benchmark.population(db,path,columns)["full"]
            current=(path,columns,full)
            if last_year!=year-1:
                previous=None
            results={}
            if year>=2012:
                for temporal in (False,True):
                    links=[(k,v) for k,v in spec.for_year(year).items() if v.previous==temporal]
                    results.update(_scan(db,current,previous,links,temporal))
            data["years"][str(year)]=dict(full=full,links=results)
            if verbose:
                print(year,full,len(results),sum(r["detected"] for r in results.values()),flush=True)
            last_year=year
            previous=current
    atomic(root/"links.json",json.dumps(data,sort_keys=True).encode())
    return data


def export(data,root=archive.ROOT):
    """Keep annual denominators and the separate source-adjustment strata in the same file."""
    if data["release"]!="3.1.0" or data["revision"]!=archive.REVISION or not data["years"]:
        raise ValueError("Unexpected report release")
    stream=io.StringIO(newline="")
    writer=csv.writer(stream,delimiter=";")
    writer.writerow(("year","key","title","band","observations",*spec.STATES))
    for year,record in sorted(data["years"].items()):
        if year not in {str(y) for y in archive.FILES}:
            raise ValueError("Invalid report period")
        allowed=spec.for_year(int(year)) if year!="2011" else {}
        if set(allowed)!=set(record["links"]):
            raise ValueError("Unknown statement control")
        for key,result in record["links"].items():
            groups=result["bands"]
            overall=result["counts"]
            if not set(groups)<=set(BANDS):
                raise ValueError("Unexpected adjustment flag")
            for name,stats in [("all",overall),*sorted(groups.items())]:
                if set(stats)!=set(spec.STATES) or any(type(i) is not int or i<0 for i in stats.values()):
                    raise ValueError("Invalid comparison counts")
                writer.writerow((year,key,allowed[key].title,name,sum(stats.values()),*(stats[k] for k in spec.STATES)))
            if (sum(overall.values())!=record["full"] or overall["matched"]!=result["detected"]
                    or any(sum(group[k] for group in groups.values())!=overall[k] for k in spec.STATES)):
                raise ValueError("Inconsistent report totals")
    path=root/"links.csv"
    atomic(path,stream.getvalue().encode("utf-8-sig"))
    return path


def diagnose_2025(root=archive.ROOT):
    """Assess overlap with the RFSD preparation logic. Never replace or infer reported values."""
    with closing(duckdb.connect(config=benchmark.CONFIG)) as db:
        path=archive.verified(2025,root)
        cols=benchmark.attributes(db,path)
        benchmark.population(db,path,cols)
        def legacy(prefix):
            # RFSD uses a sum with missing detail lines ignored. This is a source diagnostic
            # only, independent from the complete-case checks above.
            fields=[name for name in cols if name.startswith(prefix) and name[-1] in "123456789x"]
            return "list_sum(["+",".join(fields)+"])" if fields else "NULL::DOUBLE"
        sql=f"""WITH input_rows AS (
            SELECT line_3200 AS a,line_3201 AS b,line_3210 AS c,line_3220 AS d,
                   {legacy("line_321")} AS inc,{legacy("line_322")} AS dec,
                   CASE totals_adjustment WHEN 1 THEN 'adjusted' WHEN 0 THEN 'unchanged'
                       ELSE 'unknown' END AS band
            FROM read_parquet(?) WHERE {FULL}),
            candidates AS (SELECT *,
                (c<>0 OR d<>0) AS nonzero,
                (abs(b-(a+c+d))>0) AS gap,
                ((inc=c AND c<>0) OR (dec=d AND d<>0)) AS resembles_old
            FROM input_rows WHERE isfinite(a) AND isfinite(b) AND isfinite(c) AND isfinite(d))
            SELECT band,count(*),countif(nonzero),countif(gap),countif(a=b AND resembles_old),
                   countif(gap AND resembles_old) FROM candidates GROUP BY band"""
        names="complete with_corrections disagreement same_base_legacy_sum legacy_overlap".split()
        return {key:dict(zip(names,values,strict=True)) for key,*values in db.execute(sql,[str(path)]).fetchall()}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    action=parser.add_mutually_exclusive_group()
    action.add_argument("--export-only",action="store_true",help="Validate and export the saved annual aggregates")
    action.add_argument("--diagnose-2025",action="store_true",help="Check 2025 adjustment provenance only")
    parser.add_argument("years",nargs="*",type=int)
    args=parser.parse_args()
    if args.years and (args.diagnose_2025 or args.export_only):
        parser.error("Choose either a new calculation or one diagnostic")
    if args.diagnose_2025:
        print(json.dumps(diagnose_2025(),sort_keys=True,indent=2))
    else:
        data=(json.loads((archive.ROOT/"links.json").read_text()) if args.export_only
              else generate(args.years or archive.FILES,verbose=True))
        print(export(data))
