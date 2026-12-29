"""Private, explicitly previewed materialization of local marts. No external connections."""

import base64
from contextlib import closing
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import Request
from pydantic import Field

from . import mart_join as join
from .mart_standard import Grain, assess
from .excel_source import insert_sheet, open_sandbox, quoted
from .finance_controls import _sandbox

TOKEN = r"^[a-f0-9]{64}$"
TITLE = re.compile(r"[\w][\w .()-]{0,69}")


class Input(join.Model):
    id: int = Field(gt=0, lt=2**63)
    table: str = Field(min_length=1, max_length=256)
    revision: str = Field(pattern=TOKEN, repr=False)
    select: list[str] | None = Field(default=None, max_length=2048, repr=False)
    rename: dict[str, str] = Field(default_factory=dict, max_length=2048, repr=False)


class Plan(join.Model):
    sources: list[Input] = Field(min_length=2, max_length=8)
    links: list[join.Link] = Field(min_length=1, max_length=7)
    grain: Grain | None = None


class Preview(join.Model):
    plan: Plan
    details: bool = False
    offset: int = Field(default=0, ge=0, le=50000)
    limit: int = Field(default=12, ge=1, le=25)
    snapshot: str | None = Field(default=None, pattern=TOKEN, repr=False)


class Create(join.Model):
    plan: Plan
    name: str = Field(min_length=1, max_length=70)
    snapshot: str = Field(pattern=TOKEN, repr=False)
    acknowledge_repeats: bool = False


def example():
    """A synthetic credit control workbook. Each sheet has a different grain."""
    from openpyxl import Workbook
    x = Workbook(write_only=True)
    contracts = x.create_sheet("Договоры")
    contracts.append(["Договор", "Отдел", "Дата", "Сумма", "Валюта"])
    for index, (dept, amount) in enumerate([("01", 120000), ("02", 85000), ("03", 64000),
                                             ("01", 56000), ("03", 98000), ("02", 77000)], 1):
        contracts.append([f"DG-{index:02}", dept, f"2025-12-{index+1:02}", amount, "RUB"])
    paid = x.create_sheet("Платежи")
    paid.append(["Договор", "Платёж", "Оплата", "Дата оплаты", "Валюта"])
    for index, (agreement, amount) in enumerate([(1, 20000), (1, 50000), (1, 50000), (2, 85000),
                                                (3, 30000), (3, 34000), (5, 72000), (6, 77000), (9, 3000)], 1):
        paid.append([f"DG-{agreement:02}", f"P-{index:02}", amount, f"2025-12-{index+10:02}", "RUB"])
    teams = x.create_sheet("Подразделения")
    teams.append(["Код отдела", "Направление", "Регион"])
    for row in [("01", "Розница", "Центр"), ("02", "Опт", "Север"), ("03", "Онлайн", "Восток")]:
        teams.append(row)
    data = BytesIO()
    x.save(data)
    links = [dict(parent=0, child=1, kind="left", keys=[dict(left="Договор", right="Договор")]),
             dict(parent=0, child=2, kind="left", keys=[dict(left="Отдел", right="Код отдела")])]
    return dict(synthetic=True, links=links, xlsx=base64.b64encode(data.getvalue()).decode("ascii"))


def read_tables(specs):
    # Bound total work and bytes, even if a stored row count has become stale.
    tables = []
    size = 0
    for profile, sheet in specs:
        table, columns = sheet["table"], sheet["headers"]
        rows = []
        with _sandbox(profile, table) as (db, actual):
            if actual != columns:
                raise ValueError("Состав источника изменился.")
            cursor = db.execute(f"SELECT * FROM {quoted(table)} LIMIT {sheet['rows'] + 1}")
            while batch := cursor.fetchmany(max(1, 2048 // len(columns))):
                for row in batch:
                    size += sum(len(v.encode()) if isinstance(v, str) else 1 if v is None else 16 for v in row)
                if size > join.MAX_INPUT_BYTES:
                    raise ValueError("Слишком большой объём данных. Выбери меньшие выгрузки.")
                rows.extend(batch)
        if len(rows) != sheet["rows"]:
            raise ValueError("Изменилось число строк. Открой источники заново.")
        tables.append(join.Table(columns, rows))
    return tables


def digest(result):
    sha = hashlib.sha256()
    for data in (result.fields, result.links):
        sha.update(json.dumps(data, sort_keys=True, ensure_ascii=False).encode())
    for row in result.rows:
        sha.update(json.dumps(row, ensure_ascii=False, default=str, allow_nan=False).encode())
    return sha.hexdigest()


def write_result(path, name, result):
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="mart-",dir=path.parent) as stage:
            target = Path(stage)/"result.duckdb"
            with closing(open_sandbox(target, read_only=False)) as db:
                insert_sheet(db, name, result.columns, result.rows)
                if db.execute(f"SELECT COUNT(*) FROM {quoted(name)}").fetchone()[0] != len(result.rows):
                    raise ValueError
            target.chmod(0o600)
            target.replace(path)
    except Exception:
        raise ValueError("Не удалось сохранить витрину. Проверь типы и точность чисел.") from None


def install_marts(app, server, owner, error, cookie):
    from .workspace import file_revision, session_hash
    state = server.state

    @app.get("/api/marts/example")
    def demo(request: Request):
        owner(request)
        return example()

    def process(request, body):
        user = owner(request)
        token = session_hash(request.cookies[cookie])
        create = isinstance(body, Create)
        plan = body.plan
        if len({(x.id, x.table) for x in plan.sources}) != len(plan.sources) or len(plan.links) + 1 != len(plan.sources):
            raise error(400, "Выбери разные листы и свяжи каждую таблицу с основной.")
        if create:
            if not TITLE.fullmatch(body.name) or body.name.strip(" .") != body.name:
                raise error(400, "Используй буквы, цифры и пробелы в названии витрины.")
        elif body.offset and (not body.snapshot or not body.details):
            raise error(400, "Сначала проверь первую страницу.")

        def versions(db):
            state._import_session(db, user, token)
            stored = {}
            for key in sorted({s.id for s in plan.sources}):
                row = db.execute("SELECT profile FROM connections WHERE user_id=? AND id=?", (user, key)).fetchone()
                if not row:
                    raise error(404, "Подключение не найдено.")
                stored[key] = row[0]
            return stored

        with state.transaction() as db:
            db.execute("BEGIN")
            original = versions(db)
        profiles = {key:dict(state.source_profile(user, json.loads(raw)), id=key) for key, raw in original.items()}
        projects = {p.get("project") or "Личное" for p in profiles.values()}
        if len(projects) != 1 or any(p["engine"] != "duckdb" or p.get("_monitor_demo") for p in profiles.values()):
            raise error(400, "Выбери загруженные таблицы одного проекта.")
        project = next(iter(projects))
        specs = []
        for source in plan.sources:
            profile = profiles[source.id]
            if not hmac.compare_digest(source.revision, file_revision(profile)):
                raise error(409, "Источник изменился. Обнови список.")
            sheet = next((s for s in profile["sheets"] if s["table"] == source.table), None)
            if not sheet or not sheet.get("headers"):
                raise error(400, "Лист недоступен для сборки.")
            specs.append((profile, sheet))
        if (sum(s["rows"] for _, s in specs) > join.MAX_INPUT_ROWS or
                sum(s["rows"] * len(s["headers"]) for _, s in specs) > join.MAX_INPUT_CELLS):
            raise error(400, "Отбери меньше строк или колонок в источнике.")

        def recheck(db):
            if versions(db) != original:
                raise error(409, "Изменились источники. Проверь схему заново.")

        with server.jobs.monitor_slots(user, *profiles.values()) as acquired:
            if not acquired:
                raise error(409, "Одна из витрин занята. Повтори проверку позже.")
            tables = read_tables(specs)
            result = join.combine(tables, plan.links,
                selected={i: s.select for i, s in enumerate(plan.sources) if s.select is not None},
                renamed={i: s.rename for i, s in enumerate(plan.sources) if s.rename})
            content = digest(result)
            standard = assess(result.columns, result.rows, plan.grain) if not result.blocked else None
            missing = standard and standard["status"] == "missing"
            payload = json.dumps([user, token, project, plan.model_dump(), content], sort_keys=True).encode()
            stamp = hmac.digest(server.schema_key, payload, "sha256").hex() if not result.blocked and not missing else None
            if body.snapshot and (not stamp or not hmac.compare_digest(stamp, body.snapshot)):
                raise error(409, "Схема или результат изменились. Проверь предпросмотр заново.")
            if not create:
                data = result.public(details=body.details, offset=body.offset, limit=body.limit)
                with state.transaction() as db:
                    db.execute("BEGIN")
                    recheck(db)
                if missing:
                    data["blocked"] = "standard"
                return dict(data, snapshot=stamp, standard=standard)
            if result.repeats and not body.acknowledge_repeats:
                raise error(409, "Сначала проверь повторяющиеся суммы или сгруппируй строки.")
            if standard["status"] == "review" and not body.acknowledge_repeats:
                raise error(409, "Проверь даты, ключи и повторы. Подтверди сохранение с отмеченными проблемами.")
            key = uuid4().hex
            path = state.sandbox_file(user, key)
            sheet = dict(sheet=body.name, table=body.name, rows=len(result.rows),
                         columns=len(result.columns), headers=result.columns)
            name = body.name + ".mart"
            profile = dict(engine="duckdb", auth="LOCAL", schema="main", database=name,
                           label=name, project=project, sheets=[sheet], derived=True,
                           _sandbox_key=key, _excel_sha256=content, _excel_import_version="mart-v1",
                           grain=dict(date=standard["date"], keys=standard["keys"]), _mart_plan=plan.model_dump())
            try:
                write_result(path, body.name, result)
                with state.transaction() as db:
                    db.execute("BEGIN IMMEDIATE")
                    recheck(db)
                    if db.execute("""SELECT 1 FROM connections WHERE user_id=?
                        AND json_extract(profile,'$.project')=? AND json_extract(profile,'$.label')=?""",
                                  (user, project, name)).fetchone():
                        raise error(409, "Витрина с этим названием уже существует. Выбери другое имя.")
                    key_id = db.execute("INSERT INTO connections(user_id,profile) VALUES(?,?)",
                                        (user, json.dumps(profile, ensure_ascii=False))).lastrowid
                    state.audit(db, user, "mart", "created", f"MART №{key_id}", 1, len(result.rows))
            except Exception:
                for file in (path, Path(str(path)+".wal")):
                    file.unlink(missing_ok=True)
                raise
            return state.public_connection(key_id, profile)

    @app.post("/api/marts/preview")
    def preview(request: Request, body: Preview):
        return process(request, body)

    @app.post("/api/marts/create", status_code=201)
    def create(request: Request, body: Create):
        return process(request, body)
