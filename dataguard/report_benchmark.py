"""Descriptive coverage of verified RFSD 3.1 files. No raw row leaves DuckDB."""
import argparse
from contextlib import closing
import csv
import io
import json
import re

import duckdb

from . import rfsd_download
from .public_ocr import atomic

METADATA=frozenset("""inn eligible exemption_criteria filed financial simplified totals_adjustment
    ogrn creation_date dissolution_date age okved okved_section okpo okopf okogu okfc oktmo
    region region_taxcode articulated outlier lon lat geocoding_quality imputed""".split())
LINE=re.compile(r"line_[0-9]{3}[0-9x]")
CONFIG={"threads":2,"memory_limit":"1400MB","autoinstall_known_extensions":False,
        "autoload_known_extensions":False,"preserve_insertion_order":False}


def attributes(db,path):
    schema=db.execute("DESCRIBE SELECT * FROM read_parquet(?)",[str(path)]).fetchall()
    cols=[name for name,*_ in schema]
    if (not {"inn","filed","imputed","simplified","totals_adjustment"}<=set(cols)
            or any(c not in METADATA and not LINE.fullmatch(c) for c in cols)
            or any(kind not in ("DOUBLE","FLOAT","INTEGER","BIGINT") for c,kind,*_ in schema if LINE.fullmatch(c))):
        raise ValueError("Unexpected RFSD columns")
    return cols


def population(db,path,columns):
    key="(inn,ogrn)" if "ogrn" in columns else "inn"
    invalid="OR (filed=1 AND nullif(trim(ogrn),'') IS NULL)" if "ogrn" in columns else ""
    stats=db.execute(f"""
        SELECT count(*) AS total,
            countif(filed=1) AS filed_count, countif(imputed=1) AS imputed_count,
            countif(filed=0 AND imputed=0) AS other,
            countif(filed=1 AND simplified=1), countif(filed=1 AND simplified=0),
            countif(filed=1 AND simplified IS NULL),
            countif(filed=1 AND totals_adjustment=1), countif(filed=1 AND totals_adjustment=0),
            countif(filed=1 AND totals_adjustment IS NULL),
            count(DISTINCT {key}) FILTER (WHERE filed=1),
            countif(filed IS NULL OR imputed IS NULL OR filed NOT IN (0,1)
                    OR imputed NOT IN (0,1) OR filed+imputed>1
                    OR simplified NOT IN (0,1) OR totals_adjustment NOT IN (0,1)
                    OR (filed=1 AND nullif(trim(inn),'') IS NULL) {invalid})
        FROM read_parquet(?)""",[str(path)]).fetchone()
    *counts,unique,bad=stats
    if bad or unique!=(counts[1] or 0):
        raise ValueError("Ambiguous RFSD keys or flags")
    keys="total filed imputed other simplified full unknown_form adjusted unchanged unknown_adjustment"
    return dict(zip(keys.split(),[i or 0 for i in counts],strict=True))


def profile(db,path,year):
    columns=attributes(db,path)
    counts=population(db,path,columns)
    result={}
    # Several bounded column groups keep peak memory independent of the width of a full statement.
    for offset in range(0,len(columns),48):
        group=columns[offset:offset+48]
        expressions=[]
        for column in group:
            expressions.append(f'count("{column}")')
            if LINE.fullmatch(column):
                expressions.extend((f'countif("{column}"=0)',f'countif("{column}"<0)'))
        query=f"SELECT {','.join(expressions)} FROM read_parquet(?) WHERE filed=1"
        values=iter(db.execute(query,[str(path)]).fetchone())
        for column in group:
            n=next(values)
            report=dict(present=n,missing=counts["filed"]-n)
            if LINE.fullmatch(column):
                report.update(zero=next(values) or 0,negative=next(values) or 0)
            result[column]=report
    return dict(year=year,population=counts,columns=result)


def validate(years):
    years=list(years)
    if (not years or any(type(y) is not int or y not in rfsd_download.FILES for y in years)
            or len(set(years))!=len(years)):
        raise ValueError("Choose distinct RFSD exercise years")
    return sorted(years,reverse=True)


def export(data,root=rfsd_download.ROOT):
    """Re-validate aggregate-only cells before rendering a spreadsheet-readable CSV."""
    stream=io.StringIO(newline="")
    writer=csv.writer(stream,delimiter=";")
    writer.writerow(("year","field","filed","present","missing","zero","negative"))
    if data["release"]!="3.1.0" or data["revision"]!=rfsd_download.REVISION or not data["years"]:
        raise ValueError("Unexpected report release")
    for key,entry in sorted(data["years"].items()):
        year=entry["year"]
        if type(year) is not int or year not in rfsd_download.FILES or key!=str(year):
            raise ValueError("Invalid report period")
        n=entry["population"]["filed"]
        for column,counts in sorted(entry["columns"].items()):
            if column not in METADATA and not LINE.fullmatch(column):
                raise ValueError("Unknown field")
            numeric=bool(LINE.fullmatch(column))
            values=[counts["present"],counts["missing"]]
            signs=[counts["zero"],counts["negative"]] if numeric else []
            if (any(type(c) is not int or c<0 for c in [n,*values,*signs])
                    or sum(values)!=n or sum(signs)>values[0]):
                raise ValueError("Invalid aggregate counts")
            writer.writerow((year,column,n,*values,*(signs or ["",""])))
    output=root/"coverage.csv"
    atomic(output,stream.getvalue().encode("utf-8-sig"))
    return output


def generate(years,root=rfsd_download.ROOT,*,verbose=False):
    data={"release":"3.1.0","revision":rfsd_download.REVISION,"years":{}}
    with closing(duckdb.connect(config=CONFIG)) as db:
        for year in validate(years):
            path=rfsd_download.verified(year,root)
            entry=profile(db,path,year)
            data["years"][str(year)]=entry
            if verbose:
                print(year,entry["population"]["filed"],len(entry["columns"]),flush=True)
    atomic(root/"coverage.json",json.dumps(data,sort_keys=True).encode())
    return data


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-only",action="store_true",help="Render a saved coverage.json without scanning again")
    parser.add_argument("years",nargs="*",type=int)
    args=parser.parse_args()
    if args.export_only and args.years:
        parser.error("Choose either a new calculation or the saved summary")
    result=(json.loads((rfsd_download.ROOT/"coverage.json").read_text()) if args.export_only
            else generate(args.years or rfsd_download.FILES,verbose=True))
    print(export(result))
