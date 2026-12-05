"""SQLAlchemy reader for relational sources outside the native adapters."""

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import mssql
from sqlalchemy.engine import URL
from sqlalchemy.exc import NoSuchModuleError, NoSuchTableError
from sqlalchemy.pool import NullPool

from .analytics import TEXT_LIMIT, kind


DIALECTS = {
    "mysql": "mysql+pymysql",
    "mariadb": "mariadb+pymysql",
    "mssql": "mssql+pyodbc",
    "oracle": "oracle+oracledb",
    "sqlite": "sqlite+pysqlite",
}


class SourceInputError(ValueError):
    """Invalid source settings with a message suitable for the user."""


def is_relational(engine):
    return engine in DIALECTS or engine == "sqlalchemy"


def validate_dialect(dialect):
    allowed = {value.strip() for value in os.environ.get("DATAGUARD_EXTRA_DIALECTS", "").split(",")}
    if not re.fullmatch(r"[a-z][a-z0-9_]*(\+[a-z0-9_]+)?", dialect):
        raise SourceInputError("Укажи диалект в формате backend+driver.")
    if dialect not in allowed or dialect.split("+")[0] in {"sqlite", "duckdb"}:
        raise SourceInputError("Диалект должен быть разрешён в DATAGUARD_EXTRA_DIALECTS.")
    return dialect


def validate_filename(filename):
    if filename in {".", ".."} or "/" in filename or "\\" in filename or "\0" in filename:
        raise SourceInputError("Укажи только имя файла SQLite из папки аккаунта.")
    return filename


def sqlite_path(profile):
    owner = profile.get("_owner", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", owner):
        raise SourceInputError("SQLite требует входа в аккаунт рабочего пространства.")
    root = Path(os.environ.get("DATAGUARD_SQLITE_ROOT", "var/sources")).expanduser().resolve()
    directory = root / owner
    path = (directory / validate_filename(profile["database"])).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise SourceInputError("Файл SQLite отсутствует в папке этого аккаунта.")
    return path


def sqlalchemy_engine(profile, password):
    engine = profile["engine"]
    options = {"poolclass": NullPool, "hide_parameters": True}
    if engine == "sqlite":
        path = sqlite_path(profile)
        return sa.create_engine(
            "sqlite+pysqlite://", creator=lambda: sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5),
            **options,
        )
    if engine == "oracle":
        import oracledb

        params = oracledb.ConnectParams(
            host=profile["host"], port=profile["port"], service_name=profile["database"],
            protocol="tcps" if profile["tls"] else "tcp", tcp_connect_timeout=7,
            ssl_server_dn_match=True, wallet_location=os.environ.get("DATAGUARD_ORACLE_WALLET"),
        )

        def connect_oracle():
            connection = oracledb.connect(user=profile["username"], password=password, params=params)
            connection.call_timeout = 15_000
            return connection

        return sa.create_engine("oracle+oracledb://", creator=connect_oracle, **options)

    query = {}
    if engine in {"mysql", "mariadb"}:
        options["connect_args"] = {"connect_timeout": 7, "read_timeout": 15, "write_timeout": 15}
        if profile["tls"]:
            options["connect_args"].update(ssl_verify_cert=True, ssl_verify_identity=True)
            if ca := os.environ.get("DATAGUARD_MYSQL_CA_CERT"):
                options["connect_args"]["ssl_ca"] = ca
        else:
            options["connect_args"]["ssl_disabled"] = True
    if engine == "mssql":
        query = {
            "driver": os.environ.get("DATAGUARD_ODBC_DRIVER", "ODBC Driver 18 for SQL Server"),
            "Encrypt": "yes" if profile["tls"] else "no",
            "TrustServerCertificate": "no",
        }
        options["connect_args"] = {"timeout": 7}

    dialect = validate_dialect(profile["dialect"]) if engine == "sqlalchemy" else DIALECTS[engine]
    url = URL.create(
        dialect, username=profile["username"], password=password, host=profile["host"],
        port=profile["port"], database=profile["database"], query=query,
    )
    try:
        return sa.create_engine(url, **options)
    except NoSuchModuleError as error:
        raise ImportError("SQLAlchemy dialect unavailable") from error


def column_type(native):
    if str(native).upper() == "DATE":
        return "date"
    if isinstance(native, sa.DateTime):
        return "timestamp"
    if isinstance(native, sa.Boolean):
        return "boolean"
    if isinstance(native, (sa.Integer, sa.Numeric)):
        return "numeric"
    if isinstance(native, (sa.String, sa.Uuid)):
        return "text"
    return str(native)


def relation_for(schema, table, columns):
    types = {
        "date": sa.Date(), "numeric": sa.Numeric(), "text": sa.String(),
        "timestamp": sa.DateTime(), "boolean": sa.Boolean(),
    }
    return sa.table(table, *(sa.column(name, types.get(data_type)) for name, data_type in columns), schema=schema)


def sample_statement(dialect, schema, table, columns, limit):
    relation = relation_for(schema, table, columns)
    selected = []
    for name, data_type in columns:
        field = relation.c[name]
        category = kind(data_type)
        if category == "text":
            if dialect == "mssql":
                bounded = sa.func.substring(sa.cast(field, mssql.NVARCHAR()), 1, TEXT_LIMIT + 1)
            else:
                bounded = sa.func.substr(field, 1, TEXT_LIMIT + 1)
            selected.append(bounded)
        elif category == "opaque":
            selected.append(sa.case((field.is_(None), sa.null()), else_=1))
        else:
            # Infer dates from the driver and preserve native numeric precision.
            selected.append(sa.type_coerce(field, sa.types.NullType()))
    return sa.select(*selected).select_from(relation).limit(limit)


def daily_statement(dialect, schema, table, columns, spec):
    relation = relation_for(schema, table, columns)
    day = relation.c[spec.day_column]
    grouped_day = sa.func.trunc(day) if dialect == "oracle" and spec.day_kind == "date" else day
    start, target = spec.start, spec.target
    if spec.day_kind == "iso-string":
        start, target = start.isoformat(), target.isoformat()
    after = day <= target
    if grouped_day is not day:
        after = day < target + timedelta(days=1) if target.year < 9999 else grouped_day <= target

    count = sa.func.count_big if dialect == "mssql" else sa.func.count
    metrics = [count()]
    metrics.extend(count(relation.c[name]) for name in spec.null_columns)
    for name in spec.mean_columns:
        value = relation.c[name]
        metrics.append(sa.func.avg(sa.cast(value, sa.Float()) if dialect == "mssql" else value))
    return sa.select(grouped_day, *metrics).select_from(relation).where(day >= start, after).group_by(grouped_day)


class RelationalReader:
    def __init__(self, connection, schema):
        self.connection = connection
        self.inspector = sa.inspect(connection)
        self.schema = schema or self.inspector.default_schema_name
        self.dialect = connection.dialect.name

    def tables(self, limit):
        names = set(self.inspector.get_table_names(schema=self.schema))
        for lookup in (self.inspector.get_view_names, self.inspector.get_materialized_view_names):
            try:
                names.update(lookup(schema=self.schema))
            except NotImplementedError:
                continue
        return [(name,) for name in sorted(names)[:limit]]

    def columns(self, table):
        if self.dialect in {"mysql", "mariadb"}:
            # Reflection uses SHOW CREATE VIEW, which needs a separate privilege.
            catalog = sa.table("COLUMNS", *(sa.column(name) for name in (
                "COLUMN_NAME", "DATA_TYPE", "TABLE_SCHEMA", "TABLE_NAME", "ORDINAL_POSITION",
            )), schema="information_schema")
            columns = catalog.c
            query = sa.select(columns.COLUMN_NAME, columns.DATA_TYPE).where(
                columns.TABLE_SCHEMA == self.schema, columns.TABLE_NAME == table,
            ).order_by(columns.ORDINAL_POSITION)
            aliases = {
                "datetime": "timestamp", "mediumint": "numeric",
                "tinytext": "text", "mediumtext": "text", "longtext": "text", "enum": "text", "set": "text",
            }
            with self.connection.execute(query) as result:
                return [(name, aliases.get(data_type, data_type)) for name, data_type in result]
        try:
            columns = self.inspector.get_columns(table, schema=self.schema)
        except NoSuchTableError:
            return []
        return [(item["name"], column_type(item["type"])) for item in columns]

    def unprofiled(self, columns):
        return set()

    def sample(self, table, columns, limit, unprofiled):
        query = sample_statement(self.dialect, self.schema, table, columns, limit)
        with self.connection.execute(query) as result:
            return result.fetchmany(limit)

    def history(self, table, columns, spec):
        query = daily_statement(self.dialect, self.schema, table, columns, spec)
        with self.connection.execute(query) as result:
            return [
                (day.date() if isinstance(day, datetime) else day, *values)
                for day, *values in result.fetchmany(spec.history_days + 2)
            ]


@contextmanager
def relational_reader(profile, password):
    engine = sqlalchemy_engine(profile, password)
    try:
        with engine.connect() as connection:
            yield RelationalReader(connection, profile.get("schema"))
    finally:
        engine.dispose()
