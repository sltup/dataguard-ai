"""Profile daily table partitions and compare the latest metrics with history."""

import argparse
import json
import math
import os
import re
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from importlib import import_module
from statistics import median


ENGINES = ("greenplum", "impala", "hive")


@dataclass(frozen=True)
class TableCheck:
    table: str
    day_column: str
    target: date
    history_days: int = 90
    day_kind: str = "date"
    alpha: float = 0.05
    null_columns: tuple[str, ...] = ()
    mean_columns: tuple[str, ...] = ()
    same_weekday: bool = False

    @property
    def start(self):
        try:
            return self.target - timedelta(days=self.history_days)
        except OverflowError as error:
            raise ValueError("history range exceeds the supported calendar") from error


def quote_identifier(value, quote):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("identifiers must contain only ASCII letters, digits and underscores")
    return f"{quote}{value}{quote}"


def profile_query(engine, spec):
    if not 1 <= spec.history_days <= 3660:
        raise ValueError("history-days must be between 1 and 3660")
    if not 0 < spec.alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    if spec.day_kind not in {"date", "iso-string"}:
        raise ValueError("day-kind must be date or iso-string")
    if engine not in ENGINES:
        raise ValueError("engine must be greenplum, impala or hive")

    quote = '"' if engine == "greenplum" else "`"
    table_parts = spec.table.split(".")
    if len(table_parts) > 2:
        raise ValueError("use table or schema.table")
    table = ".".join(quote_identifier(part, quote) for part in table_parts)
    return daily_select(spec, table, lambda column: quote_identifier(column, quote))


def daily_select(spec, relation, quote_column):
    day = quote_column(spec.day_column)
    columns = [day, "COUNT(*)"]
    columns.extend(f"COUNT({quote_column(column)})" for column in spec.null_columns)
    columns.extend(f"AVG({quote_column(column)})" for column in spec.mean_columns)
    literal = "DATE " if spec.day_kind == "date" else ""
    return (
        f"SELECT {', '.join(columns)}\n"
        f"FROM {relation}\n"
        f"WHERE {day} >= {literal}'{spec.start.isoformat()}'\n"
        f"  AND {day} <= {literal}'{spec.target.isoformat()}'\n"
        f"GROUP BY {day}"
    )


def parse_profiles(rows, spec):
    profiles = {}
    split = 2 + len(spec.null_columns)
    expected_columns = split + len(spec.mean_columns)
    for row in rows:
        day = row[0] if type(row[0]) is date else date.fromisoformat(row[0])
        if len(row) != expected_columns or not spec.start <= day <= spec.target or day in profiles:
            raise ValueError("unexpected daily profile returned by the database")
        count = int(row[1])
        if count <= 0:
            raise ValueError("database returned an invalid group size")
        null_rates = [(count - int(non_null)) / count for non_null in row[2:split]]
        means = [float(value) if value is not None else None for value in row[split:]]
        profiles[day] = [count, *null_rates, *means]
    return profiles


def score_metric(metric, observed, historical):
    signal = {
        "metric": metric,
        "observed": observed if observed is not None and math.isfinite(observed) else None,
        "baseline_median": None,
        "calibration_days": 0,
        "p_value": None,
        "status": "unavailable",
    }
    if signal["observed"] is None:
        return signal

    signal["status"] = "insufficient_history"
    training_days = len(historical) // 3
    if training_days < 10:
        return signal

    center = median(historical[:training_days])
    calibration = historical[training_days:]
    distance = abs(observed - center)
    at_least_as_far = sum(abs(value - center) >= distance for value in calibration)
    signal.update(
        baseline_median=center,
        calibration_days=len(calibration),
        p_value=(1 + at_least_as_far) / (1 + len(calibration)),
    )
    return signal


def check_table(connection, engine, spec):
    query = profile_query(engine, spec)
    with closing(connection.cursor()) as cursor:
        cursor.execute(query)
        profiles = parse_profiles(cursor.fetchall(), spec)
    return summarize_profiles(spec, profiles, engine)


def summarize_profiles(spec, profiles, engine):
    labels = [
        "row_count",
        *(f"null_rate:{column}" for column in spec.null_columns),
        *(f"mean:{column}" for column in spec.mean_columns),
    ]
    empty = [0, *([None] * (len(labels) - 1))]
    observed = profiles.get(spec.target, empty)
    history = []
    for offset in range(spec.history_days):
        day = spec.start + timedelta(days=offset)
        if not spec.same_weekday or day.weekday() == spec.target.weekday():
            history.append(profiles.get(day, empty))

    signals = []
    for index, label in enumerate(labels):
        values = [day[index] for day in history if day[index] is not None and math.isfinite(day[index])]
        if index == 0 and not any(values):
            values = []
        signal = score_metric(label, observed[index], values)
        if signal["p_value"] is not None and 1 / (1 + signal["calibration_days"]) <= spec.alpha:
            signal["status"] = "anomaly" if signal["p_value"] <= spec.alpha else "ok"
        signals.append(signal)

    statuses = {signal["status"] for signal in signals}
    status = "anomaly" if "anomaly" in statuses else "ok" if statuses == {"ok"} else "inconclusive"
    return {
        "engine": engine,
        "table": spec.table,
        "date": spec.target.isoformat(),
        "history_start": spec.start.isoformat(),
        "same_weekday": spec.same_weekday,
        "alpha_per_metric": spec.alpha,
        "status": status,
        "signals": signals,
    }


def connect_hive():
    config = {
        "host": os.environ.get("DATAGUARD_HIVE_HOST"),
        "port": int(os.environ.get("DATAGUARD_HIVE_PORT", "10000")),
        "username": os.environ.get("DATAGUARD_HIVE_USER"),
        "database": os.environ.get("DATAGUARD_HIVE_DATABASE", "default"),
        "auth": os.environ.get("DATAGUARD_HIVE_AUTH", "NONE"),
    }
    if not config["host"] or not config["username"]:
        raise ValueError("set DATAGUARD_HIVE_HOST and DATAGUARD_HIVE_USER for HiveServer2")
    if config["auth"] == "KERBEROS":
        if not os.environ.get("DATAGUARD_HIVE_KERBEROS_SERVICE"):
            raise ValueError("set DATAGUARD_HIVE_KERBEROS_SERVICE for Kerberos")
        config["kerberos_service_name"] = os.environ["DATAGUARD_HIVE_KERBEROS_SERVICE"]
    if config["auth"] in {"LDAP", "CUSTOM"}:
        if not os.environ.get("DATAGUARD_HIVE_PASSWORD"):
            raise ValueError("set DATAGUARD_HIVE_PASSWORD for LDAP or CUSTOM authentication")
        config["password"] = os.environ["DATAGUARD_HIVE_PASSWORD"]
    quote_identifier(config["database"], "`")
    return import_module("pyhive.hive").Connection(**config)


def connect_impala():
    host = os.environ.get("DATAGUARD_IMPALA_HOST")
    if not host:
        raise ValueError("set DATAGUARD_IMPALA_HOST for the Impala coordinator")

    auth = os.environ.get("DATAGUARD_IMPALA_AUTH", "NOSASL").upper()
    if auth not in {"NOSASL", "LDAP", "GSSAPI"}:
        raise ValueError("Impala auth must be NOSASL, LDAP or GSSAPI")
    tls_setting = os.environ.get("DATAGUARD_IMPALA_TLS", "1")
    if tls_setting not in {"0", "1"}:
        raise ValueError("DATAGUARD_IMPALA_TLS must be 0 or 1")
    tls = tls_setting == "1"
    config = {
        "host": host,
        "port": int(os.environ.get("DATAGUARD_IMPALA_PORT", "21050")),
        "timeout": 10,
        "auth_mechanism": auth,
        "user": os.environ.get("DATAGUARD_IMPALA_USER"),
        "use_ssl": tls,
        "verify_cert": tls,
        "ca_cert": os.environ.get("DATAGUARD_IMPALA_CA_CERT"),
    }
    if auth == "LDAP":
        password = os.environ.get("DATAGUARD_IMPALA_PASSWORD")
        if not tls or not config["user"] or not password:
            raise ValueError("Impala LDAP requires TLS, DATAGUARD_IMPALA_USER and DATAGUARD_IMPALA_PASSWORD")
        config["password"] = password
    if auth == "GSSAPI":
        config["kerberos_service_name"] = os.environ.get("DATAGUARD_IMPALA_KERBEROS_SERVICE", "impala")
    return import_module("impala.dbapi").connect(**config)


def connect(engine):
    if engine == "impala":
        return connect_impala()
    if engine == "hive":
        return connect_hive()

    dsn = os.environ.get("DATAGUARD_GREENPLUM_DSN")
    if not dsn:
        raise ValueError("set DATAGUARD_GREENPLUM_DSN for the Greenplum coordinator")
    return import_module("psycopg2").connect(dsn, connect_timeout=10)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=ENGINES, required=True)
    parser.add_argument("--table", required=True)
    parser.add_argument("--day-column", required=True)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--day-kind", choices=("date", "iso-string"), default="date")
    parser.add_argument("--history-days", type=int, default=90)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--same-weekday", action="store_true")
    parser.add_argument("--null-column", action="append", default=[])
    parser.add_argument("--mean-column", action="append", default=[])
    args = parser.parse_args(argv)
    spec = TableCheck(
        table=args.table,
        day_column=args.day_column,
        target=args.date,
        day_kind=args.day_kind,
        history_days=args.history_days,
        alpha=args.alpha,
        same_weekday=args.same_weekday,
        null_columns=tuple(dict.fromkeys(args.null_column)),
        mean_columns=tuple(dict.fromkeys(args.mean_column)),
    )
    try:
        profile_query(args.engine, spec)
        with closing(connect(args.engine)) as connection:
            report = check_table(connection, args.engine, spec)
    except ImportError as error:
        print(f"Driver unavailable ({error.name}). See README.md.", file=sys.stderr)
        return 2
    except Exception as error:
        # Some drivers include connection strings or server details in error messages.
        print(f"Table check failed ({type(error).__name__}). Check connection settings and table schema.", file=sys.stderr)
        return 2

    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return {"ok": 0, "anomaly": 1, "inconclusive": 3}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
