"""Local search for compound business formulas with an independent, entity-disjoint check.
No text execution, fitting to a blind sample, saved customer examples or automatic rule activation.
"""
from collections import Counter
from decimal import Decimal
import hashlib
from itertools import combinations
import re

import numpy as np

from .finance_controls import amount

MAX_ENTITIES=512
MAX_ACTIVE=32
MAX_TESTED=96
MIN_TRAIN=32
MIN_TEST=16
# Avoid identifiers and administrative fields in numeric hypotheses, including imported code columns.
ADMIN=re.compile(r"(?:^|[_. -])(?:id|code|uuid|inn|ogrn|postcode|number|year|month|номер|код)(?:$|[_. -])|"
                 r"телефон|паспорт|снилс|почт|phone|account|card|document|email|address|инн|огрн|бик|сч[её]т",re.I)
PRIORITY=re.compile(r"сумм|выруч|скидк|процент|наценк|стоим|ставк|цен[аы]|итог|доход|расход|прибыл|процент|"
                    r"rate|amount|interest|discount|price|gross|cost|yield|value|balance|principal|exposure|revenue|lgd|^pd$|^ead$",re.I)
OUTCOME=re.compile(r"margin|yield|net|accru|expected|charge|total|amount|итог|марж|начисл|сумма|доходност",re.I)
FAMILIES={
    "net_rate":"100 × (A − B) / C",
    "discounted":"A × B × (1 − C)",
    "product":"A × B × C",
    "annual_365":"A × B × C / 36 500",
    "annual_360":"A × B × C / 36 000",
}


def _hash(entity):
    return hashlib.sha256(("report-holdout/v1/"+entity).encode()).digest()


def holdout(entity):
    return _hash(entity)[0]<64


def _predict(kind,a,b,c):
    if kind=="net_rate":
        return np.divide(100*(a-b),c,out=np.full_like(a,np.nan),where=c!=0)
    if kind=="discounted":
        return np.where((c>=0)&(c<=1),a*b*(1-c),np.nan)
    if kind=="product":
        return a*b*c
    # Candidate day-count conventions need at least one plausible day column.
    valid=((a>=1)&(a<=366)&(a%1==0))|((b>=1)&(b<=366)&(b%1==0))|((c>=1)&(c<=366)&(c%1==0))
    return np.where(valid,a*b*c/(36500 if kind=="annual_365" else 36000),np.nan)


def _tolerance(target):
    x=target[np.isfinite(target)]
    cents=len(x) and np.all(np.abs(x*100-np.rint(x*100))<1e-6) and np.ptp(x)>.5
    return .0050001 if cents else 1e-8


def _matches(target,pred,tol):
    return np.abs(pred-target)<=tol+1e-11*np.abs(target)


def _stronger_than_simple(train,idx,tol):
    target=train[idx]
    others=np.delete(train,idx,axis=0)
    for row in others:
        # A constant multiple, ratio of two fields, or sum is not evidence for a new three-input rule.
        for predictions in (row+others,row-others,row*others,100*row/others,row/others):
            if np.any(np.sum(_matches(target,predictions,tol),axis=1)>=.90*len(target)):
                return False
    return True


def _candidates(data,keys):
    """Shortlist with small vector signatures, then recheck on all development firms."""
    size=len(keys)
    selected=[]
    target_info=[(i,_tolerance(x)) for i,x in enumerate(data)]
    triples=np.array(list(combinations(range(size),3))).T
    sample=data[:,:14]
    for family in FAMILIES:
        a,b,c=triples
        if family in ("discounted","net_rate"):
            a,b,c=np.r_[a,a,b],np.r_[b,c,c],np.r_[c,b,a]
            if family=="net_rate":
                a,b,c=np.r_[a,b],np.r_[b,a],np.r_[c,c]
        signatures=_predict(family,sample[a],sample[b],sample[c])
        for t,tol in target_info:
            valid=(a!=t)&(b!=t)&(c!=t)
            matches=_matches(sample[t],signatures,tol).sum(axis=1)
            for j in np.flatnonzero(valid&(matches>=10)):
                operands=(int(a[j]),int(b[j]),int(c[j]))
                pred=_predict(family,*(data[k] for k in operands))
                usable=np.isfinite(pred)&np.isfinite(data[t])
                ok=int(np.sum(usable&_matches(data[t],pred,tol)))
                n=int(usable.sum())
                if (n<max(MIN_TRAIN,.8*data.shape[1]) or ok<.93*n or
                        np.median(np.abs(data[t][usable]))<tol*10):
                    continue
                selected.append((t,operands,family,tol,ok,n))
                if len(selected)>MAX_TESTED:
                    # Highly redundant matrices need a narrower selection.
                    return []
    eligible={t for t,tol in target_info if any(k[0]==t for k in selected) and _stronger_than_simple(data,t,tol)}
    return [s for s in selected if s[0] in eligible]


class Discovery:
    def __init__(self,store):
        self.metrics=store.metrics
        self.rows=[]
        self.sample={}
        self.chosen=set()
        self.keys=[]
        self.summary=dict(eligible=0,screened=0,train=0,validation=0,tested=0,limited=False)
        if len(store.groups)<MIN_TRAIN+MIN_TEST:
            return
        entities=Counter(meta["dims"].get("entity_id") for meta in store.groups.values()
                         if meta["current"] and not meta["blocked"] and meta["dims"].get("unit"))
        pool=[name for name,n in entities.items() if name and n==1]
        # The first hash byte assigns the split. Using it to rank the sample would starve
        # development of rows on large reports. The remaining bytes rank independently.
        self.chosen=set(sorted(pool,key=lambda key:_hash(key)[1:])[:MAX_ENTITIES])
        self.summary["eligible"]=len(pool)
        if len(self.chosen)<MIN_TRAIN+MIN_TEST:
            self.chosen.clear()
            return
        candidates=[k for k,m in store.metrics.items() if m["numeric"]>=MIN_TRAIN
                    and not ADMIN.search(k.split(":",1)[-1])]
        candidates.sort(key=lambda k:(not PRIORITY.search(k.split(":",1)[-1]),k))
        self.keys=candidates[:MAX_ACTIVE]
        self.summary.update(screened=len(self.keys),limited=len(candidates)>MAX_ACTIVE or len(pool)>MAX_ENTITIES)

    def collect(self,meta,values):
        entity=meta["dims"].get("entity_id")
        if entity not in self.chosen or meta["blocked"] or not meta["dims"].get("unit") or len(self.keys)<4:
            return
        row=[amount(values.get(k)) for k in self.keys]
        dims=tuple((k,v) for k,v in meta["dims"].items() if k not in ("entity_id","report_id","item_id"))
        self.rows.append((dims,_hash(entity),[float(x) if x is not None and abs(x)<10**15 else np.nan for x in row]))

    def results(self):
        if not self.rows:
            return []
        strata=Counter(s for s,_,_ in self.rows)
        largest=min(strata,key=lambda s:(-strata[s],s))
        rows=sorted(((h,v) for s,h,v in self.rows if s==largest),key=lambda pair:pair[0][1:])
        self.sample={h:("holdout" if h[0]<64 else "fit") for h,_ in rows}
        self.summary.update(strata=len(strata),excluded=len(self.rows)-len(rows))
        train=[v for h,v in rows if h[0]>=64]
        held=[v for h,v in rows if h[0]<64]
        self.summary.update(train=len(train),validation=len(held))
        if len(train)<MIN_TRAIN or len(held)<MIN_TEST:
            return []
        a,b=np.array(train).T,np.array(held).T
        active=[i for i,x in enumerate(a)
                if np.isfinite(x).sum()>=max(.8*len(x),MIN_TRAIN) and len(np.unique(x[np.isfinite(x)]))>=6]
        if len(active)<4:
            return []
        keys=[self.keys[i] for i in active]
        a,b=a[active],b[active]
        found={}
        with np.errstate(over="ignore",divide="ignore",invalid="ignore"):
            hypotheses=_candidates(a,keys)
            self.summary["tested"]=len(hypotheses)
            for t,terms,family,tol,fit,seen in hypotheses:
                pred=_predict(family,*(b[i] for i in terms))
                valid=np.isfinite(pred)&np.isfinite(b[t])
                n=int(valid.sum())
                passed=int(np.sum(valid&_matches(b[t],pred,tol)))
                if n<max(MIN_TEST,len(held)*.8) or passed<.90*n:
                    continue
                shuffled=_matches(np.roll(b[t][valid],1),pred[valid],tol)
                control=float(shuffled.mean())
                if control>=.20:
                    continue
                names=[keys[i] for i in terms]
                model=dict(family=family,expression=FAMILIES[family],inputs=names,
                           training=seen,fit=fit,validation=n,matched=passed,control_fraction=round(control,4),
                           tolerance=tol)
                found.setdefault(keys[t],[]).append(model)
        output=[]
        for target,models in found.items():
            first=models[0]
            count=first["training"]+first["validation"]
            sources=set(self.metrics[target]["sources"])
            for model in models:
                for k in model["inputs"]:
                    sources.update(self.metrics[k]["sources"])
            output.append(dict(kind="discovered",id="discovered:"+target,target=target,models=models[:6],
                control_fraction=first["control_fraction"],ambiguous=len(models)>1,alternatives_total=len(models),
                sources=sorted(sources),observations=count,matched=first["matched"],validation=first["validation"],
                exceptions=count-first["fit"]-first["matched"],automatic=False,
                title="Возможная формула по данным",review="Проверьте смысл полей, единицы и расчётную базу. "
                    "Совпадение на других организациях не устанавливает причинность или обязательность формулы."))
        # Multiple rearrangements of the same equation are equally plausible. Keep the alternatives visible.
        output.sort(key=lambda s:(not OUTCOME.search(s["target"]),s["target"]))
        return output

    def trace(self,row,cards):
        """Only for displayed rows in the selected stratum. Never extrapolate to another company."""
        entity=row["dimensions"].get("entity_id")
        if not entity or row["blocked"]:
            return
        cohort=self.sample.get(_hash(entity))
        if not cohort:
            return
        for item in cards:
            values=row["values"]
            reported=amount(values.get(item["target"]))
            if reported is None or abs(reported)>=10**15:
                continue
            proofs=[]
            for i,model in enumerate(item["models"]):
                operands=[amount(values.get(k)) for k in model["inputs"]]
                if any(v is None or abs(v)>=10**15 for v in operands):
                    continue
                a,b,c=operands
                family=model["family"]
                if family=="net_rate":
                    if c==0:
                        continue
                    calculated=100*(a-b)/c
                elif family=="discounted":
                    if not 0<=c<=1:
                        continue
                    calculated=a*b*(1-c)
                elif family=="product":
                    calculated=a*b*c
                else:
                    if not any(1<=x<=366 and x==int(x) for x in operands):
                        continue
                    calculated=a*b*c/(36500 if family=="annual_365" else 36000)
                difference=reported-calculated
                tolerance=Decimal(str(model["tolerance"]))+Decimal("1e-11")*abs(reported)
                def shown(value):
                    return "0" if value==0 else format(value.normalize(),"f")
                proofs.append(dict(index=i,reported=shown(reported),calculated=shown(calculated),
                                   residual=shown(difference),matches=abs(difference)<=tolerance))
            if proofs:
                row["evidence"][item["id"]]=dict(cohort=cohort,alternatives=proofs)
