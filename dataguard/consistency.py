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


def _proof(rows, ctx, deadline):
    """Find a signed combination cancelling every term, then verify it with fractions."""
    from time import monotonic
    import z3
    if not rows:
        return {"kind":"unavailable"}
    window = {"start":max(r["valid_from"] for r in rows),
              "end":min((r["valid_to"] for r in rows if r["valid_to"]), default=None)}
    unknown = dict(window, kind="unavailable")
    if monotonic() >= deadline or len({(r["entity"],r["unit"]) for r in rows}) != 1:
        return unknown
    solver = z3.Solver(ctx=ctx)
    weights = [z3.Real(f"w{i}",ctx) for i in range(len(rows))]
    coefficients, strict, constants = {}, [], []
    for r,w in zip(rows,weights):
        if r["op"] != "=":
            solver.add(w >= 0 if r["op"].startswith(">") else w <= 0)
        if r["op"] in ("<",">"):
            strict.append(w != 0)
        for field,amount in r["terms"].items():
            coefficients.setdefault(field,[]).append(w * z3.RealVal(amount,ctx))
        constants.append(w*z3.RealVal(r["threshold"],ctx))
    for parts in coefficients.values():
        solver.add(z3.Sum(parts)==0)
    gap = z3.Sum(constants)
    solver.add(z3.Or(gap > 0,z3.And(gap == 0,z3.Or(strict))) if strict else gap > 0)
    remaining = int((deadline-monotonic())*1000)
    if remaining < 1:
        return unknown
    solver.set(timeout=remaining)
    status = solver.check()
    if status == z3.unsat and rows[0]["unit"] == "COUNT":
        return dict(window,kind="integrality")
    if status != z3.sat:
        return unknown
    model = solver.model()
    ws = {r["id"]:model.eval(w,model_completion=True).as_fraction() for r,w in zip(rows,weights)}
    # This certificate is only an implication about the submitted conditions.
    # It never authorizes adjusting a threshold or changing an observed amount.
    total = sum(ws[r["id"]]*Fraction(r["threshold"]) for r in rows)
    open_ids = {r["id"] for r in rows if r["op"] in (">","<") and ws[r["id"]]}
    if total < 0 or (total == 0 and not open_ids):
        return unknown
    if any(sum(ws[r["id"]]*Fraction(r["terms"].get(field,"0")) for r in rows)
           for field in coefficients):
        return unknown
    bounds = {}
    for r in rows:
        key = r["id"]
        weight = ws[key]
        if not weight:
            continue
        if r["op"] != "=" and (weight > 0) != r["op"].startswith(">"):
            return unknown
        op = ("<" if weight > 0 else ">") + ("" if open_ids - {key} else "=")
        bounds[key] = {"op":op,"value":str(Fraction(r["threshold"]) - total/weight)}
    return dict(window,kind="linear",bounds=bounds,weights={k:str(v) for k,v in ws.items() if v})


def portfolio(rules,day,*,explain=False):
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
        if not isinstance(number,str) or not re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,9})?",number):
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
            factor=exact(weight)
            if not Fraction(weight):
                raise ValueError
            expr.append(variables[var]*factor)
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
    def report(findings):
        primary = findings[0] if findings else dict(status="compatible" if labels else "outside_period",core=[])
        result = dict(primary,findings=findings)
        if explain:
            by_id = {r["id"]:r for r in rules}
            until = monotonic()+0.3
            result["explanations"] = [_proof([by_id[key] for key in hit["core"]],ctx,until)
                                      for hit in findings]
        return result
    if not labels:
        return report([])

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
                return report(findings)
            if result==z3.sat:
                break
            core={str(tag) for tag in solver.unsat_core()}
            group.append(dict(status=status,core=sorted(labels[tag] for tag in core)))
            active=[flag for flag in active if str(flag) not in core]
        findings.extend(sorted(group,key=lambda finding:finding["core"]))
    return report(findings)
