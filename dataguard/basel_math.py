"""Parse the reviewed mathematical notation without executing it or evaluating external content."""

import ast
from decimal import Decimal, localcontext, ROUND_HALF_UP
from hashlib import sha256
import re
from statistics import NormalDist

from . import basel_evidence

GRAPHICS = basel_evidence.MAP.with_name("expressions.tsv")
GRAPHICS_PIN = "30640a43a7a858903a9dd9415e45fe3db2f5a84d55b39de9ae1c20fa3012b425"

OPERATORS = {ast.Add:"+", ast.Sub:"-", ast.Div:"/", ast.Mult:"*", ast.Pow:"^",
             ast.Eq:"=", ast.Lt:"<", ast.LtE:"<=", ast.Gt:">", ast.GtE:">=", ast.NotEq:"!=",ast.In:"in"}
FUNCTIONS = {
    "V":2, "psi":2, "pm":1, "max_for":4, "round_to":2,
    "sqrt":1, "exp":1, "ln":1, "log":1, "abs":1, "floor":1, "ceil":1, "N":1, "G":1,
    "phi":1, "Phi":1, "sign":1, "negpart":1, "pos":1, "transpose":1, "mean":1,
    "sum_for":4, "sum_over":3, "sum_if":3, "sum_all":2, "prod_for":4,
    "max":None, "min":None, "corr":2, "cov":2, "var":1, "sd":1, "indicator":1,
    "case":3, "pct":1, "E":1, "P":1, "f":None, "norm":1, "delta":1, "diff":2,
    "avg":None, "median":None, "quantile":2, "approx":2, "integral":4, "vec":None,
}
LABELS = {"<=":r"\le ", ">=":r"\ge ", "!=":r"\ne ", "*":r"\cdot ","in":r"\in "}
GREEK = {"alpha","beta","gamma","delta","epsilon","theta","lambda","mu","nu","pi","rho","sigma","tau",
         "phi","chi","omega","Gamma","Delta","Theta","Sigma","Phi","Omega","kappa","psi","eta","xi","zeta"}
KINDS = {"formula", "symbol", "condition", "illustration", "diagram", "definition", "fragment", "review"}
NUMBER = re.compile(r"(?:0|[1-9][0-9]{0,20})(?:[.][0-9]{1,20})?")
NAME = re.compile("[a-zA-Z][a-zA-Z0-9]*(?:_[a-zA-Z0-9]+)*")


def _parse(s):
    if (len(s)>1500 or not re.fullmatch(r"[a-zA-Z0-9_ ,().+/*^!=<>\[\]-]+",s)
            or any(t in s for t in ("**","//","==",":=","__", ".."))):
        raise ValueError("Invalid notation")
    text = re.sub(r"(?<![<>!])=", "==", s.replace("^","**"))
    tree = ast.parse(text, mode="eval")
    if len(list(ast.walk(tree)))>500:
        raise ValueError("Expression too large")

    def read(n):
        if isinstance(n,ast.Name) and NAME.fullmatch(n.id):
            return n.id
        if isinstance(n,ast.Constant) and type(n.value) in (float,int):
            raw = ast.get_source_segment(text,n)
            if NUMBER.fullmatch(raw):
                return raw
        if isinstance(n,ast.BinOp) and type(n.op) in OPERATORS:
            return [OPERATORS[type(n.op)],read(n.left),read(n.right)]
        if isinstance(n,ast.UnaryOp) and type(n.op) in (ast.USub,ast.UAdd):
            return ["neg" if isinstance(n.op,ast.USub) else "plus", read(n.operand)]
        if isinstance(n,ast.Compare) and all(type(op) in OPERATORS for op in n.ops):
            terms = [read(node) for node in [n.left,*n.comparators]]
            parts = [[OPERATORS[type(op)],terms[i],terms[i+1]] for i,op in enumerate(n.ops)]
            return parts[0] if len(parts)==1 else ["chain",*parts]
        if isinstance(n,ast.Subscript) and isinstance(n.value,ast.Name):
            indices = n.slice.elts if isinstance(n.slice,ast.Tuple) else [n.slice]
            if 1<=len(indices)<=6:
                return ["index",read(n.value),*map(read,indices)]
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and not n.keywords:
            name = n.func.id
            if (name=="V" and len(n.args)==3 or
                    name in ("any_of","all_of") and 2<=len(n.args)<=8 or
                    name in FUNCTIONS and n.args and (FUNCTIONS[name] or len(n.args))==len(n.args)):
                return [name,*map(read,n.args)]
        raise ValueError("Unsupported mathematical element")
    return read(tree.body)


def _vars(t):
    if isinstance(t,str):
        return {t} if NAME.fullmatch(t) else set()
    symbols=set().union(*(_vars(v) for v in t[1:]))
    if t[0] in ("sum_over","sum_for","sum_if","sum_all","prod_for","integral","max_for"):
        if not isinstance(t[1],str) or not NAME.fullmatch(t[1]):
            raise ValueError("Expected index")
        symbols.discard(t[1])
    return symbols


def _identifier(name):
    if name in GREEK:
        return "\\"+name
    if name=="infty":
        return r"\infty"
    if "_" in name:
        main,*subs=name.split("_")
        return _identifier(main)+"_{"+",".join(map(_identifier,subs))+"}"
    return name if len(name)==1 or name.isdigit() else r"\mathrm{"+name+"}"


def _tex(t, order=0):
    if isinstance(t,str):
        return t if NUMBER.fullmatch(t) else _identifier(t)
    op,*args=t
    def render(i,level=0):
        return _tex(args[i],level)
    def joined():
        return ", ".join(map(_tex,args))
    prec = {"+":1,"-":1,"*":2,"/":3,"neg":3,"plus":3,"^":4}.get(op,5)
    if op=="chain":
        return _tex(args[0][1])+"".join(" "+LABELS.get(v[0],v[0])+" "+_tex(v[2]) for v in args)
    if op=="index":
        return "{"+render(0)+"}_{"+",".join(map(_tex,args[1:]))+"}"
    if op=="^":
        result="{"+render(0,5)+"}^{"+render(1)+"}"
    elif op=="/":
        result=r"\frac{"+render(0)+"}{"+render(1)+"}"
    elif op in OPERATORS.values():
        result=render(0,prec)+" "+LABELS.get(op,op)+" "+render(1,prec+int(op=="-"))
    elif op in {"neg","plus"}:
        result=("-" if op=="neg" else "+")+render(0,4)
    elif op=="sqrt":
        result=r"\sqrt{"+render(0)+"}"
    elif op=="mean":
        result=r"\overline{"+render(0)+"}"
    elif op=="V":
        result="V_{"+render(0)+r"}\left("+", ".join(map(_tex,args[1:]))+r"\right)"
    elif op=="diff":
        result=r"\frac{\partial "+render(0)+r"}{\partial "+render(1)+"}"
    elif op=="pct":
        result=render(0,4)+r"\%"
    elif op=="abs":
        result=r"\left|"+render(0)+r"\right|"
    elif op=="exp":
        result="e^{"+render(0)+"}"
    elif op=="approx":
        result=render(0)+r"\approx "+render(1)
    elif op=="pm":
        result=r"\pm "+render(0,2)
    elif op in ("any_of","all_of"):
        connector=r" \lor " if op=="any_of" else r" \land "
        result=r"\left("+connector.join(map(_tex,args))+r"\right)"
    elif op=="round_to":
        result=r"\operatorname{round}_{"+render(1)+r"}\left("+render(0)+r"\right)"
    elif op in {"sum_for","prod_for","integral","max_for"}:
        symbol={"prod_for":r"\prod","sum_for":r"\sum","integral":r"\int","max_for":r"\max"}[op]
        low=(render(0)+"=" if op!="integral" else "")+render(1)
        result=symbol+"_{"+low+"}^{"+render(2)+"} "+render(3,2)
        if op=="integral":
            result+=r"\, d"+render(0)
    elif op in {"sum_all","sum_if","sum_over"}:
        sub=render(0)
        if op=="sum_over":
            sub+=r"\in "+render(1)
        if op=="sum_if":
            sub+=":"+render(1)
        result=r"\sum_{"+sub+"} "+render(-1,2)
    else:
        func=_identifier(op) if len(op)==1 or op in GREEK else r"\operatorname{"+op+"}"
        result=func+r"\left("+joined()+r"\right)"
    return r"\left("+result+r"\right)" if prec<order else result


def expression(source):
    """Return a data-only tree, local variable names and typesetting for a single expression."""
    try:
        tree=_parse(source.strip())
        names=_vars(tree)
        out=[]
        if isinstance(tree,list) and (tree[0]=="=" or tree[0]=="chain" and all(c[0]=="=" for c in tree[1:])):
            lhs=tree[1] if tree[0]=="=" else tree[1][1]
            if isinstance(lhs,list) and lhs[0]=="index":
                lhs=lhs[1]
            if isinstance(lhs,str) and NAME.fullmatch(lhs):
                out=[lhs]
                rhs=[tree[2]] if tree[0]=="=" else [v[2] for v in tree[1:]]
                if all(lhs not in _vars(v) for v in rhs):
                    names.discard(lhs)
        return dict(text=source, tree=tree, inputs=sorted(names), outputs=out, tex=_tex(tree))
    except (SyntaxError,ValueError,TypeError,AttributeError,RecursionError):
        raise ValueError("Invalid mathematical notation") from None


def _literal(tree):
    """Only printed constants and a small set of bounded numeric operations. Never resolve variables."""
    if isinstance(tree,str):
        if NUMBER.fullmatch(tree):
            return Decimal(tree)
        raise ValueError
    op=tree[0]
    x,*rest=[_literal(t) for t in tree[1:]]
    if op=="+": return x+rest[0]
    if op=="-": return x-rest[0]
    if op=="*": return x*rest[0]
    if op=="/": return x/rest[0]
    if op=="^" and abs(rest[0])<=16: return x**rest[0]
    if op=="neg": return -x
    if op=="plus": return x
    if op=="abs": return abs(x)
    if op=="max": return max([x,*rest])
    if op=="min": return min([x,*rest])
    if op=="sqrt": return x.sqrt()
    if op=="exp" and abs(x)<=80: return x.exp()
    if op=="ln": return x.ln()
    if op=="pct": return x/100
    if op=="Phi": return Decimal(str(NormalDist().cdf(float(x))))
    raise ValueError


def arithmetic(term):
    """Check only the last substitution against its displayed result, never infer a policy or a repair."""
    tree=term["tree"]
    if not isinstance(tree,list):
        return None
    if tree[0]=="chain" and all(c[0]=="=" for c in tree[1:]):
        _,subst,shown=tree[-1]
    elif tree[0] in ("=","approx") and isinstance(tree[1],list):
        _,subst,shown=tree
    else:
        return None
    digit=shown
    while isinstance(digit,list) and digit[0] in ("neg","plus"):
        digit=digit[1]
    percent=isinstance(digit,list) and digit[0]=="pct"
    if percent:
        digit=digit[1]
    if not isinstance(digit,str) or not NUMBER.fullmatch(digit):
        return None
    try:
        with localcontext() as ctx:
            ctx.prec,ctx.Emax,ctx.Emin=42,80,-80
            calc,printed=_literal(subst),_literal(shown)
            if not (calc.is_finite() and printed.is_finite()):
                return None
            # Decimal division can drop a printed trailing zero, e.g. 33.30%.
            unit=Decimal(digit).scaleb(-2 if percent else 0)
            rounded=calc.quantize(unit,rounding=ROUND_HALF_UP)
            status="exact" if calc==printed else "rounded" if rounded==printed else "review"
            return dict(status=status,calculated=format(calc.normalize(),"f"),printed=format(printed,"f"),
                        difference=format((calc-printed).normalize(),"f"))
    except (ValueError,ArithmeticError,OverflowError):
        return None


def annotated(inventory, text):
    """Join one original interpretation to each occurrence, including repeated illustrations."""
    by_id={row["id"]:row for row in inventory["assets"]}
    if len(by_id)!=len(inventory["assets"]):
        raise ValueError("Duplicate occurrence")
    result={}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        key,kind,ru,en,formula=line.split("\t")
        if (key in result or key not in by_id or kind not in KINDS or not ru or not en
                or (formula=="-")!=(kind in {"diagram","review"})):
            raise ValueError("Unrecognised record "+key)
        try:
            terms=[] if formula=="-" else [expression(t.strip()) for t in formula.split(" | ")]
        except ValueError:
            raise ValueError("Check mathematical syntax in "+key) from None
        if kind=="illustration":
            for term in terms:
                check=arithmetic(term)
                if check:
                    term["arithmetic"]=check
        result[key]=dict(by_id[key],kind=kind,ru=ru,en=en,expressions=terms,automatic=False)
    if set(result)!=set(by_id):
        raise ValueError("Unannotated illustrations")
    return [result[key] for key in by_id]


# Recomputations from earlier displayed inputs, kept separate from the printed
# substitutions. These are possible explanations, not BIS rounding policy.
RECONSTRUCTIONS = {
    "CRE99-013": (("CRE99.38","CRE99.39"), "1.4*(60+296.35+50.415)"),
    "CRE99-026": (("CRE99.65","CRE99.66","CRE99.68","CRE99.69","CRE99.73"),
                  "1.4*(20+abs(10000*sqrt(9/12)-20000)*0.18+1800)"),
    "CRE99-029": (("CRE99.38","CRE99.39","CRE99.55","CRE99.78"),
                  "1.4*(40+296.35+50.415+sqrt(2253+77344))"),
}


def checked_graphics(raw):
    if sha256(raw).hexdigest()!=GRAPHICS_PIN:
        raise ValueError("Unrecognised interpretation of BIS graphics")
    rows=annotated(basel_evidence.shipped(),raw.decode("utf-8"))
    for row in rows:
        if row["id"] in RECONSTRUCTIONS:
            refs,formula=RECONSTRUCTIONS[row["id"]]
            printed=row["expressions"][0]["arithmetic"]["printed"]
            alt=expression(f"approx({formula},{printed})")
            row["reconstruction"]=dict(alt,arithmetic=arithmetic(alt),references=list(refs))
    return rows


def graphics():
    return checked_graphics(GRAPHICS.read_bytes())
