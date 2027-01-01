"""Bounded numeric reconciliation of the reviewed Basel notation.

Only trees from the checksum-bound catalogue enter the compiler. There is no expression
endpoint. Subscripts are coordinates in the supplied report, never Python subscripts.
"""
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP, localcontext
import json
import re
from statistics import NormalDist

from . import basel_math
from .finance_controls import amount

MAX_SERIES = 3660
MAX_INPUT = D("1e20")
MAX_OUTPUT = D("1e45")
ONE = D(1)
ZERO = D(0)
SCALAR = {"+", "-", "*", "/", "^", "neg", "plus", "max", "min", "abs", "exp", "ln", "pct",
          "sqrt", "sign", "N", "G", "Phi", "round_to"}
GROUPS = {"sum_all", "sum_over", "sum_for", "mean"}


class Unresolved(ValueError):
    """The source needs a separate methodology, rather than a guessed calculation."""


class InvalidInput(ValueError):
    """No client values or raw conversion errors leave this module."""


def require(ok):
    if not ok:
        raise InvalidInput("Проверьте диапазоны, единицы, полноту и порядок значений.")


def number(value):
    v = amount(value) if not isinstance(value, D) else value
    require(v is not None and v.is_finite() and abs(v) < MAX_INPUT and v.as_tuple().exponent >= -12)
    return v


def vector(value):
    if isinstance(value, str):
        require(0 < len(value) <= 65536 and value.strip().startswith("[") and value.count("[")==1)
        try:
            value = json.loads(value, parse_int=D, parse_float=D)
        except (ValueError, RecursionError, ArithmeticError):
            raise InvalidInput("Нужен массив чисел JSON.") from None
    require(isinstance(value, (tuple,list)) and 1 <= len(value) <= MAX_SERIES)
    require(all(type(n) in (D, int) for n in value))
    return [number(n) for n in value]


def label(node):
    if isinstance(node,str):
        return node
    op, *args = node
    if op == "index":
        return args[0]+"["+",".join(map(label,args[1:]))+"]"
    if op in ("+","-","*","/"):
        return "("+label(args[0])+op+label(args[1])+")"
    return op+"("+",".join(map(label,args))+")"


def field_name(name):
    for char, word in (("+","plus"),("-","minus"),("*","times"),("/","div")):
        name = name.replace(char,"_"+word+"_")
    return re.sub("[^A-Za-z0-9_]+", "_", name).strip("_")


def scalar(op, values):
    x = values[0]
    if op == "+": return x + values[1]
    if op == "-": return x - values[1]
    if op == "*": return x * values[1]
    if op == "/":
        require(values[1] != 0)
        return x / values[1]
    if op == "neg": return -x
    if op == "plus": return x
    if op == "^":
        y = values[1]
        require(abs(y) <= 100 and (x > 0 or y == int(y)) and (x != 0 or y > 0))
        return x ** y
    if op == "min": return min(values)
    if op == "max": return max(values)
    if op == "abs": return abs(x)
    if op == "sign": return D(int(x > 0)-int(x < 0))
    if op == "pct": return x / 100
    if op == "sqrt":
        require(x >= 0)
        return x.sqrt()
    if op == "ln":
        require(x > 0)
        return x.ln()
    if op == "exp":
        require(-1000 <= x <= 100)
        return x.exp()
    if op in ("N","Phi"):
        return D(str(NormalDist().cdf(float(x))))
    if op == "G":
        require(0 < float(x) < 1)
        return D(str(NormalDist().inv_cdf(float(x))))
    if op == "round_to":
        step = values[1]
        require(step > 0)
        return (x/step).to_integral_value(rounding=ROUND_HALF_UP)*step
    raise Unresolved("unsupported_operator")


@dataclass(frozen=True)
class Field:
    name: str
    notation: str
    axis: str = ""


@dataclass(frozen=True)
class Program:
    output: str
    fields: tuple
    root: tuple

    def calculate(self, row, *, mean_periods=None):
        values, lengths = {}, {}
        for f in self.fields:
            if f.axis:
                value = vector(row.get(f.name))
                require(lengths.setdefault(f.axis,len(value)) == len(value))
                if f.axis == "mean" and mean_periods:
                    require(len(value)==mean_periods)
            else:
                value = number(row.get(f.name))
            values[f.name] = value

        def compute(plan, index=None):
            op, *args = plan
            if op == "literal": return args[0]
            if op == "input": return values[args[0]]
            if op == "item":
                require(index is not None)
                return values[args[0]][index]
            if op in GROUPS:
                axis, low, high, expr = args
                length = lengths[axis]
                if op == "sum_for":
                    a, b = compute(low), compute(high)
                    require(a == int(a) and b == int(b) and length == b-a+1)
                total = sum((compute(expr,i) for i in range(length)),ZERO)
                return total/length if op=="mean" else total
            result = scalar(op, [compute(child,index) for child in args])
            require(result.is_finite() and abs(result) < MAX_OUTPUT)
            return result
        with localcontext() as ctx:
            ctx.prec = 48
            result = compute(self.root)
            require(result.is_finite() and abs(result) < MAX_OUTPUT)
            return result


def compile_equation(tree):
    """Compile a catalogue equality whose indexed inputs are explicit values or aligned arrays."""
    if not isinstance(tree,list) or tree[0] != "=":
        raise Unresolved("branch_or_chain")
    lhs, rhs = tree[1:]
    if isinstance(lhs,list) and lhs[0] != "index":
        raise Unresolved("combined_output")
    if isinstance(lhs,str) and not basel_math.NAME.fullmatch(lhs):
        raise Unresolved("invalid_output")
    fields, names = {}, set()
    output = label(lhs)

    def bind(node,axis="",iterator=""):
        if isinstance(node,str) and basel_math.NUMBER.fullmatch(node):
            return ("literal",D(node))
        if isinstance(node,str) or node[0]=="index":
            title = label(node)
            series = bool(axis and (axis=="mean" or iterator in basel_math._vars(node)))
            if title==output and not series:
                raise Unresolved("self_reference")
            key = (title,axis if series else "")
            if key not in fields:
                name = field_name(title)
                if series and ":" in axis:
                    name = field_name(axis.split(":",1)[1])+"_"+name
                if name.casefold() in names or name.casefold() in {
                        "entity_id","object_id","date","perimeter","unit","currency","version",
                        "reported","complete","applicable","scope","method","decimals"}:
                    name = f"arg{len(fields)+1}_"+name
                if name.casefold() in names or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,88}",name):
                    raise Unresolved("ambiguous_symbol")
                fields[key] = Field(name,*key)
                names.add(name.casefold())
            return ("item" if series else "input",fields[key].name)
        op, *args = node
        if op in GROUPS:
            if axis:
                raise Unresolved("nested_group")
            low = high = None
            if op=="mean":
                group, var = "mean",""
            else:
                var = args[0]
                group = var + (":"+label(args[1]) if op=="sum_over" else "")
                if op=="sum_for":
                    low, high = bind(args[1]), bind(args[2])
            expr = bind(args[-1],group,var)
            if not any(f.axis == group for f in fields.values()):
                raise Unresolved("missing_series")
            return (op,group,low,high,expr)
        if op not in SCALAR:
            raise Unresolved("requires_"+op)
        return (op,*(bind(arg,axis,iterator) for arg in args))

    root = bind(rhs)
    return Program(output,tuple(fields.values()),root)
