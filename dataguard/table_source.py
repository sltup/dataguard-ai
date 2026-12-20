"""Read metadata and bounded samples from a user-configured database."""

import hashlib
import json
import os
import re
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from importlib import import_module

from .accounting import analyze_sheet, detect_sheet
from .analytics import MAX_COLUMNS, TEXT_LIMIT, build_report, kind
from .column_roles import BASE_CURRENCY
from .excel_source import MAX_ROWS as EXCEL_ROW_LIMIT, open_sandbox
from .monthly_cohort import summarize_cohort
from .monthly_reporting import month_end, summarize_monthly
from .portfolio_risk import PORTFOLIO_FIELDS, PORTFOLIO_ROW_LIMIT, portfolio_field_issues, summarize_portfolio_risk
from .psk import check_mart_psk
from .relational import SourceInputError, is_relational, relational_reader, validate_dialect, validate_filename
from .schema_assistant import resolve_roles
from .table_checks import TableCheck, daily_select, parse_profiles, quote_identifier, summarize_profiles


DEFAULT_PORTS = {
    "postgres": 5432, "greenplum": 5432, "impala": 21050, "mysql": 3306,
    "mariadb": 3306, "mssql": 1433, "oracle": 1521, "sqlalchemy": None,
}
TABLE_LIMIT = 250
SAMPLE_LIMIT = 1000
MONTHLY_ENGINES = {"postgres", "greenplum", "impala", "duckdb"}
COHORT_CLIENT_LIMIT = 5000
BACKGROUND_COHORT_LIMIT = 100000
INTERACTIVE_QUERY_SECONDS = 15
BACKGROUND_QUERY_SECONDS = 45
MAX_DISTRIBUTED_FIELDS = 2048
INTERACTIVE_IMPALA_SCAN_BYTES = 256 * 1024 ** 2
BACKGROUND_IMPALA_SCAN_BYTES = 4 * 1024 ** 3


def text_field(data, key, maximum=128, *, strip=True):
    value = data.get(key)
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.strip() or "\0" in value:
        raise ValueError(f"Укажи поле «{key}».")
    return value.strip() if strip else value


def validate_connection(data):
    engine = data.get("engine")
    if not isinstance(engine, str) or (engine not in DEFAULT_PORTS and engine != "sqlite"):
        raise ValueError("Выбери поддерживаемый движок.")
    label = text_field(data, "label")
    attributes = {"label": label}
    if data.get("project") not in (None, ""):
        attributes["project"] = text_field(data, "project")
    if engine == "sqlite":
        filename = validate_filename(text_field(data, "database", 255))
        return {**attributes, "engine": engine, "database": filename, "schema": "main"}

    host = text_field(data, "host", 253)
    if not re.fullmatch(r"[a-zA-Z0-9._:-]+", host):
        raise ValueError("Введи имя или IP-адрес хоста.")
    tls = data.get("tls", True)
    if type(tls) is not bool:
        raise ValueError("Укажи режим TLS.")
    port = data.get("port", DEFAULT_PORTS[engine])
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Порт должен быть от 1 до 65535.")

    auth = data.get("auth", "NOSASL") if engine == "impala" else "PASSWORD"
    if engine == "impala" and auth not in ("NOSASL", "LDAP", "GSSAPI"):
        raise ValueError("Выбери режим аутентификации Impala.")
    if auth == "LDAP" and not tls:
        raise ValueError("Для Impala с LDAP включи TLS.")
    schema = None
    if engine in {"postgres", "greenplum", "impala"} or data.get("schema") not in (None, ""):
        schema = text_field(data, "schema", strip=False)
    if engine == "impala":
        quote_identifier(schema, "`")
    profile = {
        **attributes,
        "engine": engine,
        "host": host,
        "port": port,
        "database": text_field(data, "database") if engine != "impala" else schema,
        "schema": schema,
        "username": text_field(data, "username"),
        "tls": tls,
        "auth": auth,
    }
    if engine == "sqlalchemy":
        profile["dialect"] = validate_dialect(text_field(data, "dialect"))
    return profile


def open_source(profile, password, *, query_seconds=INTERACTIVE_QUERY_SECONDS):
    if profile["engine"] == "duckdb":
        return open_sandbox(profile["_sandbox_path"], read_only=True)
    if profile["engine"] != "impala":
        # The host, dbname, and user are libpq arguments, not a user-supplied DSN.
        driver = import_module("psycopg2")
        connection = driver.connect(
            host=profile["host"], port=profile["port"], dbname=profile["database"],
            user=profile["username"], password=password, connect_timeout=7,
            sslmode="verify-full" if profile["tls"] else "disable",
            options=(f"-c statement_timeout={query_seconds * 1000} -c lock_timeout=5000 "
                     "-c default_transaction_read_only=on"),
        )
        return connection

    auth = profile["auth"]
    driver = import_module("impala.dbapi")
    return driver.connect(
        host=profile["host"], port=profile["port"], database=profile["schema"],
        timeout=query_seconds + 5,
        auth_mechanism=auth, user=profile["username"], password=password if auth == "LDAP" else None,
        use_ssl=profile["tls"], verify_cert=profile["tls"],
        ca_cert=os.environ.get("DATAGUARD_IMPALA_CA_CERT") if profile["tls"] else None,
        kerberos_service_name=os.environ.get("DATAGUARD_IMPALA_KERBEROS_SERVICE", "impala"),
        retries=0,
    )


READ_FAILURES = {
    "permission": "У учётной записи нет права SELECT на таблицу.",
    "timeout": "Запрос превысил лимит времени. Сузь окно дат или проверь загрузку кластера.",
    "lock": "Витрина занята блокировкой. Повтори проверку после завершения загрузки.",
    "memory": "Хранилищу не хватило памяти для считывания. Сузь окно или выбери сегмент.",
    "scan_limit": "Impala исчерпала лимит чтения. Сузь окно дат или выбери меньшую партицию.",
    "admission": "Запрос Impala не дождался места в очереди кластера. Проверь загрузку пула.",
    "unavailable": "Проверь доступ к кластеру, учётные данные, TLS и права чтения.",
}


class SourceError(RuntimeError):
    """Report a source failure without leaking driver diagnostics."""

    def __init__(self, message, *, code="unavailable"):
        super().__init__(message)
        self.code = code


@contextmanager
def source_cursor(profile, password, *, query_seconds=INTERACTIVE_QUERY_SECONDS):
    if profile["auth"] == "LDAP" and not password:
        raise ValueError("Для LDAP введи пароль от кластера.")
    try:
        with closing(open_source(profile, password, query_seconds=query_seconds)) as connection, closing(connection.cursor()) as cursor:
            yield cursor
    except (ImportError, SourceInputError):
        raise
    except Exception as error:
        code = {"42501": "permission", "57014": "timeout", "55P03": "lock", "53200": "memory"}.get(
            getattr(error, "pgcode", None))
        if not code and profile["engine"] == "impala":
            # Never include the raw driver message in a response or observation.
            reason = str(error).casefold()
            if "scan bytes limit" in reason or "scan_bytes_limit" in reason:
                code = "scan_limit"
            elif "admission" in reason and ("timed out" in reason or "timeout" in reason):
                code = "admission"
            elif "execution time limit" in reason or "exec_time_limit_s" in reason:
                code = "timeout"
            elif "memory limit exceeded" in reason:
                code = "memory"
        code = code or ("timeout" if isinstance(error, TimeoutError) else "unavailable")
        raise SourceError(READ_FAILURES[code], code=code) from error


def identifier(value, engine):
    if engine == "impala":
        return quote_identifier(value, "`")
    if not value or "\0" in value:
        raise ValueError("Имя таблицы или колонки некорректно.")
    return '"' + value.replace('"', '""') + '"'


def execute(cursor, engine, sql, parameters=None, *, query_seconds=INTERACTIVE_QUERY_SECONDS):
    if engine == "impala":
        args = (sql,) if parameters is None else (sql, parameters)
        fallback = INTERACTIVE_IMPALA_SCAN_BYTES if query_seconds <= INTERACTIVE_QUERY_SECONDS else BACKGROUND_IMPALA_SCAN_BYTES
        configured = os.environ.get("DATAGUARD_IMPALA_SCAN_BYTES")
        if configured is not None and (not configured.isascii() or not configured.isdecimal()
                                       or len(configured) > 19 or not 1 <= int(configured) < 2 ** 63):
            raise SourceInputError("DATAGUARD_IMPALA_SCAN_BYTES должен содержать положительный лимит в байтах.")
        configuration = {"EXEC_TIME_LIMIT_S": str(query_seconds), "SCAN_BYTES_LIMIT": configured or str(fallback)}
        if pool := os.environ.get("DATAGUARD_IMPALA_REQUEST_POOL"):
            configuration["REQUEST_POOL"] = pool
        cursor.execute(*args, configuration=configuration)
    elif parameters is None:
        cursor.execute(sql)
    else:
        cursor.execute(sql, parameters)


class NativeReader:
    def __init__(self, cursor, engine, schema, query_seconds=INTERACTIVE_QUERY_SECONDS):
        self.cursor = cursor
        self.engine = engine
        self.schema = schema
        self.query_seconds = query_seconds

    def tables(self, limit):
        if self.engine == "impala":
            execute(self.cursor, self.engine, f"SHOW TABLES IN {identifier(self.schema, self.engine)}")
        else:
            parameter = "?" if self.engine == "duckdb" else "%s"
            execute(self.cursor, self.engine, f"""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = {parameter}
                ORDER BY table_name LIMIT {parameter}
            """, (self.schema, limit))
        return self.cursor.fetchmany(limit)

    def columns(self, table):
        return read_columns(self.cursor, self.engine, self.schema, table)

    def unprofiled(self, columns):
        return unprofiled_columns(columns, self.engine)

    def sample(self, table, columns, limit, unprofiled):
        relation = self.relation(table)
        fields = ", ".join(projections(columns, self.engine, unprofiled))
        execute(self.cursor, self.engine, f"SELECT {fields} FROM {relation} LIMIT {limit}")
        return self.cursor.fetchmany(limit)

    def history(self, table, columns, spec):
        query = daily_select(spec, self.relation(table), lambda column: identifier(column, self.engine))
        execute(self.cursor, self.engine, query, query_seconds=self.query_seconds)
        return self.cursor.fetchmany(spec.history_days + 2)

    def relation(self, table):
        return f"{identifier(self.schema, self.engine)}.{identifier(table, self.engine)}"


@contextmanager
def source_reader(profile, password, *, query_seconds=INTERACTIVE_QUERY_SECONDS):
    if is_relational(profile["engine"]):
        try:
            with relational_reader(profile, password) as reader:
                yield reader
        except (ImportError, SourceInputError):
            raise
        except Exception as error:
            raise SourceError("Проверь драйвер, доступ к БД, TLS и права чтения.") from error
    else:
        deadline = {"query_seconds": query_seconds} if query_seconds != INTERACTIVE_QUERY_SECONDS else {}
        with source_cursor(profile, password, **deadline) as cursor:
            yield NativeReader(cursor, profile["engine"], profile["schema"], query_seconds)


def list_tables(profile, password):
    with source_reader(profile, password) as reader:
        rows = reader.tables(TABLE_LIMIT + 1)
    return {"tables": [row[0] for row in rows[:TABLE_LIMIT]], "limited": len(rows) > TABLE_LIMIT}


def rule_columns(metadata):
    return [{"name": n, "type": t} for n, t in metadata if len(t) <= 128 and len(n) <= 256]


def read_columns(cursor, engine, schema, table):
    if engine == "impala":
        query = f"DESCRIBE {identifier(schema, engine)}.{identifier(table, engine)}"
        execute(cursor, engine, query)
        columns = []
        for name, data_type, *_ in cursor.fetchmany(MAX_DISTRIBUTED_FIELDS):
            if not name or not data_type or name.startswith("#"):
                break
            columns.append((name, data_type))
        return columns

    parameter = "?" if engine == "duckdb" else "%s"
    execute(cursor, engine, f"""
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = {parameter} AND table_name = {parameter}
        ORDER BY ordinal_position LIMIT {parameter}
    """, (schema, table, MAX_DISTRIBUTED_FIELDS if engine == "greenplum" else MAX_COLUMNS + 1))
    return [(name, data_type) for name, data_type in cursor.fetchall()]


def unprofiled_columns(columns, engine):
    if engine != "impala":
        return set()
    return {name for name, data_type in columns if re.match(r"^(array|map|struct)\s*<", data_type.strip(), re.I)}


def projections(columns, engine, unprofiled):
    cast = "STRING" if engine == "impala" else "TEXT"
    expressions = []
    for name, data_type in columns:
        field = identifier(name, engine)
        category = kind(data_type)
        if name in unprofiled:
            expressions.append("CAST(NULL AS INT)")
        elif category == "text":
            expressions.append(f"SUBSTR(CAST({field} AS {cast}), 1, {TEXT_LIMIT + 1})")
        elif category == "opaque":
            expressions.append(f"CASE WHEN {field} IS NULL THEN NULL ELSE 1 END")
        else:
            expressions.append(field)
    return expressions


def profile_table(profile, password, table, limit, *, role_advisor=None):
    if type(limit) is not int or not 1 <= limit <= SAMPLE_LIMIT:
        raise ValueError(f"Размер выборки должен быть от 1 до {SAMPLE_LIMIT} строк.")
    with source_reader(profile, password) as reader:
        schema = reader.schema
        metadata = reader.columns(table)
        columns = metadata[:MAX_COLUMNS]
        layout = detect_sheet(columns) if profile["engine"] == "duckdb" else None
        read_limit = EXCEL_ROW_LIMIT if layout else limit
        if columns:
            unprofiled = reader.unprofiled(columns)
            rows = reader.sample(table, columns, read_limit + 1, unprofiled)
    if not metadata:
        raise ValueError("Таблица не найдена в указанной схеме или недоступна для чтения.")

    report = build_report(columns, rows, limit, table, unprofiled=unprofiled)
    if role_advisor is not None:
        roles, status = resolve_roles(columns, rows[:limit], report, allow_accounting=profile["engine"] == "duckdb",
                                      known_layout=layout is not None, advisor=role_advisor)
        if roles["bank"] or roles["time"]:
            report = build_report(columns, rows, limit, table, unprofiled=unprofiled,
                                  bank_roles=roles["bank"], time_roles=roles["time"])
        if roles["accounting"] and (layout := detect_sheet(columns, roles["accounting"])) is not None:
            if len(rows) > read_limit:
                read_limit = EXCEL_ROW_LIMIT
                with source_reader(profile, password) as reader:
                    rows = reader.sample(table, columns, read_limit + 1, unprofiled)
        report["role_resolution"] = {
            "status": status, "bindings": [{"column": name, "scope": scope, "role": role}
                                           for scope, fields in roles.items() for name, role in fields.items()],
        }
    if layout is not None:
        report.update(analyze_sheet(layout, columns, rows[:read_limit], complete=len(rows) <= read_limit))
    product = report["product"]
    psk = check_mart_psk(product, columns, rows[:limit])
    if psk is not None:
        report["psk"] = psk
    qualified_name = f"{schema}.{table}" if schema else table
    product_id = product.get("product_id")
    if product_id is not None:
        status = "identified"
    elif product["id"] in {"unknown", "mixed"}:
        status = "needs_review"
    else:
        status = "family_inferred"
    return {
        "table": qualified_name,
        "base_currency": BASE_CURRENCY,
        "mart": {"name": qualified_name, "product_id": product_id, "status": status},
        **({"rule_columns": rule_columns(metadata)}
           if profile["engine"] in ("impala", "greenplum") else {}),
        "column_limit": MAX_COLUMNS,
        "columns_limited": len(metadata) > MAX_COLUMNS,
        "monthly_reporting": {
            "supported": profile["engine"] in MONTHLY_ENGINES,
            "schema_issues": monthly_schema_issues(profile["engine"], columns)
            if profile["engine"] in MONTHLY_ENGINES else [],
        },
        "portfolio_risk": {
            "supported": profile["engine"] in MONTHLY_ENGINES
            and (product["id"] == "loans" or bool({"pd_12m", "lgd", "rwa"} & dict(columns).keys())),
            "schema_issues": portfolio_schema_issues(profile["engine"], columns),
        },
        **report,
    }


def profile_mart_history(
    profile, password, *, table, day_column, target, history_days=90, null_column=None, mean_column=None,
    background=False,
):
    if type(history_days) is not int or not 1 <= history_days <= 366:
        raise ValueError("Окно истории должно быть от 1 до 366 дней.")
    if type(target) is not date or target.toordinal() <= history_days:
        raise ValueError("Дата анализа слишком ранняя для выбранного окна.")

    engine = profile["engine"]
    seconds = BACKGROUND_QUERY_SECONDS if background else INTERACTIVE_QUERY_SECONDS
    with source_reader(profile, password, query_seconds=seconds) as reader:
        schema = reader.schema
        metadata = reader.columns(table)[:MAX_COLUMNS]
        columns = dict(metadata)
        day_type = columns.get(day_column, "").casefold()
        if day_type != "date" and kind(day_type) != "text":
            raise SourceInputError("Выбери колонку операционной даты типа DATE или строку формата YYYY-MM-DD.")
        if null_column and (null_column not in columns or kind(columns[null_column]) == "opaque"):
            raise SourceInputError("Выбери скалярную колонку для проверки доли NULL.")
        if mean_column and (mean_column not in columns or kind(columns[mean_column]) != "numeric"):
            raise SourceInputError("Выбери числовую колонку для сравнения среднего.")

        spec = TableCheck(
            table=f"{schema}.{table}" if schema else table, day_column=day_column, target=target, history_days=history_days,
            day_kind="date" if day_type == "date" else "iso-string",
            null_columns=(null_column,) if null_column else (),
            mean_columns=(mean_column,) if mean_column else (),
        )
        rows = reader.history(table, metadata, spec)

    if spec.day_kind == "iso-string":
        for raw_day, *_ in rows:
            try:
                if raw_day.strip() != date.fromisoformat(raw_day.strip()).isoformat():
                    raise ValueError
            except (ValueError, AttributeError) as error:
                raise ValueError("Колонка операционной даты должна содержать строки YYYY-MM-DD.") from error
        rows = [(raw_day.strip(), *values) for raw_day, *values in rows]
    profiles = parse_profiles(rows, spec)
    counts = []
    for offset in range(history_days + 1):
        day = spec.start + timedelta(days=offset)
        counts.append({"date": day.isoformat(), "rows": profiles[day][0] if day in profiles else 0})
    return {
        **summarize_profiles(spec, profiles, engine),
        "mart": spec.table,
        "day_column": day_column,
        "missing_target": target not in profiles,
        "daily_counts": counts,
    }


def temporal_schema_issues(engine, metadata):
    columns = {name: data_type.lower() for name, data_type in metadata}
    issues = []
    for field in ("date", "valid_from", "valid_to"):
        if columns.get(field) != "date":
            issues.append(f"{field} (DATE)")
    version_type = "timestamp" if engine == "impala" else "timestamp with time zone"
    for field in ("recorded_at", "superseded_at"):
        if columns.get(field) != version_type:
            issues.append(f"{field} ({version_type.upper()})")
    return issues


def monthly_schema_issues(engine, metadata):
    issues = temporal_schema_issues(engine, metadata)
    if kind(dict(metadata).get("client_id", "")) != "text":
        issues.append("client_id (строковый идентификатор)")
    return issues


def portfolio_schema_issues(engine, metadata):
    return temporal_schema_issues(engine, metadata) + portfolio_field_issues(metadata)


def snapshot_cutoff(engine, target, as_of):
    if engine not in MONTHLY_ENGINES:
        raise ValueError("Анализ среза доступен для PostgreSQL, Greenplum, Impala и импорта Excel.")
    if type(target) is not date:
        raise ValueError("Укажи бизнес-дату.")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("Укажи момент с часовым поясом.")
    # Compare maturity against the wall date in the supplied offset, then normalize for storage.
    if target > as_of.date():
        raise ValueError("Отчётная дата позже выбранного момента доступности.")
    try:
        return as_of.astimezone(timezone.utc)
    except OverflowError as error:
        raise ValueError("Момент доступности вне допустимого диапазона.") from error


def monthly_cutoff(engine, target, as_of):
    if type(target) is not date or target.year < 5 or target != month_end(target):
        raise ValueError("Укажи последний календарный день отчётного месяца.")
    return snapshot_cutoff(engine, target, as_of)


def snapshot_bindings(engine, as_of, **dates):
    keys = [*dates, "as_of"]
    if engine == "duckdb":
        return {**dates, "as_of": as_of}, {key: f"${key}" for key in keys}
    placeholders = {key: f"%({key})s" for key in keys}
    if engine == "impala":
        parameters = {name: value.isoformat() for name, value in dates.items()}
        parameters["as_of"] = as_of.replace(tzinfo=None).isoformat(" ", timespec="microseconds")
        for key in dates:
            placeholders[key] = "CAST(" + placeholders[key] + " AS DATE)"
        placeholders["as_of"] = "CAST(" + placeholders["as_of"] + " AS TIMESTAMP)"
        return parameters, placeholders
    return {**dates, "as_of": as_of}, placeholders


def holding_at(qdate, qfrom, qto, qrecorded, qsuperseded, cutoff):
    return f"""
        {qfrom} <= {qdate} AND ({qto} IS NULL OR {qdate} < {qto})
        AND {qrecorded} <= {cutoff} AND ({qsuperseded} IS NULL OR {cutoff} < {qsuperseded})
    """


def read_monthly_rows(
    profile, password, table, metric, start, target, as_of, limit, client_id=None,
    *, query_seconds=INTERACTIVE_QUERY_SECONDS, include_client=False,
):
    engine = profile["engine"]
    schema = profile["schema"]
    parameters, placeholders = snapshot_bindings(engine, as_of, start=start, target=target)
    start_param, target_param, cutoff = (placeholders[name] for name in ("start", "target", "as_of"))
    client_param = "$client" if engine == "duckdb" else "%(client)s"
    with source_cursor(profile, password, query_seconds=query_seconds) as cursor:
        reader = NativeReader(cursor, engine, schema)
        metadata = reader.columns(table)[:MAX_COLUMNS]
        issues = monthly_schema_issues(engine, metadata)
        if issues:
            raise SourceInputError("Для месячной витрины нужны поля: " + ", ".join(issues) + ".")
        if kind(dict(metadata).get(metric, "")) != "numeric":
            raise SourceInputError("Выбери числовой показатель из схемы витрины.")
        identifiers = [
            identifier(field, engine) for field in (
                "date", "valid_from", "valid_to", "recorded_at", "superseded_at", "client_id", metric,
            )
        ]
        relation = reader.relation(table)
        if engine != "duckdb":
            identifiers = [field.replace("%", "%%") for field in identifiers]
            relation = relation.replace("%", "%%")
        qdate, qfrom, qto, qrecorded, qsuperseded, qclient, qmetric = identifiers
        if client_id is None:
            fields = f"""
                COUNT(CASE WHEN {qdate} = {start_param} THEN 1 END),
                COUNT(CASE WHEN {qdate} = {target_param} THEN 1 END),
                MAX(CASE WHEN {qdate} = {start_param} THEN {qmetric} END),
                MAX(CASE WHEN {qdate} = {target_param} THEN {qmetric} END)
            """
            filter_rows = f"{qclient} IS NOT NULL AND {qdate} IN ({start_param}, {target_param})"
            tail = f"GROUP BY {qclient}"
            if include_client:
                text_type = "STRING" if engine == "impala" else "TEXT"
                client_text = f"CAST({qclient} AS {text_type})"
                fields += f", CASE WHEN LENGTH({client_text}) <= 128 THEN {client_text} END"
                tail += f" ORDER BY {qclient}"
        else:
            parameters["client"] = client_id
            fields = f"{qdate}, {qmetric}"
            filter_rows = f"{qclient} = {client_param} AND {qdate} BETWEEN {start_param} AND {target_param}"
            tail = f"ORDER BY {qdate}"
        sql = f"""
            SELECT {fields}
            FROM {relation}
            WHERE {filter_rows}
              AND {holding_at(qdate, qfrom, qto, qrecorded, qsuperseded, cutoff)}
            {tail} LIMIT {limit}
        """
        execute(cursor, engine, sql, parameters, query_seconds=query_seconds)
        return cursor.fetchmany(limit)


def profile_monthly_reporting(
    profile, password, *, table, client_id, metric, target, as_of, history_months=24,
):
    if type(history_months) is not int or not 12 <= history_months <= 36:
        raise ValueError("Окно истории должно быть от 12 до 36 месяцев.")
    as_of = monthly_cutoff(profile["engine"], target, as_of)
    if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > 128 or "\0" in client_id:
        raise ValueError("Укажи идентификатор клиента длиной от 1 до 128 символов.")
    limit = 2 * (history_months + 1) + 1
    rows = read_monthly_rows(
        profile, password, table, metric, month_end(target, history_months), target, as_of, limit, client_id,
    )
    if len(rows) == limit:
        raise ValueError("Слишком много строк для одного клиента. Проверь зерно и перекрытие версий.")
    if any(parsed != month_end(parsed) for parsed in (date.fromisoformat(str(row[0])) for row in rows)):
        raise ValueError("В месячной витрине поле date должно содержать только даты закрытия месяца.")
    return {
        "mart": f"{profile['schema']}.{table}", "date": target.isoformat(), "as_of": as_of.isoformat(), "metric": metric,
        **summarize_monthly(rows, target, history_months),
    }


def profile_monthly_cohort(profile, password, *, table, metric, target, as_of, background=False, detail_writer=None):
    as_of = monthly_cutoff(profile["engine"], target, as_of)
    previous = month_end(target, 1)
    limit = BACKGROUND_COHORT_LIMIT if background else COHORT_CLIENT_LIMIT
    query_seconds = BACKGROUND_QUERY_SECONDS if background else INTERACTIVE_QUERY_SECONDS
    rows = read_monthly_rows(
        profile, password, table, metric, previous, target, as_of, limit + 1, query_seconds=query_seconds,
        include_client=detail_writer is not None,
    )
    if len(rows) > limit:
        if background:
            raise SourceInputError("В витрине больше 100 000 клиентов. Выбери представление по одному сегменту.")
        raise SourceInputError("В витрине больше 5 000 клиентов. Запусти фоновый анализ или выбери сегмент.")
    if detail_writer is not None and any(row[4] is None for row in rows):
        raise SourceInputError("Для выгрузки Parquet длина client_id должна быть не больше 128 символов.")
    return {
        "mart": f"{profile['schema']}.{table}", "metric": metric, "date": target.isoformat(),
        "previous_date": previous.isoformat(), "as_of": as_of.isoformat(),
        **summarize_cohort(rows, detail_writer=detail_writer),
    }


def profile_portfolio_risk(profile, password, *, table, target, as_of):
    return portfolio_snapshot(profile, password, table, target, as_of, capture=False)


def capture_portfolio(profile, password, *, table, target, as_of):
    return portfolio_snapshot(profile, password, table, target, as_of, capture=True)


def portfolio_snapshot(profile, password, table, target, as_of, *, capture):
    engine, schema = profile["engine"], profile["schema"]
    as_of = snapshot_cutoff(engine, target, as_of)
    parameters, placeholders = snapshot_bindings(engine, as_of, target=target)
    cutoff, target_param = placeholders["as_of"], placeholders["target"]
    with source_cursor(profile, password, query_seconds=BACKGROUND_QUERY_SECONDS) as cursor:
        reader = NativeReader(cursor, engine, schema)
        metadata = reader.columns(table)[:MAX_COLUMNS]
        issues = portfolio_schema_issues(engine, metadata)
        if issues:
            raise SourceInputError("Для контроля портфеля нужны поля: " + ", ".join(issues) + ".")
        fields = [name for name in PORTFOLIO_FIELDS if name in dict(metadata)]
        version_fields = ("date", "valid_from", "valid_to", "recorded_at", "superseded_at")
        selected = [*fields, *version_fields] if capture else fields
        projection = ", ".join(identifier(field, engine) for field in selected)
        qdate, qfrom, qto, qrecorded, qsuperseded = [identifier(field, engine) for field in version_fields]
        relation = reader.relation(table)
        if engine != "duckdb":
            relation = relation.replace("%", "%%")
        result_limit = PORTFOLIO_ROW_LIMIT + 1
        sql = f"""
            SELECT {projection}
            FROM {relation}
            WHERE {qdate} = {target_param}
              AND {holding_at(qdate, qfrom, qto, qrecorded, qsuperseded, cutoff)}
            LIMIT {result_limit}
        """
        execute(cursor, engine, sql, parameters, query_seconds=BACKGROUND_QUERY_SECONDS)
        rows = cursor.fetchmany(result_limit)
    if len(rows) >= result_limit:
        raise SourceInputError("В срезе больше 100 000 позиций. Выбери представление по одному портфелю или сегменту.")
    report = {
        "kind": "portfolio-risk", "mart": f"{schema}.{table}", "date": target.isoformat(), "as_of": as_of.isoformat(),
        **summarize_portfolio_risk(dict(zip(fields, row[:len(fields)], strict=True)) for row in rows),
    }
    if not capture:
        return report
    # A later supersession does not alter what was available at this cutoff.
    digest = hashlib.sha256(json.dumps(selected[:-1]).encode())
    row_hashes = (hashlib.sha256(json.dumps(row[:-1], default=str).encode()).digest() for row in rows)
    for row_hash in sorted(row_hashes):
        digest.update(row_hash)
    return {"report": report, "input_sha256": digest.hexdigest()}
