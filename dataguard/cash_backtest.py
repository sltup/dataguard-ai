"""Back-test a hypothesis about the operating cash / net income gap on pinned RFSD releases.
No entity identifiers or rows are retained. The model never activates a live rule.
"""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path

import duckdb
import numpy as np

from . import report_benchmark as benchmark, rfsd_download as archive
from .public_ocr import atomic

DRIVERS=("inventory","receivables","payables")
CONFIDENCE=.95
MIN_LIFT=.05


def _fit(x,y):
    # Median centring and bounded influence on residuals. Learn feature cutoffs on training firms only.
    lo,hi=np.quantile(x,[.005,.995],axis=0)
    x=np.clip(x,lo,hi)
    center=np.median(x,axis=0)
    scale=np.std(x,axis=0)
    scale=np.where(scale>1e-10,scale,1.)
    a=np.column_stack([np.ones(len(x)),(x-center)/scale])
    condition=float(np.linalg.cond(a))
    beta=np.zeros(a.shape[1])
    beta[0]=np.median(y)
    for _ in range(24):
        residual=y-np.einsum("ij,j->i",a,beta)
        mad=np.median(np.abs(residual-np.median(residual)))
        weights=np.minimum(1.,max(1e-10,1.345*1.4826*mad)/np.maximum(np.abs(residual),1e-12))
        gram=np.einsum("ij,ik,i->jk",a,a,weights)
        rhs=np.einsum("ij,i,i->j",a,y,weights)
        b=np.linalg.lstsq(gram,rhs,rcond=1e-10)[0]
        if np.max(np.abs(b-beta))<1e-9:
            beta=b
            break
        beta=b
    slopes=beta[1:]/scale
    offset=float(beta[0]-center@slopes)
    def predict(values):
        return offset+np.einsum("ij,j->i",np.clip(values,lo,hi),slopes)
    return predict,np.r_[offset,slopes],condition


def _score(y,pred):
    errors=np.abs(y-pred)
    return {"median_abs":float(np.median(errors)),"p90_abs":float(np.quantile(errors,.9))}


def validate(frames):
    """Columns are [firm bucket, -dInventory/S, -dReceivables/S, dPayables/S, (CFO-NI)/S]."""
    years=sorted(frames)
    if len(years)<3 or years!=list(range(years[0],years[-1]+1)):
        raise ValueError("Нужны смежные периоды для обучения, калибровки и отложенного года.")
    sets=[[],[],[]]
    for year in years:
        data=frames[year]
        if (data.ndim!=2 or data.shape[1]!=5 or not np.isfinite(data).all() or
                not np.isin(data[:,0],np.arange(10)).all()):
            raise ValueError("Некорректная выборка.")
        slot=0 if year<years[-2] else 1 if year==years[-2] else 2
        a,b=[(0,6),(6,8),(8,10)][slot]
        sets[slot].append(data[(data[:,0]>=a)&(data[:,0]<b),1:])
    train,calibration,test=[np.concatenate(g,axis=0) for g in sets]
    report=dict(fit_years=years[:-2],calibration_year=years[-2],test_year=years[-1],
                train=len(train),calibration=len(calibration),test=len(test),automatic=False)
    if len(train)<180 or min(len(calibration),len(test))<50:
        return dict(report,status="insufficient",generalizes=False)
    x,y=train[:,:3],train[:,3]
    pred,beta,condition=_fit(x,y)
    candidates=[]
    for i in range(3):
        model,_,_=_fit(x[:,i:i+1],y)
        candidates.append((_score(y,model(x[:,i:i+1]))["median_abs"],i,model))
    _,i,single=min(candidates)
    errors=np.abs(calibration[:,3]-pred(calibration[:,:3]))
    rank=min(len(errors),math.ceil((len(errors)+1)*CONFIDENCE))
    cutoff=float(np.partition(errors,rank-1)[rank-1])
    tx,ty=test[:,:3],test[:,3]
    predictions={"profit_only":np.zeros_like(ty),"median":np.median(y),"working_capital":tx.sum(axis=1),
                 "single":single(tx[:,i:i+1]),"robust":pred(tx),
                 "shuffled":pred(np.random.default_rng(20251231).permutation(tx,axis=0))}
    scores={name:_score(ty,guess) for name,guess in predictions.items()}
    unstable=not math.isfinite(condition) or condition>100
    benchmark_error=min(v["median_abs"] for name,v in scores.items() if name!="robust")
    improvement=(benchmark_error-scores["robust"]["median_abs"])/benchmark_error if benchmark_error>0 else 0.
    return dict(report,status="evaluated",unstable_weights=unstable,weights=dict(zip(("intercept",*DRIVERS),beta.tolist())),
                single_driver=DRIVERS[i],scores=scores,cutoff=cutoff,
                outside=int(np.sum(np.abs(ty-predictions["robust"])>cutoff)),
                relative_lift=improvement,generalizes=not unstable and improvement>=MIN_LIFT)


def pairs(db,current,previous):
    """Deduplicate before joining, never let a missing report create zero balances."""
    fields=("1210","1230","1520","2110","2400","4100")
    def group(codes):
        names=[f"line_{k}" for k in codes]
        selected=", ".join(f"first({k}) AS {k}" for k in ["totals_adjustment",*names])
        return f"""SELECT inn,ogrn,count(*) AS n,{selected}
            FROM read_parquet(?) WHERE filed=1 AND imputed=0 AND simplified=0 AND financial=0
            GROUP BY inn,ogrn"""
    raw=[f"a.line_{k}" for k in fields]+[f"b.line_{k}" for k in fields[:3]]
    invalid=" OR ".join(f"({v} IS NULL OR NOT isfinite({v}) OR abs({v})>9007199254740991 OR round({v},6)<>{v})" for v in raw)
    db.execute(f"""CREATE OR REPLACE TEMP TABLE cohort AS
        WITH a AS ({group(fields)}), b AS ({group(fields[:3])})
        SELECT (('0x'||substr(sha256('rfsd-v1:'||length(a.inn)||':'||a.inn||':'||a.ogrn),1,8))::UBIGINT%10)::INTEGER AS bucket,
            CASE WHEN nullif(trim(a.inn),'') IS NULL OR nullif(trim(a.ogrn),'') IS NULL
                    OR a.n<>1 THEN 'ambiguous_current'
                 WHEN b.n IS NULL THEN 'no_prior'
                 WHEN b.n<>1 THEN 'ambiguous_prior'
                 WHEN a.totals_adjustment IS DISTINCT FROM 0 OR b.totals_adjustment IS DISTINCT FROM 0
                    THEN 'provider_adjustment_or_unknown'
                 WHEN ({invalid}) OR a.line_2110<=0 THEN 'incomplete'
                 ELSE 'usable' END AS status,
            (b.line_1210-a.line_1210)/nullif(a.line_2110,0) AS inventory,
            (b.line_1230-a.line_1230)/nullif(a.line_2110,0) AS receivables,
            (a.line_1520-b.line_1520)/nullif(a.line_2110,0) AS payables,
            (a.line_4100-a.line_2400)/nullif(a.line_2110,0) AS gap
        FROM a LEFT JOIN b USING(inn,ogrn)""",[str(current),str(previous)])
    try:
        counts=dict(db.execute("SELECT status,count(*) FROM cohort GROUP BY status").fetchall())
        counts["current"]=sum(counts.values())
        counts.setdefault("usable",0)
        data=db.execute("""SELECT bucket,inventory,receivables,payables,gap FROM cohort
            WHERE status='usable' ORDER BY ALL""").fetchnumpy()
        return np.column_stack([data[k] for k in ("bucket",*DRIVERS,"gap")]),counts
    finally:
        db.execute("DROP TABLE cohort")


def run(years,root=archive.ROOT,*,verbose=False):
    years=sorted(benchmark.validate(years))
    if len(years)<4 or years!=list(range(years[0],years[-1]+1)):
        raise ValueError("Нужны смежные годовые разделы.")
    sources={year:archive.verified(year,root) for year in years}
    frames,coverage={},{}
    config={**benchmark.CONFIG,"threads":1,"memory_limit":"800MB","temp_directory":""}
    with closing(duckdb.connect(config=config)) as db:
        for year in years[1:]:
            array,stats=pairs(db,sources[year],sources[year-1])
            coverage[str(year)]=stats
            frames[year]=array
            if verbose:
                print(year,stats["usable"],"/",stats["current"],flush=True)
    return dict(release="RFSD 3.1.0",partition="rfsd-v1/sha256",years=coverage,validation=validate(frames))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start",type=int,default=2019)
    parser.add_argument("--end",type=int,default=2025)
    options=parser.parse_args()
    if not 2011<=options.start<options.end<=2025:
        parser.error("Нужны годы между 2011 и 2025.")
    result=run(range(options.start,options.end+1),verbose=True)
    atomic(Path(archive.ROOT)/"cash-backtest.json",json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2).encode())
    print(result["validation"]["status"],result["validation"]["generalizes"],flush=True)
