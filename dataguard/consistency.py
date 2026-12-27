"""Small closed constraint language. No solver expressions, names or code from documents."""
from fractions import Fraction


def analyze(specs):
    if not specs:
        return dict(status="compatible",core=[])
    if len(specs)>32:
        return dict(status="review",core=[])
    import z3
    ctx=z3.Context()
    solver=z3.Solver(ctx=ctx)
    solver.set(timeout=500)
    rows=z3.Int("n",ctx)
    solver.add(rows>=0)
    names={}
    refs={}
    def fields(name,spec):
        if name not in names:
            index=str(len(names))
            dtype=spec.get("types",{}).get(name,"").lower()
            constructor=z3.Int if dtype in ("int","integer","smallint","tinyint","bigint","hugeint") else z3.Real
            value=constructor("x"+index,ctx)
            nulls=z3.Int("m"+index,ctx)
            solver.add(nulls>=0,nulls<=rows)
            names[name]=(value,nulls)
        return names[name]
    for key,s in specs.items():
        kind=s.get("kind")
        if kind not in ("rows","null_share","value","sum"):
            return dict(status="review",core=[])
        bound=Fraction(s["limit"])
        right=bound.numerator
        left=rows
        conditions=[]
        if kind!="rows":
            value,nulls=fields(s["field"],s)
            conditions.append(rows>0)
            if kind=="null_share":
                left=100*nulls
                right=rows*right
            else:
                conditions.append(nulls==0)
                left=value
                if kind=="sum":
                    other,missing=fields(s["second"],s)
                    conditions.append(missing==0)
                    left=left+other
        left=left*bound.denominator
        conditions.append({">":left>right,"<":left<right,">=":left>=right,"<=":left<=right,"=":left==right}[s["op"]])
        label="r"+str(len(refs))
        refs[label]=key
        solver.assert_and_track(z3.And(*conditions),z3.Bool(label,ctx))
    result=solver.check()
    if result==z3.unsat:
        return dict(status="conflict",core=[refs[str(tag)] for tag in solver.unsat_core()])
    return dict(status="compatible" if result==z3.sat else "review",core=[])


def related(rules,key):
    # A conflict in a disjoint rule group must not hide a new one.
    current=rules[key]
    scope=[k for k,s in rules.items() if s.get("kind") in ("value","sum","rows","null_share")
           and all(s.get(f)==current.get(f) for f in ("day","day_column","report_date"))]
    if key not in scope:
        return []
    def roles(s):
        if s["kind"]=="rows":
            return {"#rows"}
        return {s.get("field"),s.get("second"),"#rows" if s["kind"]=="null_share" else None}-{None}
    involved=roles(current)
    for _ in scope:
        for i in scope:
            fields=roles(rules[i])
            if involved & fields:
                involved |= fields
    group={i:rules[i] for i in scope if involved & roles(rules[i])}
    conflicts=[]
    for _ in range(4):
        result=analyze(group)
        if result["status"]=="compatible":
            break
        if result["status"]=="review":
            conflicts.append(dict(status="review",core=list(group)))
            break
        if key in result["core"]:
            conflicts.append(result)
        for i in result["core"]:
            if i!=key:
                group.pop(i)
        if len(result["core"])==1:
            break
    return conflicts


def portfolio(rules,day):
    """Dry run for explicit linear relations. Never join entities/units, infer FX or execute source text."""
    import re
    from datetime import date
    from time import monotonic
    import z3
    if not 1<=len(rules)<=32 or date.fromisoformat(day).isoformat()!=day:
        raise ValueError
    ctx=z3.Context()
    solver=z3.Solver(ctx=ctx)
    variables,labels={},{}
    seen=set()
    mandatory,advisory=[],[]
    def exact(number):
        if not isinstance(number,str) or not re.fullmatch(r"-?\d{1,18}(?:\.\d{1,9})?",number):
            raise ValueError
        return z3.RealVal(number,ctx)
    for i,rule in enumerate(sorted(rules,key=lambda r:r.get("id",""))):
        if set(rule)!={"id","terms","op","threshold","unit","entity","valid_from","valid_to","authority"}:
            raise ValueError
        key=rule["id"]
        if key in seen or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}",key):
            raise ValueError
        seen.add(key)
        start,end=rule["valid_from"],rule["valid_to"]
        if date.fromisoformat(start).isoformat()!=start or (end is not None and
                (date.fromisoformat(end).isoformat()!=end or start>=end)):
            raise ValueError
        unit,entity,terms=rule["unit"],rule["entity"],rule["terms"]
        if (not re.fullmatch(r"[A-Z]{3}|PCT|COUNT",unit) or not re.fullmatch(r"[A-Za-z0-9_]{1,32}",entity)
                or not isinstance(terms,dict) or not 1<=len(terms)<=12 or rule["authority"] not in
                ("cbr","minfin","fns","basel","internal")):
            raise ValueError
        expr=[]
        for field,weight in terms.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}\.[a-z][a-z0-9_]{0,40}",field):
                raise ValueError
            var=(entity,unit,field)
            if var not in variables:
                constructor=z3.Int if unit=="COUNT" else z3.Real
                variables[var]=constructor("v"+str(len(variables)),ctx)
            expr.append(variables[var]*exact(weight))
        lhs,rhs=z3.Sum(expr),exact(rule["threshold"])
        relations={"<=":lhs<=rhs,"<":lhs<rhs,"=":lhs==rhs,">":lhs>rhs,">=":lhs>=rhs}
        if rule["op"] not in relations:
            raise ValueError
        if start<=day and (end is None or day<end):
            label="p"+str(i)
            labels[label]=key
            flag=z3.Bool(label,ctx)
            solver.add(z3.Implies(flag,relations[rule["op"]]))
            (advisory if rule["authority"]=="basel" else mandatory).append(flag)
    if not labels:
        return dict(status="outside_period",core=[],findings=[])

    # Remove each proven core from the next assumption set. This finds disjoint
    # contradictions without enumerating every overlapping subset of the rules.
    deadline=monotonic()+0.7
    findings=[]
    active=[]
    for status,batch in (("conflict",mandatory),("benchmark_gap",advisory)):
        if not batch:
            continue
        active.extend(batch)
        group=[]
        while active:
            remaining=int((deadline-monotonic())*1000)
            if remaining>0:
                solver.set(timeout=remaining)
                result=solver.check(*active)
            if remaining<=0 or result==z3.unknown:
                findings.extend(sorted(group,key=lambda finding:finding["core"]))
                findings.append(dict(status="review",core=[]))
                return {**findings[0],"findings":findings}
            if result==z3.sat:
                break
            core={str(tag) for tag in solver.unsat_core()}
            group.append(dict(status=status,core=sorted(labels[tag] for tag in core)))
            active=[flag for flag in active if str(flag) not in core]
        findings.extend(sorted(group,key=lambda finding:finding["core"]))
    if not findings:
        return dict(status="compatible",core=[],findings=[])
    return {**findings[0],"findings":findings}
