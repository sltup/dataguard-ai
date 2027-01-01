"""Small public fixtures for the reporting contract. Not bank calibration or reference values."""
from decimal import Decimal as D, localcontext
import io
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from . import basel_monitor as monitors
from . import basel_principles, basel_quality, basel_restrictions
from .control_examples import spreadsheet

SAMPLES = {
    "floor": ("120","200",0),
    "conserve": ("5.125","0",0),
    "operational": ("2","[0.01,0.02,0.01,0.03,0.02,0.02,0.01,0.02,0.01,0.03]","standard",0,1,0),
    "loss_min": ("0.27",),
    "limit": ("1000",1,1,1,0),
    "net_share": (1000,"[50,80,5]"),
    "submission": (2026,351,1,0,0),
    "lcr": (18,60,55),
    "eve": (1000,"[50,110,120,90,35,-70]"),
    "zone": ("0.81","0.08"),
    "defaults": (11000,439,170,0),
    "movement": (10700,1200,-130,-400,69),
    "tlac": (207300,20000,-148),
    "tlac_before": (207300,20000),
    "tlac_after": (227300,0,-148,0),
    "capital": (65,20,1),
    "cet1": (50,1000),
    "tier1": (65,1000),
    "total": (85,1000),
    "leverage": (65,2000),
    "nsfr": (110,100),
    "cvr_up": ("[10,12]","[10.1,12.2]","[2,3]","0.1",1),
    "cvr_down": ("[10,12]","[9.7,11.6]","[2,3]","0.1",1),
    "curvature_up": ("[3,4]","[1,0,0,1]",1),
    "curvature_down": ("[3,-4]","[1,0,0,1]",1),
    "curvature_choice": (5,5,"[2,3]","[-1,4]"),
    "delta_bucket": ("[3,4]","[1,0,0,1]",1),
    "crypto_bucket": ("[3,4]","[1,0,0,1]",1),
    "cva_bucket": ("[3,4]","[0,0]","[1,0,0,1]",1),
    "delta_portfolio": ("[3,4]","[1,2]","[1,0,0,1]",1),
    "curvature_portfolio": ("[3,4]","[1,2]","[1,0,0,1]",1),
    "cva_portfolio": ("[3,4]","[1,2]","[1,0,0,1]",1,1,0),
    "effective_maturity": (2,0,"[0.5,1,2]","[1,1,2]","[1,1,1]"),
    "sft_floor": ("[50,50]","[0,0]","[105]","[0.05]"),
    "es_horizons": (10,"[0,0,0,0]",1),
    "spearman": (json.dumps(list(range(250))),json.dumps(list(range(250))),1),
    "ks": (json.dumps(list(range(250))),json.dumps(list(range(25,275))),1),
    "pla_weight": ("[80,20,50]","[0,1,2]","[1,1,1]"),
    "parallel_shock": (200,-1),
    "short_shock": (250,-1,2,4,0),
    "long_shock": (100,1,2,4,0),
    "eve_losses": ("[0,110]","[125,-35]","[45,60]","[100,5]","[-50,60]","[90,16]",1,1),
    "shock_percentile": (json.dumps([1,-2,3]*990),json.dumps([2,4,6]*990),5940,"nearest_rank",1),
    "ead_ulf": (10,20,"0.5",1),
    "ead_lf": (10,20,"0.8"),
    "ead_bf": (10,20,"1.2"),
    "ead_auf": (10,20,"0.2"),
    "km_cc1": (2400,),
    "km_ov1": (2400,),
    "ov_cr6": ("[300,500]",200,1),
    "cr4_cr5": (35,5,1),
    "stable_rate": (1,1,0),
    "unstable_rate": (12,),
    "fallback_rw": (0,0,0,0),
    "ilm_direction": (3,2,1),
    "short_default": (3,0,1,"0.27"),
    "fixed_ilm": (1,),
}
for risk in ("crypto","equity","fx","commodity"):
    SAMPLES["sensitivity_"+risk] = (10,11,100,101,1)
for risk in ("rate","repo","spread"):
    SAMPLES["sensitivity_"+risk] = (10,"10.02","0.03","0.0301",1)
for code in monitors.RATIOS:
    SAMPLES[code] += (12,)
SPECIAL = {
    "CRE22-001":{"P":"100","t":"2","arg3_T":"4"},
    "CRE31-007":{"S":20},
    "CRE41-003":{"a":"-1","u":"0.8","l":"0.1"},
    "CRE41-006":{"A":"0.1","D":"0.6","K_A":"0.25"},
    "CRE44-009":{"A":"0.1","D":"0.6","K_IRB":"0.25"},
    "CRE44-006":{"a":"-1","u":"0.8","l":"0.1"},
    "CRE44-004":{"C_1":"0.2","C_m":"0.1","m":4},
    "CRE53-003":{"OneYear":3,"maturity":4},
    "SCO60-009":{"A":12,"B":14,"Tier1":100,"Group2Exposure":"1.5"},
    "DIS40-B00053.2":{"off_balance_default":0,"cr2_includes_off_balance":0},
    "OPE25-005":{"NetPL_trading":"[90,-90,0]","NetPL_banking":"[0,0,0]"},
    "OPE25-B00024":{"BI":1,"standard_bucket1":1},
    "RBC20-B00041":{"imm_approved":1},
    "RBC20-B00053":{"notional_eur_bn":100,"option_available":1,"all_portfolio":1,"hedges_recognised":0},
    "RBC90-B00010":{"cap_authorised":1},
    "LCR40-001":{"Outflows_30d":100,"Inflows_30d":90},
    "MGN20-001":{"IM_gross":100,"NGR":"0.5"},
}


def sample(card, day=None):
    if day is None:
        day = ("2026-12-31" if card["valid_to"] <= "2027-01-01" or card["code"]=="lc_threshold"
               else "2027-01-01")
    if not card["valid_from"] <= day < card["valid_to"]:
        raise ValueError("Unsupported date")
    if card["mode"]=="quality":
        return basel_quality.sample(card,day)
    if card["mode"]=="restriction":
        return basel_restrictions.sample(card,day)
    if card["mode"]=="principle":
        return basel_principles.sample(card,day)
    row=dict(entity_id="BANK_DEMO",object_id="A",date=day,perimeter="group",currency="EUR",unit="billions",
             version="v1",applicable=1,complete=1,reported=0)
    if card["mode"]=="metric":
        row.update(zip(card["fields"][len(monitors.BASE):],SAMPLES[card["code"]],strict=True))
    else:
        ident = card["record"]
        program = monitors.catalogue()[1][card["code"]]
        for field in program.fields:
            if field.name not in card["fields"]:
                continue
            if field.axis:
                n = 7 if ident.startswith("DIS21-B0006") else 10 if ident=="OPE25-B00020" else 3
                value = "[" + ",".join(["0.2"]*n) + "]"
            elif field.name in ("N_R","T_M","OneYear","n_c","m_c","Accounts","I","J","K","B","T"):
                value = "3"
            else:
                value = "0.2"
            row[field.name] = value
        row.update(SPECIAL.get(ident,{}))
        if ident in monitors.CVA:
            row["sole_cva_approach"] = monitors.CVA[ident]
    with localcontext() as ctx:
        ctx.prec = 48
        result = monitors.expected(card,row).quantize(D("1e-12"))
        row["reported"] = format(result.normalize(),"f")
    if set(row)!=set(card["fields"]):
        raise ValueError("Inconsistent example headers")
    return {f:row[f] for f in card["fields"]}


def changed(card,row):
    if card["mode"]=="quality":
        return basel_quality.changed(card,row)
    if card["mode"]=="restriction":
        return basel_restrictions.changed(card,row)
    if card["mode"]=="principle":
        return basel_principles.changed(row)
    value=D(str(row["reported"]))
    if card["code"] in ("submission","sft_floor","curvature_choice"):
        value=1-value
    elif card["code"] in ("ilm_direction","spearman","ks"):
        value=0 if value else 1
    elif card["code"]=="zone":
        value=(value+1)%3
    elif card.get("operator")==">=":
        value*=D("0.8")
    else:
        value+=2
    return dict(row,reported=format(value,"f"))


def archive():
    buf=io.BytesIO()
    with ZipFile(buf,"w") as out:
        for card in [*monitors.catalogue()[0].values(),*basel_quality.catalogue().values(),
                     *basel_restrictions.catalogue().values(),*basel_principles.catalogue().values()]:
            row=sample(card)
            for name,subject in (("normal",row),("changed",changed(card,row))):
                info=ZipInfo(f"{card['scope']}/{card['code']}/{name}.csv",date_time=(2027,1,1,0,0,0))
                info.compress_type=ZIP_DEFLATED
                out.writestr(info,spreadsheet([subject]))
    return buf.getvalue()


if __name__=="__main__":
    path=Path("var/knowledge/basel-examples.zip")
    path.parent.mkdir(parents=True,exist_ok=True)
    data=archive()
    path.write_bytes(data)
    print(path,len(data))
