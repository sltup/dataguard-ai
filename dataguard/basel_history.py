"""Offline regression using twelve known public Royal Bank of Canada Pillar 3 workbooks.

This fixture adapter is restricted to their exact digests. It never grants monitoring
approval or assumes that another issuer uses the same dates, cells or scope.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from . import basel_monitor as bm, excel_source

PUBLIC = "https://www.rbc.com/investor-relations/_assets-custom/data/{}pillar3-quantitative-tables.xlsx"
PINNED = {
    "2026q4":"ef4bca29afbaba51639c24ee0fa4e001f552fab4eaf8e8f8dd74a6650f63a7b3",
    "2026q3":"cf453ace1567e5d881a6f8f375ec3480a9e83f52417d49f09af3e722edcb4b6b",
    "2026q2":"53313c9c7bd9b86d0248629a53c5872404ac691d144e712a0de893999ea68c39",
    "2026q1":"36b9d248d6801a9c7711e3bfb5fe99cda3fc6671707635e51731cb47266b80d7",
    "2025q4":"3a8dd4ee6ec957ff8ba1762df6a46abbf76cc90972bf4c1a730fb6f41d48d8af",
    "2025q3":"675cb934f1be1931d2fd242296abd0e3a9a3c82ef926542731fe99999546cc30",
    "2025q2":"a837737592914eb8345ebe48fc836fa31ec16951095c1636f96f76377631ce12",
    "2025q1":"05243f7ce5756a53cfd2870d60e335a920d222c316533fe51034a1bb708596bb",
    "2024q4":"2eda6ccc31ecdb6b66f084c1bd848207001452f9cfd939be46b2fbbf2d882fb0",
    "2024q3":"1f4f6442a8017761e82abe1bed4c3750c2fc687c204b1b67ce1d72ddbd15814d",
    "2024q2":"d0f26f4cfc941ea6f8c500cf5be948126f563b07a4d6d132296f8bbd4e7fa2b0",
    "2024q1":"7a44be1c470a2fdfda7b50ae017eb40ff0b1885e3b97e001dbd5a00c7ab27297",
}
SHEETS = ("KM1","CC1","OV1","CR1","CR2","TLAC1")
QUARTERS = ("January 31","April 30","July 31","October 31")


def ensure(condition):
    if not condition:
        raise ValueError("Unexpected public disclosure layout, unit, date or code")


def extract(path, period):
    from openpyxl import DEFUSEDXML,load_workbook
    ensure(DEFUSEDXML and not path.is_symlink() and path.stat().st_size<=excel_source.MAX_UPLOAD_BYTES)
    raw=path.read_bytes()
    ensure(sha256(raw).hexdigest()==PINNED[period])
    excel_source.check_archive(raw)
    with closing(load_workbook(BytesIO(raw),read_only=True,data_only=True,keep_links=False)) as book:
        return {key:{str(i):{chr(j+65):x for j,x in enumerate(row) if x is not None}
                     for i,row in enumerate(book[key].iter_rows(max_row=100,max_col=5,values_only=True),1)}
                for key in SHEETS}


def normalize(data,period):
    """Map the current reporting column by heading, period, code and label."""
    year,q = period[:4],int(period[-1])
    month = QUARTERS[q-1]
    day = datetime.strptime(month+", "+year,"%B %d, %Y").date().isoformat()
    title = month+", "+year
    for name in SHEETS:
        head = " ".join(str(x) for i,r in data[name].items() if int(i)<=8 for x in r.values())
        ensure("millions of canadian dollars" in head.lower())
    ensure(data["CR1"]["6"]["B"]=="As at "+title)
    ensure(data["CR2"]["6"]["B"]=="For the three months ended "+title)
    ensure("Defaulted exposures" in data["CR1"]["9"]["D"])
    ensure(data["CC1"]["6"]["E"]==f"Q{q}/{year[-2:]}")
    ensure(str(data["OV1"]["8"]["D"]) in (day,day+" 00:00:00"))
    ensure(data["KM1"]["5"]["D"].strip().rstrip(",")==month)
    ensure(str(data["KM1"]["6"]["D"]).strip() in (year,year+" 3",day+" 00:00:00"))
    tlac = data["TLAC1"]["6"]
    ensure(tlac.get("B")=="As at "+title or
           (tlac.get("D")==month+"," and str(data["TLAC1"]["7"]["D"])==year))
    cells={}
    def pick(sheet,code,label):
        # The first dated block is current. Do not select the same code in a previous quarter.
        stop = {"CR1":15,"CR2":15,"TLAC1":40}.get(sheet,101)
        rows = [(i,r) for i,r in data[sheet].items() if str(r.get("B"))==str(code) and int(i)<stop]
        ensure(len(rows)==1)
        i,row=rows[0]
        ensure(row["C"].casefold().startswith(label.casefold()))
        col="E" if sheet=="CC1" else "D"
        value=row[col]
        ensure(type(value) in (float,int))
        cells[f"{sheet}:{code}"]=col+str(i)
        return D(str(value))
    loan,debt,extra,total=[pick("CR1",i,n) for i,n in enumerate(("Loans","Debt Securities","Off-Balance","Total"),1)]
    opening,new,cured,write,other,end=[pick("CR2",i,n) for i,n in enumerate((
        "Defaulted loans","Loans and debt","Returned to","Amounts written","Other changes","Defaulted loans"),1)]
    capital=pick("TLAC1",11,"TLAC arising from regulatory")
    additional=pick("TLAC1",17,"TLAC arising from non-regulatory")
    before=pick("TLAC1",18,"TLAC before")
    inter=pick("TLAC1",19,"Deductions of exposures")
    own=pick("TLAC1",20,"Deduction of investments")
    other_adj=pick("TLAC1",21,"Other adjustments")
    after=pick("TLAC1",22,"TLAC available")
    cet,tier,cap,rwa=[pick("KM1",i,n) for i,n in enumerate((
        "Common Equity","Tier 1","Total capital","Total risk-weighted"),1)]
    # For these workbooks the Canadian OV1 total is line 27, not BIS line 29.
    cc=pick("CC1",60,"Total risk-weighted")
    ov=pick("OV1",27,"Total (")
    checks={
        "defaults":(end,loan,debt,extra,0),
        "movement":(end,opening,new,cured,write,other),
        "tlac_before":(before,capital,additional),
        "tlac_after":(after,before,inter,own,other_adj),
        "km_cc1":(rwa,cc), "km_ov1":(rwa,ov),
        "cet1":(100*pick("KM1",5,"CET1 ratio"),cet,rwa,1),
        "tier1":(100*pick("KM1",6,"Tier 1 ratio"),tier,rwa,1),
        "total":(100*pick("KM1",7,"Total capital ratio"),cap,rwa,1),
        "leverage":(100*pick("KM1",14,"Basel III leverage"),tier,pick("KM1",13,"Total Basel III"),1),
    }
    return day,cells,checks,total-end,extra


def replay(data,period):
    day,cells,checks,naive,extra=normalize(data,period)
    cards={c["code"]:c for c in bm.catalogue()[0].values()}
    results=[]
    for code,(actual,*args) in checks.items():
        card=cards[code]
        record=dict(entity_id="RBC",object_id=code,date=day,perimeter="resolution" if code.startswith("tlac") else "group",
                    currency="CAD",unit="millions",version=period,applicable=1,complete=1,reported=actual)
        record.update(zip(card["fields"][len(bm.BASE):],args,strict=True))
        outcome=bm.evaluate(card,[record],day)
        expected=bm.expected(card,record)
        results.append(dict(code=code,status=outcome["status"],actual=str(actual),expected=str(expected),
                            difference=str(actual-expected),within_config=card["valid_from"]<=day<card["valid_to"]))
    return dict(period=period,date=day,sha256=PINNED[period],url=PUBLIC.format(period),cells=cells,
                naive_gap_cad_mn=str(naive),off_balance_cad_mn=str(extra),checks=results,offline_only=True)


def report(rows):
    return dict(workbooks=len(rows),naive_gaps=sum(D(r["naive_gap_cad_mn"])!=0 for r in rows),
                results=dict(Counter(c["status"] for r in rows for c in r["checks"])),observations=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    folder=parser.parse_args().folder
    print(json.dumps(report([replay(extract(folder/("rbc-"+p+".xlsx"),p),p) for p in PINNED]),indent=2))
