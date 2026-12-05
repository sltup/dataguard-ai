"""Reconcile bitemporal contract balances with source-side partition fingerprints."""

import re
from collections import defaultdict
from contextlib import ExitStack
from decimal import Decimal, localcontext

from .analytics import kind
from .relational import SourceInputError
from .table_source import (
    BACKGROUND_QUERY_SECONDS,
    NativeReader,
    execute,
    holding_at,
    identifier,
    snapshot_bindings,
    snapshot_cutoff,
    source_cursor,
    temporal_schema_issues,
)


ENGINES = {"postgres", "greenplum", "impala", "duckdb"}
BUCKET_LIMIT = 8192
DETAIL_LIMIT = 5000
PREVIEW_LIMIT = 100
EXACT_NUMERIC = re.compile(r"(?:decimal|numeric)(?:\(\d+,\s*\d+\))?|(?:tinyint|smallint|integer|bigint|int[248]?)")


def decimal_text(value):
    plain = format(value, "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


class BalanceSlice:
    def __init__(self, cursor, engine, schema, table, fields, target, as_of):
        self.cursor = cursor
        self.engine = engine
        reader = NativeReader(cursor, engine, schema)
        metadata = reader.columns(table)
        types = {name: data_type.lower() for name, data_type in metadata}
        issues = temporal_schema_issues(engine, metadata)
        for field in ("key", "currency"):
            if kind(types.get(fields[field], "")) != "text":
                issues.append(fields[field] + " (строковое поле)")
        if not EXACT_NUMERIC.fullmatch(types.get(fields["amount"], "")):
            issues.append(fields["amount"] + " (целое число или DECIMAL)")
        if issues:
            raise SourceInputError("Для сверки проверь поля: " + ", ".join(issues) + ".")

        def q(name):
            quoted = identifier(name, engine)
            return quoted if engine == "duckdb" else quoted.replace("%", "%%")

        text_type = "STRING" if engine == "impala" else "VARCHAR"
        relation = f"{q(schema)}.{q(table)}"
        key, currency, amount = (q(fields[name]) for name in ("key", "currency", "amount"))
        temporal = [q(name) for name in ("date", "valid_from", "valid_to", "recorded_at", "superseded_at")]
        self.parameters, p = snapshot_bindings(engine, as_of, target=target)
        self.source = f"""
            WITH balances AS (
                SELECT CAST({key} AS {text_type}) AS contract_key,
                    UPPER(TRIM(CAST({currency} AS {text_type}))) AS ccy,
                    CAST({amount} AS DECIMAL(30, 6)) AS balance,
                    {amount} AS raw_balance
                FROM {relation}
                WHERE {temporal[0]} = {p["target"]} AND {holding_at(*temporal, p["as_of"])}
            ), fingerprints AS (
                SELECT ccy, contract_key, balance,
                    CASE WHEN contract_key IS NULL OR LENGTH(TRIM(contract_key)) = 0
                        OR ccy IS NULL OR LENGTH(ccy) <> 3
                        OR balance IS NULL OR balance <> raw_balance THEN NULL
                    ELSE MD5(contract_key) END AS key_hash
                FROM balances
            ), buckets AS (
                SELECT ccy, SUBSTR(key_hash, 1, 2) AS bucket, key_hash, contract_key, balance,
                    MD5(CONCAT(key_hash, CAST(
                        CAST(balance * 1000000 AS DECIMAL(36, 0)) AS {text_type}
                    ))) AS row_hash
                FROM fingerprints
            )
        """

    def query(self, sql, parameters=None):
        execute(self.cursor, self.engine, self.source + sql, parameters or self.parameters,
                query_seconds=BACKGROUND_QUERY_SECONDS)

    def summary(self):
        parts = []
        for offset in (1, 9, 17, 25):
            hex_part = f"SUBSTR(row_hash, {offset}, 8)"
            if self.engine == "impala":
                integer = f"CONV({hex_part}, 16, 10)"
            elif self.engine == "duckdb":
                integer = f"CAST(CONCAT('0x', {hex_part}) AS BIGINT)"
            else:
                integer = f"CAST(CAST(CONCAT('x', {hex_part}) AS BIT(32)) AS BIGINT)"
            parts.append(f"SUM(CAST({integer} AS DECIMAL(30, 0)))")
        fingerprints = ", ".join(parts)
        self.query(f"""
            SELECT ccy, bucket, COUNT(*), COUNT(DISTINCT contract_key), SUM(balance), {fingerprints}
            FROM buckets GROUP BY ccy, bucket LIMIT {BUCKET_LIMIT + 1}
        """)
        summary = self.cursor.fetchmany(BUCKET_LIMIT + 1)
        if len(summary) > BUCKET_LIMIT:
            raise SourceInputError("Слишком много валютных сегментов для сверки.")
        return {(ccy, bucket): tuple(values) for ccy, bucket, *values in summary}

    def details(self, mismatches):
        # Bucket values originate in SQL. Bind both parts as data to keep identifiers and inputs separate.
        markers = []
        parameters = dict(self.parameters)
        prefix, suffix = ("$", "") if self.engine == "duckdb" else ("%(", ")s")
        for index, (currency, bucket) in enumerate(sorted(mismatches)):
            c, b = f"c{index}", f"b{index}"
            parameters.update({c: currency, b: bucket})
            markers.append(f"(ccy = {prefix}{c}{suffix} AND bucket = {prefix}{b}{suffix})")
        where = " OR ".join(markers)
        self.query(f"""
            SELECT ccy, contract_key, balance FROM buckets
            WHERE {where} ORDER BY ccy, contract_key, balance LIMIT {DETAIL_LIMIT + 1}
        """, parameters)
        return self.cursor.fetchmany(DETAIL_LIMIT + 1)


def build_slice(stack, side, target, as_of):
    profile, password, table, fields = side
    engine = profile["engine"]
    cursor = stack.enter_context(source_cursor(profile, password, query_seconds=BACKGROUND_QUERY_SECONDS))
    if engine in {"postgres", "greenplum"}:
        execute(cursor, engine, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    elif engine == "duckdb":
        execute(cursor, engine, "BEGIN TRANSACTION")
    return BalanceSlice(cursor, engine, profile["schema"], table, fields, target, as_of)


def details_for(left, right, mismatches):
    side_rows = [source.details(mismatches) for source in (left, right)]
    row_count = sum(map(len, side_rows))
    if any(len(side) > DETAIL_LIMIT for side in side_rows):
        return [], row_count, True
    values = [defaultdict(list), defaultdict(list)]
    for data, rows in zip(values, side_rows, strict=True):
        for ccy, key, amount in rows:
            data[ccy, key].append(decimal_text(amount))
    first, second = values
    differences = [
        {"currency": ccy, "key": key, "left": first[ccy, key], "right": second[ccy, key]}
        for ccy, key in sorted(first.keys() | second.keys())
        if first.get((ccy, key), []) != second.get((ccy, key), [])
    ]
    return differences[:PREVIEW_LIMIT], row_count, len(differences) > PREVIEW_LIMIT


def reconcile(left, right, *, target, as_of):
    if any(side[0]["engine"] not in ENGINES for side in (left, right)):
        raise SourceInputError("Сверка доступна для PostgreSQL, Greenplum, Impala и импортированных книг Excel.")
    as_of = snapshot_cutoff(left[0]["engine"], target, as_of)
    with ExitStack() as stack:
        left, right = (build_slice(stack, side, target, as_of) for side in (left, right))
        first, second = left.summary(), right.summary()
        currencies = [defaultdict(Decimal), defaultdict(Decimal)]
        with localcontext() as context:
            context.prec = 64
            for currency_totals, summary in zip(currencies, (first, second), strict=True):
                for (ccy, bucket), metrics in summary.items():
                    if bucket is not None:
                        currency_totals[ccy] += metrics[2]
        left_totals, right_totals = currencies
        totals = [
            {"currency": ccy, "left": decimal_text(left_totals[ccy]), "right": decimal_text(right_totals[ccy])}
            for ccy in sorted(left_totals.keys() | right_totals.keys())
        ]
        mismatches = {key for key in first.keys() | second.keys()
                      if key[1] is not None and first.get(key) != second.get(key)}
        invalid = [sum(row[0] if bucket is None else row[0] - row[1]
                       for (_, bucket), row in summary.items()) for summary in (first, second)]
        counts = [sum(row[0] for row in summary.values()) for summary in (first, second)]
        differences, read, limited = [], 0, False
        if mismatches and len(mismatches) <= 128:
            differences, read, limited = details_for(left, right, mismatches)
        elif mismatches:
            limited = True
        unstable = bool(read) and any(source.engine == "impala" and source.summary() != original
                                      for source, original in ((left, first), (right, second)))
    if unstable:
        differences = []
        status = "source_changed"
    elif any(invalid):
        status = "invalid_keys"
    elif not any(counts):
        status = "empty"
    else:
        status = "differences" if mismatches else "match"
    return {
        "status": status, "date": target.isoformat(), "as_of": as_of.isoformat(), "totals": totals,
        "source_rows": counts, "invalid_rows": invalid, "mismatched_buckets": len(mismatches),
        "detail_rows_read": read, "differences": differences, "detail_limited": limited,
        "fingerprint_version": "balance-v1",
    }
