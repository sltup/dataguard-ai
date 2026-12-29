"""Bounded hash joins for private sandbox data. Plans contain field references, never SQL."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .excel_source import MAX_CELLS, MAX_COLUMNS, MAX_ROWS, unique_name

MAX_INPUT_CELLS = 2_000_000
MAX_INPUT_ROWS = 200_000
MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_PAGE_BYTES = 512 * 1024
MAX_LINKS = 7
MAX_MEASURES = 32
CONTEXT = {"currency", "валюта", "код валюты", "unit", "единица измерения",
           "reporting_standard", "стандарт", "standard", "периметр", "perimeter"}
LABEL = re.compile(r"[\w][\w .()-]{0,95}")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Pair(Model):
    left: str = Field(min_length=1, max_length=256)
    right: str = Field(min_length=1, max_length=256)


class Measure(Model):
    field: str = Field(min_length=1, max_length=256)
    op: Literal["sum", "min", "max", "count"]


class Link(Model):
    parent: int = Field(ge=0, le=MAX_LINKS)
    child: int = Field(ge=1, le=MAX_LINKS)
    kind: Literal["inner", "left", "full"] = "left"
    keys: list[Pair] = Field(min_length=1, max_length=8)
    aggregate: list[Measure] = Field(default_factory=list, max_length=MAX_MEASURES)


@dataclass
class Table:
    columns: list[str]
    rows: list[tuple]


def number(value):
    if type(value) not in (int, float, Decimal):
        return None
    d = Decimal(str(value))
    if not d.is_finite() or d.adjusted() > 38 or d.as_tuple().exponent < -38:
        raise ValueError("Одно из чисел выходит за пределы точного представления.")
    return d


def text(value):
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def show_num(value):
    return "0" if value == 0 else format(value.normalize(), "f")


def _key(row, columns):
    if row is None:
        return None
    parts = []
    for i in columns:
        value = row[i]
        if value is None or isinstance(value, str) and not value.strip():
            return None
        d = number(value)
        parts.append((Decimal, d) if d is not None else (type(value), value))
    return tuple(parts)


def _columns(table, names):
    if len(set(names)) != len(names) or not set(names) <= set(table.columns):
        raise ValueError("Выбери существующие поля без повторов.")
    return [table.columns.index(k) for k in names]


def _group(keys):
    grouped = defaultdict(list)
    for i, key in enumerate(keys):
        if key is not None:
            grouped[key].append(i)
    return grouped


def _cardinality(left, right):
    matched = left.keys() & right.keys()
    many = sum(len(left[k]) > 1 and len(right[k]) > 1 for k in matched)
    l = any(len(left[k]) > 1 for k in matched)
    r = any(len(right[k]) > 1 for k in matched)
    kind = ("none" if not matched else "N:N" if many else "mixed" if l and r
            else "N:1" if l else "1:N" if r else "1:1")
    return kind, many


def _amounts(values, op):
    if op == "count":
        return sum(v is not None for v in values), False
    nums = [number(v) for v in values if v is not None]
    if None in nums:
        raise ValueError("Для суммы, минимума и максимума выбери числовой столбец.")
    if len(nums) != len(values):
        return None, True
    result = {"sum": sum, "min": min, "max": max}[op](nums)
    if abs(result) >= Decimal("1e38"):
        raise ValueError("Результат не помещается в точную десятичную колонку.")
    return result, False


def _summarize(table, keys, groups, indexes, measures):
    """Null keys remain separate orphan records. A missing summand never becomes a zero."""
    fields = [table.columns[i] for i in indexes]
    generated = {}
    seen = {s.casefold() for s in fields}
    for m in measures:
        if m.field not in table.columns or (m.field, m.op) in generated.values():
            raise ValueError("Проверь столбцы и способы агрегации.")
        name = unique_name(m.field[:240] + "_" + m.op, seen)
        fields.append(name)
        generated[name] = (m.field, m.op)
    computations = [(table.columns.index(field), op) for field, op in generated.values()]
    guards = [i for i, field in enumerate(table.columns) if field.strip().casefold() in CONTEXT]
    rows, group_keys = [], []
    incomplete = 0
    for i, key in enumerate(keys):
        indexes_in_group = groups[key] if key is not None else [i]
        if i != indexes_in_group[0]:
            continue
        if guards and any(op != "count" for _, op in computations):
            first = _key(table.rows[i], guards)
            if first is None or any(_key(table.rows[j], guards) != first for j in indexes_in_group[1:]):
                raise ValueError("В группе различаются валюта, единицы или контекст. Добавь их к ключу.")
        data = [table.rows[i][j] for j in indexes]
        for field, op in computations:
            value, partial = _amounts([table.rows[j][field] for j in indexes_in_group], op)
            incomplete += partial
            data.append(value)
        rows.append(tuple(data))
        group_keys.append(key)
    return Table(fields, rows), group_keys, incomplete, generated


def numeric_fields(table, exclude):
    result = []
    for index, name in enumerate(table.columns):
        if name in exclude:
            continue
        present = False
        for row in table.rows:
            if row[index] is None:
                continue
            if type(row[index]) not in (int, float, Decimal):
                break
            present = True
        else:
            if present:
                result.append(name)
    return result


def _connect(tables, linked, trail, link, computed):
    p, c = link.parent, link.child
    if p not in linked or c in linked or c >= len(tables):
        raise ValueError("Каждая связь должна добавлять к схеме одну новую таблицу.")
    left, right = tables[p], tables[c]
    lfields = [k.left for k in link.keys]
    rfields = [k.right for k in link.keys]
    if set(lfields) & set(computed.get(p, {})):
        raise ValueError("Для следующей связи выбери ключ группировки.")
    li, ri = _columns(left, lfields), _columns(right, rfields)
    pos = linked.index(p)
    lk = [_key(left.rows[ix[pos]] if ix[pos] is not None else None, li) for ix in trail]
    rk = [_key(row, ri) for row in right.rows]
    lg, rg = _group(lk), _group(rk)
    raw_card, _ = _cardinality(lg, rg)
    right_count = len(right.rows)
    matched_right = sum(len(rows) for k, rows in rg.items() if k in lg)
    numeric = numeric_fields(right, rfields)
    shared = [k for k in left.columns if k in right.columns and k not in lfields and k not in rfields]
    incomplete = 0
    if link.aggregate:
        right, rk, incomplete, computed[c] = _summarize(right, rk, rg, ri, link.aggregate)
        tables[c] = right
        rg = _group(rk)
    card, many = _cardinality(lg, rg)
    matched = lg.keys() & rg.keys()
    ml = sum(len(lg[k]) for k in matched)
    mr = sum(len(rg[k]) for k in matched)
    pairs = sum(len(lg[k]) * len(rg[k]) for k in matched)
    count = pairs + (len(lk) - ml if link.kind != "inner" else 0) + (len(rk) - mr if link.kind == "full" else 0)
    info = dict(parent=p, child=c, kind=link.kind, left=len(lk), right=right_count,
                matched_left=ml, matched_right=matched_right, only_left=len(lk)-ml,
                only_right=right_count-matched_right, left_null=lk.count(None), right_null=rk.count(None),
                grouped=len(rk), raw_cardinality=raw_card, cardinality=card, pairs=pairs, output=count,
                extra_left=pairs-ml, extra_right=pairs-mr, many_many=many, incomplete=incomplete,
                numeric=numeric, shared=shared)
    if count > MAX_ROWS:
        return info, None
    result = []
    for path, key in zip(trail, lk, strict=True):
        if key in rg:
            result.extend(path + (i,) for i in rg[key])
        elif link.kind != "inner":
            result.append(path + (None,))
    if link.kind == "full":
        result.extend((None,)*len(linked) + (i,) for i, key in enumerate(rk) if key not in lg)
    return info, result


def _projection(tables, selected, renamed, computed):
    result, fields, seen = [], [], set()
    for i, t in enumerate(tables):
        names = selected.get(i, t.columns)
        changes = renamed.get(i, {})
        if not set(changes) <= set(names):
            raise ValueError("Можно переименовать только выбранные колонки.")
        for col in _columns(t, names):
            raw = t.columns[col]
            output = changes.get(raw, raw)
            if raw in changes:
                if not LABEL.fullmatch(output) or output != output.strip(" .") or output.casefold() in seen:
                    raise ValueError("Выбери другое название поля без повторов и специальных символов.")
            elif output.casefold() in seen:
                output = f"s{i+1}_" + output[:240]
            name = unique_name(output, seen)
            field, op = computed.get(i, {}).get(raw, (raw, None))
            fields.append(dict(source=i, field=field, op=op, name=name))
            result.append((i, col))
    if not result or len(result) > MAX_COLUMNS:
        raise ValueError("Выбери от 1 до 2048 итоговых колонок.")
    return fields, result


def _effects(table, indexes, header, source, ignore):
    # Compare each physical source record with its final multiplicity, even after a chain of joins.
    counts = Counter(indexes)
    if not any(n > 1 for k, n in counts.items() if k is not None) and len(counts) - (None in counts) == len(table.rows):
        return []
    effects = []
    for col, name in header:
        if table.columns[col] in ignore:
            continue
        before = repeated = omitted = Decimal(0)
        seen = False
        missing = 0
        for i, row in enumerate(table.rows):
            if row[col] is None:
                missing += 1
                continue
            value = number(row[col])
            if value is None:
                break
            seen = True
            before += value
            if counts[i]:
                repeated += (counts[i] - 1) * value
            else:
                omitted += value
        else:
            if seen:
                effects.append(dict(source=source, column=name, missing=missing,
                                    before=show_num(before), after=show_num(before+repeated-omitted),
                                    repeated=show_num(repeated), omitted=show_num(omitted)))
    return effects


@dataclass
class JoinResult:
    fields: list
    links: list
    rows: list
    effects: list
    repeats: bool
    blocked: str | None = None
    incomparable: tuple = ()

    @property
    def columns(self):
        return [s["name"] for s in self.fields]

    def public(self, *, details=False, offset=0, limit=12):
        if not (0 <= offset <= MAX_ROWS and 1 <= limit <= 25):
            raise ValueError("Выбери доступную страницу.")
        visible, size = [], 0
        if details and not self.blocked:
            for row in self.rows[offset:offset+limit]:
                record = [text(value) for value in row]
                size += sum(5 + (len(v.encode()) if v is not None else 0) for v in record)
                if size > MAX_PAGE_BYTES:
                    if not visible:
                        raise ValueError("Слишком широкая строка. Выбери меньше полей.")
                    break
                visible.append(record)
        end = offset + len(visible)
        return dict(columns=self.columns, fields=self.fields, links=self.links, rows=visible, blocked=self.blocked,
                    row_count=self.links[-1]["output"], repeats=self.repeats,
                    next=end if visible and end < len(self.rows) else None,
                    incomparable=list(self.incomparable),
                    effects=self.effects if details and not self.blocked else [])


def combine(tables, links, *, selected=None, renamed=None):
    """Use a tree rooted in source 0. No joined cell is materialized until cardinalities are bounded."""
    tables = list(tables)
    if not 1 <= len(links) <= MAX_LINKS or len(tables) != len(links)+1:
        raise ValueError("Соедини от двух до восьми таблиц в одну схему.")
    if (sum(len(t.rows) for t in tables) > MAX_INPUT_ROWS or
            sum(len(t.columns)*len(t.rows) for t in tables) > MAX_INPUT_CELLS):
        raise ValueError("Выбрано слишком много входных строк или ячеек.")
    for t in tables:
        if (not t.columns or len(t.columns) > MAX_COLUMNS or
                len({k.casefold() for k in t.columns}) != len(t.columns) or
                any(len(r) != len(t.columns) for r in t.rows)):
            raise ValueError("Проверь структуру исходных таблиц.")
    with localcontext() as ctx:
        ctx.prec = 96
        incomparable = []
        for i, t in enumerate(tables):
            units = [j for j, k in enumerate(t.columns) if k.strip().casefold() in CONTEXT]
            if units and t.rows:
                context = _key(t.rows[0], units)
                if not context or any(_key(r, units) != context for r in t.rows):
                    incomparable.append(i)
        trail = [(i,) for i in range(len(tables[0].rows))]
        linked, stats, computed = [0], [], {}
        ignore = defaultdict(set)
        for link in links:
            info, trail = _connect(tables, linked, trail, link, computed)
            stats.append(info)
            if trail is None:
                return JoinResult([], stats, [], [], True, "rows")
            linked.append(link.child)
            ignore[link.parent].update(k.left for k in link.keys)
            ignore[link.child].update(k.right for k in link.keys)
        fields, projection = _projection(tables, selected or {}, renamed or {}, computed)
        if not trail:
            return JoinResult(fields, stats, [], [], False, "empty")
        if len(trail) * len(fields) > MAX_CELLS:
            return JoinResult(fields, stats, [], [], False, "cells")
        pos = {k: i for i, k in enumerate(linked)}
        access = [(pos[i], tables[i].rows, col) for i, col in projection]
        size = 0
        output = []
        for path in trail:
            row = tuple(None if path[p] is None else rows[path[p]][col] for p, rows, col in access)
            size += sum(len(v.encode()) if isinstance(v, str) else 1 if v is None else 16 for v in row)
            if size > MAX_OUTPUT_BYTES:
                return JoinResult(fields, stats, [], [], False, "bytes")
            output.append(row)
        effects = []
        repeats = False
        for i, table in enumerate(tables):
            indexes = [path[pos[i]] for path in trail]
            chosen = [(col, f["name"]) for (src, col), f in zip(projection, fields, strict=True) if src == i]
            impact = _effects(table, indexes, chosen, i, ignore[i])
            duplicated = len(indexes) - indexes.count(None) > len(set(indexes) - {None})
            if duplicated and (i == 0 or impact):
                repeats = True
            if i not in incomparable:
                effects.extend(impact)
        return JoinResult(fields, stats, output, effects, repeats, incomparable=tuple(incomparable))
