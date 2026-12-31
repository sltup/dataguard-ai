"""Synthetic month-end ledgers. Published figures are independent fixtures, not outputs of the checker."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED,ZipFile

DAY="2025-12-31"
VERSIONS=("normal","fault","partial")


def day_for(case):
    return "2025-06-30" if case=="ov1" else DAY


def _rows(fields,entries):
    return [dict(entity_id="demo",date=DAY,currency="RUB",unit="rubles",version="close-1",
                 **dict(zip(fields.split(),map(str,entry),strict=True))) for entry in entries]


def margin(version):
    fault=version=="fault"
    pool=[("LOG-1",1440 if version!="partial" else "")]
    return {
        "contracts":_rows("contract_id pool_id price unit_cost kg rebate_threshold rebate_rate",[
            ("M-01","LOG-1",120,70,"2",10000,"0.10"),("M-02","LOG-1",100,50,"1.6",9000,"0.05")]),
        "sales_events":_rows("contract_id event_id event_date kind quantity sale_ref",[
            ("M-01","delivery-1","2025-12-02","sale",100,""),
            ("M-02","delivery-2","2025-12-05","sale",100,""),
            ("M-01","refund-1","2025-12-21","return",20,"delivery-1")]),
        "logistics_pool":_rows("pool_id expense",pool),
        "margin_report":_rows("contract_id net_sales goods_cost rebate logistics margin",[
            ("M-01",9600,5600,0,800 if fault else 720,3200 if fault else 3280),
            ("M-02",10000,5000,500,640 if fault else 720,3860 if fault else 3780)]),
    }


def treasury(version):
    fault=version=="fault"
    return {
        "tranches":_rows("tranche_id index_id opening spread day_basis interest_open",[
            ("T-01","idx",3650000,"0.02",365,4000),("T-02","idx",730000,"0.02",365,0)]),
        "rates":_rows("index_id valid_from valid_to annual_rate",[
            ("idx","2025-12-01","2025-12-16","0.08"),
            ("idx","2025-12-16","2026-01-01","0.12" if version!="partial" else "")]),
        "treasury_events":_rows("tranche_id event_id kind value_date posting_date amount",[
            ("T-01","transfer-1","repayment","2025-12-11","2025-12-16",1825000),
            ("T-01","transfer-2","interest","2025-12-22","2025-12-22",5000)]),
        "interest_report":_rows("tranche_id principal_close accrual interest_close",[
            ("T-01",1825000,26200 if fault else 23700,25200 if fault else 22700),
            ("T-02",730000,7480,7480)]),
    }


def credit(version):
    fault=version=="fault"
    curves=[]
    for facility in ("F-01","F-02","F-03"):
        for scenario,pd1,pd2,lgd,rec1,rec2 in (
                ("base","0.02","0.03","0.4",55000,24200),
                ("stress","0.06","0.08","0.6",22000,12100)):
            for year,pd,ead,recovery in ((1,pd1,110000,rec1),(2,pd2,60500,rec2)):
                row=("", "", "", recovery) if facility=="F-03" else (pd,lgd,ead,"")
                if version=="partial" and (facility,scenario,year)==("F-01","stress",2):
                    row=("",lgd,ead,"")
                curves.append((facility,scenario,year,*row))
    return {
        "facilities":_rows("facility_id opening_stage days_past_due pd_orig pd_now watchlist defaulted "
                           "eir gross_exposure years allowance_open",[
            ("F-01",1,35,"0.01","0.017",0,0,"0.10",110000,2,1500),
            ("F-02",1,0,"0.01","0.012",0,0,"0.10",110000,2,1200),
            ("F-03",3,120,"0.03","1.00",1,1,"0.10",110000,2,48000)]),
        "scenario_weights":_rows("scenario weight",[("base","0.75"),("stress","0.25")]),
        "risk_curves":_rows("facility_id scenario year pd lgd ead recoveries",curves),
        "loss_report":_rows("facility_id stage net_charge written_off allowance",[
            ("F-01",2,0 if fault else 1005,0,1500 if fault else 2505),
            ("F-02",1,300,0,1500),("F-03",3,3000,1000,50000)]),
    }


def ov1(version):
    """One synthetic consolidation scope. All amounts are in euros, not millions."""
    fault=version=="fault"
    base=dict(entity_id="demo",date=day_for("ov1"),currency="EUR",unit="units",version="close-1",scope_id="OV-01")
    return {
        "risk_market":[dict(base,r0520="900000000",r0755="30000000",r0770="" if version=="partial" else "60000000")],
        "risk_methods":[dict(base,r0530="500000000",r0580="400000000")],
        "risk_other":[dict(base,r0630="100000000",r0690="200000000")],
        "ov1_report":[dict(base,market_rwa="900000000" if fault else "990000000",
            standardised_rwa="500000000",ima_rwa="400000000" if fault else "430000000",
            other_rwa="300000000" if fault else "210000000")],
    }


_FACTORIES={"margin":margin,"treasury":treasury,"credit":credit,"ov1":ov1}


def tables(case,version):
    if case not in _FACTORIES or version not in VERSIONS:
        raise ValueError("Выберите расчёт и версию учебного примера.")
    return _FACTORIES[case](version)


def workbook(case,version):
    """Only trusted, fixed examples can reach the spreadsheet writer."""
    from openpyxl import Workbook
    data=tables(case,version)
    book=Workbook(write_only=True)
    text={"entity_id","date","currency","unit","version","sale_ref","kind","scenario",
          "value_date","posting_date","event_date","valid_from","valid_to"}
    for role,rows in data.items():
        sheet=book.create_sheet(title=role)
        columns=tuple(rows[0])
        sheet.append(columns)
        for r in rows:
            sheet.append([None if r[k]=="" else r[k] if k in text or k.endswith("_id")
                          else Decimal(r[k]) for k in columns])
    target=BytesIO()
    book.save(target)
    return target.getvalue()


def export(destination):
    """Generate an offline exercise. Never traverse the local knowledge directory."""
    root=Path(destination)/"internal-examples"
    root.mkdir(exist_ok=True,parents=True)
    target=root.with_suffix(".zip")
    bundle=BytesIO()
    with ZipFile(bundle,"w",compression=ZIP_DEFLATED) as archive:
        for case in _FACTORIES:
            for version in VERSIONS:
                name=f"{case}-{version}.xlsx"
                payload=workbook(case,version)
                (root/name).write_bytes(payload)
                archive.writestr(name,payload)
    target.write_bytes(bundle.getvalue())
    return target


if __name__=="__main__":
    print(export("var/knowledge"))
