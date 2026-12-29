"""Explain multilevel residuals and competing interpretations without altering a report."""
from collections import Counter
from decimal import Decimal
from itertools import combinations

from . import reporting_scope, reporting_rules
from .finance_controls import amount, additional_lines


def _text(x):
    return format(x,"f")


def _amounts(row,keys):
    values={k:amount(row.get(k)) for k in keys}
    return values if all(v is not None for v in values.values()) else None


def cash_bridge(current,prior):
    """A deliberately incomplete analytical proxy. The unexplained amount is NOT an error."""
    working=("r1210","r1230","r1520")
    now=_amounts(current,("r2400","r4100",*working))
    old=_amounts(prior,working)
    if now is None or old is None:
        return None
    effects={k:(now[k]-old[k])*(1 if k=="r1520" else -1) for k in working}
    if not any(effects.values()):
        return None
    proxy=now["r2400"]+sum(effects.values())
    top=max(map(abs,effects.values()))
    first=[k for k,v in effects.items() if abs(v)==top]
    return dict(reported=_text(now["r4100"]),from_inputs=_text(proxy),unexplained=_text(now["r4100"]-proxy),
                largest_driver=first[0] if len(first)==1 else None,
                components={"r2400":_text(now["r2400"]),**{k:_text(v) for k,v in effects.items()}})


def decompositions(row,target,inputs,extra):
    """Bounded set of hypotheses for non-standard cash-outflow or receipt sublines."""
    data=_amounts(row,[target,*inputs,*extra])
    if not data:
        return None
    active=[k for k in extra if data[k]]
    if not 1<=len(active)<=8:
        return None
    gap=data[target]-sum(data[k] for k in inputs)
    matches=[pick for n in range(len(active)+1) for pick in combinations(active,n)
             if sum(data[k] for k in pick)==gap]
    return gap,matches


def _tree(root,edges,values):
    components={}
    leaves=[]
    members=[]
    def visit(key):
        members.append(key)
        value=amount(values[key])
        if key not in edges:
            leaves.append(key)
            return 0,value
        terms=edges[key]
        diff=value-sum(amount(values[t]) for t in terms)
        if diff:
            components[key]=diff
        children=[visit(t) for t in terms]
        return 1+max(d for d,_ in children),sum(v for _,v in children)
    levels,total=visit(root)
    if levels<2 or len(set(leaves))<3 or not any(amount(values[k]) for k in leaves):
        return None
    actual=amount(values[root])
    up=sum(v for v in components.values() if v>0)
    down=-sum(v for v in components.values() if v<0)
    return dict(levels=levels,leaves=leaves,members=members,components=components,
                proof=dict(reported=_text(actual),from_inputs=_text(total),unexplained=_text(actual-total),
                           cancelled=_text(min(up,down)),components={k:_text(v) for k,v in components.items()}))


class Interpretations:
    def __init__(self,standard,day,org,checks):
        self.items={}
        self.compositions={}
        self.annual=day in reporting_rules.DAYS and standard==reporting_scope.RSBU and org=="commercial"
        self.prev=str(int(day[:4])-1)+"-12-31"
        self.sums=[c for c in checks if c["operation"]=="sum"]
        self.disclosures=[c for c in checks if c["key"].startswith("reporting:") and len(c["inputs"])>=4]

    def _record(self,kind,target,title,review,sources,proof,visible,*,layout=(),**details):
        key=kind+":"+target
        if layout:
            key+=":"+",".join(sorted(layout))
        if key not in self.items:
            self.items[key]=dict(id=key,kind=kind,target=target,title=title,review=review,
                observations=0,sources=set(),automatic=False,**details)
        card=self.items[key]
        card["observations"]+=1
        card["sources"].update(sources)
        if visible is not None:
            visible[key]=proof
        return card

    def _composition(self,check,current,origins,visible):
        target,inputs=check["target"],check["inputs"]
        extra=["r"+k for k in additional_lines("flow",target[1:],[k[1:] for k in inputs],
                   {k[1:]:v for k,v in current.items() if k.startswith("r")})]
        if not extra:
            return
        result=decompositions(current,target,inputs,extra)
        if result is None:
            return
        gap,matches=result
        card=self._record("composition",target,"Какие подстроки входят в итог",
            "Часть сумм может уже входить в другие строки. Проверьте пометки «в том числе» и состав статьи по пояснениям.",
            {origins[k] for k in [target,*inputs,*extra]},
            dict(residual=_text(gap),possibilities=len(matches),alternatives=[list(m) for m in matches[:8]]),
            visible,layout=extra,unexplained=0,components=set(),source=check["source"])
        card["components"].update(extra)
        card["unexplained"]+=int(not matches)
        key=card["id"]
        data=self.compositions.setdefault(key,dict(votes=Counter(),shared=set(matches)))
        data["votes"].update(matches)
        data["shared"].intersection_update(matches)

    def observe(self,meta,current,prior,origins,old_origins,outcomes,display):
        visible={} if display else None
        if meta["blocked"]:
            return {}
        for check in self.disclosures:
            if outcomes.get(check["key"]) not in ("within","rounding","different"):
                continue
            target,inputs=check["target"],check["inputs"]
            if sum(bool(amount(current[k])) for k in inputs)<3:
                continue
            rule=check["operation"]
            components={k:_text(amount(current[k])*(-1 if term.startswith("-") else 1))
                        for k,term in zip(inputs,rule.amounts[1:],strict=True)}
            calc=sum(Decimal(v) for v in components.values())
            self._record("movement",target,check["title"],rule.review,{origins[k] for k in [target,*inputs]},
                dict(reported=current[target],from_inputs=_text(calc),components=components,
                     unexplained=_text(amount(current[target])-calc)),visible,
                components=inputs,source=check["source"])
        if not self.annual:
            return visible or {}
        if prior and not meta["prior_blocked"]:
            bridge=cash_bridge(current,prior)
            if bridge:
                fields=["r1210","r1230","r1520"]
                self._record("cash_bridge","r4100","Почему прибыль и денежный поток расходятся",
                    "Оценка учитывает изменения запасов, дебиторской и кредиторской задолженности. "
                    "Остаток могут объяснять амортизация, налоги, курсы, неденежные операции или изменение периметра. "
                    "Проверьте пояснения и обороты по счетам.",
                    {origins[k] for k in [*fields,"r2400","r4100"]}|{old_origins[k] for k in fields},
                    bridge,visible,components=["r2400",*fields],input_day=self.prev)
        edges={}
        for check in self.sums:
            outcome=outcomes.get(check["key"])
            if outcome in ("within","rounding","different"):
                edges[check["target"]]=check["inputs"]
            elif outcome=="review" and check["key"].startswith("flow:"):
                self._composition(check,current,origins,visible)
        roots=sorted(set(edges)-{k for children in edges.values() for k in children})
        for root in roots:
            if not any(child in edges for child in edges[root]):
                continue
            tree=_tree(root,edges,current)
            if tree is None:
                continue
            proof=tree["proof"]
            offset=Decimal(proof["cancelled"])>0
            card=self._record("offset" if offset else "chain",root,
                "Расхождения взаимно погашаются" if offset else "Итог из нескольких уровней расчёта",
                "Сравните величину каждого промежуточного итога с его прямыми составляющими. "
                "Одно изменение может породить две противоположные разницы. Не исправляйте суммы по итоговой разнице.",
                {origins[k] for k in tree["members"]},proof,visible,layout=tree["leaves"],
                levels=0,leaves=set(),components=set())
            card["levels"]=max(card["levels"],tree["levels"])
            card["leaves"].update(tree["leaves"])
            card["components"].update(tree["components"])
        return visible or {}

    def results(self):
        for key,data in self.compositions.items():
            card=self.items[key]
            order=sorted(data["votes"],key=lambda t:(-data["votes"][t],len(t),t))
            card.update(alternatives=[list(m) for m in order[:8]],alternatives_total=len(order),
                        support=[data["votes"][m] for m in order[:8]],
                        shared=[list(m) for m in order if m in data["shared"]][:8],
                        ambiguous=len(data["shared"])!=1)
        for card in self.items.values():
            for k,v in card.items():
                if isinstance(v,set):
                    card[k]=sorted(v)
        ranks={"offset":0,"composition":1,"cash_bridge":2,"movement":3,"chain":4}
        return sorted(self.items.values(),key=lambda x:(ranks[x["kind"]],-x["observations"],x["id"]))
