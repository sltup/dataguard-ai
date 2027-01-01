"""Owner-bound, short-lived rule proposals and explicit monitoring consent."""

import base64
from contextlib import ExitStack,closing
import hmac
import json
import os
import sqlite3
import time
from datetime import date,datetime,timedelta,timezone
from typing import Literal
from uuid import uuid4

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .custom_rules import extract, interpret
from . import finance_controls as finance,reporting_scope
from . import regulatory_approval, regulatory_archive, regulatory_policy
from . import regulatory_corpus as corpus, rule_graph, rule_repeal, rule_timeline as timeline, support
from .table_source import MAX_DISTRIBUTED_FIELDS, read_columns, rule_columns, source_cursor
from .monitoring import MAX_INTERVAL, MIN_INTERVAL, credential_key


def setup_rules(state):
    with state.transaction() as db:
        db.executescript(timeline.DDL+support.DDL)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS rule_schemas (
                connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                table_name TEXT NOT NULL, columns_json TEXT NOT NULL, needs_secret INTEGER NOT NULL,
                PRIMARY KEY(connection_id, table_name)
            );
            CREATE TABLE IF NOT EXISTS custom_rules (
                token TEXT PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
                table_name TEXT NOT NULL, spec TEXT NOT NULL, expires REAL NOT NULL, secret_key TEXT,
                interval_seconds INTEGER, next_at REAL, enabled INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending', detail TEXT DEFAULT '', checked_at TEXT,
                failures INTEGER NOT NULL DEFAULT 0, issues TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS rules_due ON custom_rules(enabled, next_at);
        """)


        if "confirmed_input" not in {row[1] for row in db.execute("PRAGMA table_info(custom_rules)")}:
            db.execute("ALTER TABLE custom_rules ADD COLUMN confirmed_input TEXT")
        timeline.migrate(db)


def remember_schema(state, owner, profile, table, report, password):
    if not report.get("columns") or profile["engine"] not in ("duckdb", "postgres", "greenplum", "impala"):
        return
    columns = [[c["name"], c["type"]] for c in report.get("rule_columns", report["columns"])]
    with state.transaction() as db:
        db.execute("""INSERT INTO rule_schemas
                   SELECT id, ?, ?, ? FROM connections WHERE id=? AND user_id=?
                   AND json_extract(profile,'$._sandbox_key') IS ?
                   ON CONFLICT(connection_id,table_name) DO UPDATE SET
                   columns_json=excluded.columns_json, needs_secret=excluded.needs_secret""",
                   (table, json.dumps(columns), int(bool(password) and profile["engine"] != "duckdb"),
                    profile["id"], owner, profile.get("_sandbox_key")))


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Document(Body):
    format: Literal["docx", "txt", "pdf"]
    data: str = Field(max_length=1398104)


class Source(Body):
    id: int = Field(gt=0, lt=2**63)
    table: str = Field(min_length=1, max_length=256)


Calculation=Literal["margin","treasury","credit","ov1"]


class InternalReport(Source):
    case: Calculation
    day: str = Field(min_length=10,max_length=10)


class InternalDemo(Body):
    case: Calculation
    version: Literal["normal","fault","partial"]


class ReportInput(Source):
    aliases: dict[str,str] = Field(default_factory=dict,max_length=128,repr=False)


class ReportMap(Body):
    sources: list[ReportInput] = Field(min_length=1,max_length=8)
    day: str = Field(min_length=10,max_length=10)
    standard: Literal["rsbu","ifrs_ru"]
    organization: Literal["commercial","nonprofit"]
    as_of: str | None = Field(default=None,max_length=42)
    include_rows: bool = False
    limit: int = Field(default=10,ge=1,le=25)
    offset: int = Field(default=0,ge=0,le=200000)
    snapshot: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$",repr=False)


class RegulatoryReport(Source):
    key: str = Field(min_length=1, max_length=280)
    day: str = Field(min_length=10, max_length=10)
    organization: str | None = Field(default=None, max_length=32)


class FinancialReport(Source):
    standard: str | None = Field(default=None,max_length=24)
    organization: str = Field(max_length=32)
    form: str = Field(max_length=16)
    day: str = Field(max_length=10)
    fields: dict[str,str] | None = Field(default=None,max_length=9,repr=False)
    link: str | None = Field(default=None,min_length=1,max_length=48,repr=False)


class ReportingExample(Body):
    link: str = Field(min_length=1,max_length=48,repr=False)
    day: str = Field(min_length=10,max_length=10)


class SchemaRequest(Source):
    password: str = Field(default="", max_length=2048, repr=False)


class Preview(Source):
    valid_from: str = Field(default="",max_length=10)
    valid_to: str = Field(default="",max_length=10)
    report_date: str = Field(default="",max_length=10)
    replaces: int | None = Field(default=None,ge=1,lt=2**63)
    candidate: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$")
    text: str = Field(min_length=1, max_length=700)
    day_column: str = Field(default="", max_length=256)
    day: str = Field(default="", max_length=10)
    advise: bool = False


class Token(Body):
    token: str = Field(pattern=r"^[0-9a-f]{32}$")


class NoticeSearch(Body):
    rule_id: int = Field(ge=1, lt=2**63)
    query: str = Field(default="", max_length=160)


class RepealPreview(Body):
    rule_id: int = Field(ge=1, lt=2**63)
    notice: str = Field(max_length=90)
    effective_on: str = Field(max_length=10)


class RepealApproval(Token):
    confirmed: bool


class Confirmation(Token):
    confirmed: bool
    boundary_ok: bool
    interval_seconds: int = Field(ge=MIN_INTERVAL, le=MAX_INTERVAL)
    replace_method: bool = False


class BaselSearch(Body):
    query: str = Field(default="",max_length=240,repr=False)
    key: str | None = Field(default=None,max_length=32,repr=False)
    group: Literal["calculation","notation","example","diagram"] | None = None
    section: str | None = Field(default=None,max_length=5)
    limit: int = Field(default=20,ge=1,le=30)
    offset: int = Field(default=0,ge=0,le=100000)


class CandidateSearch(Body):
    query: str = Field(min_length=2,max_length=120)
    authority: Literal["minfin","cbr","basel","fns"] | None = None
    product: str | None = Field(default=None,max_length=32)


class PropertySearch(CandidateSearch):
    standard: Literal["rsbu","ifrs_ru"] | None = None
    day: str | None = Field(default=None,max_length=10)
    scope: str | None = Field(default=None,max_length=32)
    verify: bool = False


class DiscoverySearch(CandidateSearch):
    query: str = Field(min_length=1,max_length=700,repr=False)
    offset: int = Field(default=0,ge=0,le=10**8)
    limit: int = Field(default=12,ge=1,le=50)
    category: Literal["source","mention","alternative","text","example"] | None = None


class ParallelRequest(Body):
    key: str = Field(pattern=r"^(core|minfin|updates|recovery)\.[1-9][0-9]{0,11}\.[a-f0-9]{64}$",max_length=88)


class CashXML(Body):
    data: str = Field(min_length=4, max_length=699052, repr=False)


class Portfolio(Body):
    rules: list[dict] = Field(min_length=1,max_length=32,repr=False)
    day: str = Field(max_length=10)
    explain: bool = False


class Sample(Body):
    key: str = Field(max_length=280)
    day: str = Field(max_length=10)
    format: Literal["json","xml","jsonl","ndjson","table"]
    payload: str | list[dict] = Field(repr=False)
    fields: dict[str,str] | None = None
    layout: Literal["wide","long"] = "wide"
    organization: str | None = Field(default=None,max_length=32)


def install_rule_routes(app, server, owner, error):
    state = server.state
    setup_rules(state)
    support.install(app,state,owner,error)
    regulatory_approval.install(app,state,owner,error)

    @app.get("/api/rules/history")
    def history(request: Request, day: str | None = None, known_at: str | None = None,
                archived: bool = False, cursor: str | None = None):
        user=owner(request)
        with state.transaction() as db:
            db.row_factory=sqlite3.Row
            result = timeline.history(db,user,day,known_at,archived,cursor)
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/notices")
    def notices(request: Request, body: NoticeSearch):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            _, _, spec = rule_repeal.anchor(db, user, body.rule_id, error)
        items = rule_repeal.notices(spec["evidence"]["authority"], query=body.query)
        if owner(request) != user:
            raise error(403, "Доступ изменился.")
        return {"items": [r for r in items if r["digest"] != spec["evidence"]["digest"]]}

    def repeal(request, body, operation):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            result = operation(db, user, body, error)
            if owner(request) != user:
                raise error(403, "Доступ изменился.")
        return result

    @app.post("/api/rules/repeal/preview")
    def repeal_preview(request: Request, body: RepealPreview):
        return repeal(request, body, rule_repeal.preview)

    @app.post("/api/rules/repeal/confirm")
    def repeal_confirm(request: Request, body: RepealApproval):
        return repeal(request, body, rule_repeal.confirm)

    @app.get("/api/rules/graph")
    def graph(request: Request, product: str | None = None, day: str | None = None,standard: str | None = None):
        user = owner(request)
        data = rule_graph.graph(product,day,standard)
        if not product and not standard:
            with state.transaction() as db:
                rows = db.execute("""SELECT r.rowid,r.connection_id,r.table_name,r.enabled,
                    json_extract(r.spec,'$.kind'),json_extract(r.spec,'$.evidence'),
                    json_extract(r.spec,'$.report_date'),json_extract(r.spec,'$.valid_from'),json_extract(r.spec,'$.valid_to')
                    FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                    WHERE c.user_id=? AND r.interval_seconds IS NOT NULL AND r.status!='archived'
                      AND json_extract(r.spec,'$.evidence') IS NOT NULL""",
                    (user,)).fetchall()
            seen = set()
            for number,source,table,enabled,method,raw,stamp,start,end in rows:
                if day and stamp!=day:
                    continue
                ref = json.loads(raw)
                key = "monitor:"+str(number)
                evidence = "candidate:"+ref["id"]
                mart = "mart:"+rule_graph.fingerprint([source,table])
                data["nodes"].append(dict(id=key,kind="monitor",candidate=ref["id"],method=method,enabled=bool(enabled),
                                          report_date=stamp,valid_from=start,valid_to=end))
                if evidence not in seen:
                    data["nodes"].append(dict(id=evidence,kind="candidate",source=ref))
                if mart not in seen:
                    data["nodes"].append(dict(id=mart,kind="mart",connection_id=source,table=table))
                seen.update((evidence,mart))
                data["edges"].extend([{"from":evidence,"type":"interpreted_as","to":key},
                                      {"from":key,"type":"checks","to":mart}])
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return data

    @app.post("/api/rules/compatibility")
    def compatibility(request: Request, body: Portfolio):
        from .consistency import portfolio
        user=owner(request)
        try:
            result=portfolio(body.rules,body.day,explain=body.explain)
        except Exception:
            raise error(400,"Проверьте даты, идентификаторы, единицы и коэффициенты.") from None
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/try")
    def sample(request: Request, body: Sample):
        user = owner(request)
        try:
            result = rule_graph.run(body.key,body.day,body.format,body.payload,body.fields,body.layout,body.organization)
        except Exception:
            raise error(400,"Проверьте правило, периметр, дату и структуру одного наблюдения.") from None
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/basel-formulas")
    def basel_search(request: Request, body: BaselSearch):
        from . import basel_catalogue
        user=owner(request)
        try:
            if body.key is not None:
                if body.model_fields_set!={"key"}:
                    raise ValueError
                result=basel_catalogue.detail(body.key)
            else:
                result=basel_catalogue.search(**body.model_dump(exclude={"key"}))
        except (ValueError,OSError):
            raise error(400,"Проверьте параметры поиска и доступность редакции Basel.") from None
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/search")
    def search_properties(request: Request, body: PropertySearch):
        from .property_search import search
        user=owner(request)
        result=search(**body.model_dump())
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/discover")
    def discover(request: Request, body: DiscoverySearch):
        from .discovery import discover
        user=owner(request)
        result=discover(corpus.ROOT,**body.model_dump())
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return result

    @app.post("/api/rules/cash-xml")
    def cash_xml(request: Request, body: CashXML):
        from . import cash_schema
        user = owner(request)
        try:
            data = base64.b64decode(body.data, validate=True)
            if not 0 < len(data) <= cash_schema.LIMIT:
                raise ValueError
        except ValueError:
            raise error(400, "Проверьте кодировку и размер файла XML.") from None
        try:
            answer = cash_schema.validate(data)
        except Exception:
            raise error(503, "Локальная проверка XML недоступна.") from None
        if owner(request) != user:
            raise error(403, "Доступ изменился.")
        return answer

    @app.post("/api/rules/parallel")
    def parallel(request: Request, body: ParallelRequest):
        from .parallel_text import read
        user=owner(request)
        try:
            answer=read(corpus.ROOT,body.key)
        except ValueError:
            raise error(404,"Исходный фрагмент изменился или недоступен. Повторите поиск.") from None
        except Exception:
            raise error(503,"Локальный перевод временно недоступен.") from None
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return answer

    @app.post("/api/rules/candidates")
    def candidates(request: Request, body: CandidateSearch):
        user = owner(request)
        items = corpus.search(corpus.ROOT,body.query,body.authority,body.product)
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return {"items":items}

    @app.get("/api/rules/publications")
    def publications(request: Request):
        from .publications import changes
        owner(request)
        return {"items":changes(corpus.ROOT)}

    @app.post("/api/rules/schema")
    def schema(request: Request, body: SchemaRequest):
        user = owner(request)
        profile = state.connection(user, body.id)
        engine = profile["engine"]
        if engine not in ("impala", "greenplum") or not body.table.strip() or "\0" in body.table:
            raise error(400, "Выбери витрину Impala или Greenplum.")
        with server.jobs.monitor_slot(user, profile, body.id) as acquired:
            if not acquired:
                raise error(409, "Аккаунт или координатор занят расчётом. Повтори позже.")
            with source_cursor(profile, body.password) as cursor:
                metadata = read_columns(cursor, engine, profile["schema"], body.table)
        columns = rule_columns(metadata)
        if not columns:
            raise error(404, "Нет доступных полей. Проверь витрину и права чтения схемы.")
        report = {"columns": columns, "limited": len(metadata) >= MAX_DISTRIBUTED_FIELDS
                  or len(columns) != len(metadata)}
        remember_schema(state, user, profile, body.table, report, body.password)
        return report

    @app.post("/api/rules/document")
    def document(request: Request, body: Document):
        owner(request)
        try:
            data = base64.b64decode(body.data, validate=True)
        except ValueError:
            raise error(400, "Не удалось декодировать файл.") from None
        try:
            return {"text": extract(body.format, data)}
        except RuntimeError as exc:
            raise error(503, str(exc)) from None

    @app.post("/api/rules/preview")
    def preview(request: Request, body: Preview):
        user = owner(request)
        with state.transaction() as db:
            row = db.execute("""SELECT c.profile, s.columns_json, s.needs_secret FROM rule_schemas s
                JOIN connections c ON c.id=s.connection_id WHERE c.user_id=? AND c.id=? AND s.table_name=?""",
                (user, body.id, body.table)).fetchone()
        if not row:
            raise error(404, "Сначала открой профиль витрины в своём аккаунте.")
        profile = json.loads(row[0])
        spec = interpret(body.text, json.loads(row[1]), profile["engine"], body.day_column, body.day, body.advise)
        if spec["status"] != "ready":
            return spec
        timeline.apply_window(spec,body)
        if body.candidate:
            ref=corpus.citation(corpus.ROOT,body.candidate)
            if not ref:
                raise error(409,"Фрагмент недоступен. Повторите поиск.")
            spec["evidence"]=ref
        key = credential_key(body.id, user, row[0]) if row[2] else None
        return create_draft(user, body, row[0], spec, key)

    def verify_import(db, user, profile, connection, plan):
        if profile["engine"] != "duckdb":
            return
        from .monitoring import confirmed_import
        version = confirmed_import(state.source_profile(user, profile))
        for entry in plan:
            if entry["paused"]:
                # The input will be read afresh only after the owner resumes this slice.
                continue
            previous = db.execute("""SELECT confirmed_input FROM custom_rules
                WHERE rowid=? AND connection_id=? AND enabled=1""", (entry["id"], connection)).fetchone()
            if not version or not previous or previous[0] != version:
                raise error(409, "Версия выгрузки изменилась или не подтверждена. Сверьте срезы и повторите проверку.")
            entry["input_version"] = version

    def method_plan(db,user,connection,table,profile,spec,*,confirming=False):
        from .monitoring import confirmed_import
        version=confirmed_import(state.source_profile(user,profile))
        try:
            return timeline.method_plan(db,connection,table,spec,version,confirming=confirming)
        except ValueError as exc:
            raise error(409,str(exc)) from None

    def create_draft(user, body, stored, spec, key=None):
        profile = json.loads(stored)
        token = uuid4().hex
        with state.transaction() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM custom_rules WHERE interval_seconds IS NULL AND expires < ?", (time.time(),))
            n = db.execute("""SELECT count(*) FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                              WHERE c.user_id=? AND interval_seconds IS NULL""", (user,)).fetchone()[0]
            if n >= 50:
                raise error(429, "Слишком много черновиков. Повтори через 10 минут.")
            if not db.execute("SELECT 1 FROM connections WHERE id=? AND user_id=? AND profile=?",
                              (body.id,user,stored)).fetchone():
                raise error(409, "Источник изменился. Открой профиль ещё раз.")
            if timeline.barred(db,body.id,body.table,spec):
                raise error(409,"Редакция отменена или заменена для этого среза. Выберите действующую.")
            others=timeline.active(db,body.id,body.table)
            if spec.get("method"):
                plan=method_plan(db,user,body.id,body.table,profile,spec)
                if plan:
                    spec["plan"]=plan
                    others.pop(plan[0]["id"],None)
            if getattr(body,"replaces",None):
                spec["replaces"]=body.replaces
                spec["plan"]=timeline.replacement(db,body.id,body.table,spec)
                verify_import(db,user,profile,body.id,spec["plan"])
                for entry in spec["plan"]:
                    others.pop(entry["id"],None)
            conflict=timeline.conflict_text(spec,others.values())
            saved = db.execute("""INSERT INTO custom_rules(token,connection_id,table_name,spec,expires,secret_key)
                SELECT ?,id,?,?,?,? FROM connections WHERE id=? AND user_id=? AND profile=?""",
                (token, body.table, json.dumps(spec, ensure_ascii=False), time.time()+600, key, body.id, user, stored))
            if not saved.rowcount:
                raise error(409, "Источник изменился. Открой профиль ещё раз.")
        plan = spec.pop("plan", [])
        replacement=({k:plan[0][k] for k in ("edition","interval","paused","incidents","method")}
                     if spec.get("method") and plan else None)
        return {**spec, "token": token, "affected":[x["day"] for x in plan],
                **({"replacement":replacement} if replacement else {}),
                "paused":[x["day"] for x in plan if x["paused"]],
                "conflict":conflict, "source": f'{profile["label"]} · {profile["schema"]}.{body.table}',
                "credential_env": key if key and not os.getenv(key) else None}

    @app.get("/api/rules/statement-links")
    def statement_catalog(request: Request):
        from .statement_monitor import catalog
        owner(request)
        return catalog()

    @app.get("/api/rules/reporting")
    def reporting_catalog(request: Request):
        from .reporting_rules import cards
        owner(request)
        return cards()

    @app.post("/api/rules/reporting-example")
    def reporting_example(request: Request, body: ReportingExample):
        from .reporting_examples import demo_csv
        owner(request)
        return {"csv":demo_csv(body.link,body.day)}

    def finance_source(request,body):
        user = owner(request)
        with state.transaction() as db:
            row = db.execute("SELECT profile FROM connections WHERE user_id=? AND id=?",
                             (user,body.id)).fetchone()
        if not row:
            raise error(404, "Подключение не найдено.")
        return user,row[0],state.source_profile(user,json.loads(row[0]))

    def check_finance_source(request,user,body,stored):
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        with state.transaction() as db:
            if not db.execute("SELECT 1 FROM connections WHERE id=? AND user_id=? AND profile=?",
                              (body.id,user,stored)).fetchone():
                raise error(409,"Источник изменился. Откройте предпросмотр заново.")

    @app.post("/api/rules/internal-demo")
    def internal_demo(request: Request,body: InternalDemo):
        from . import internal_calculations as ic,internal_examples as examples
        user=owner(request)
        data=examples.tables(body.case,body.version)
        day=examples.day_for(body.case)
        result=ic.evaluate(body.case,data,day,include_rows=True)
        result.pop("baseline")
        xlsx=examples.workbook(body.case,body.version)
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return dict(case=body.case,version=body.version,day=day,synthetic=True,policy=ic.policy(body.case,day),
                    result=result,xlsx=base64.b64encode(xlsx).decode("ascii"),
                    sources=[dict(table=name,columns=list(rows[0]),rows=rows) for name,rows in data.items()])

    @app.post("/api/rules/internal")
    def internal_preview(request: Request,body: InternalReport):
        from . import internal_calculations as ic
        user,stored,profile=finance_source(request,body)
        spec=dict(engine="finance",form="internal",link=body.case,day_column="date",day=body.day,
                  report_date=body.day,boundary_ok=True,summary=ic.TITLES[body.case],
                  method=ic.method_snapshot(body.case,body.day),
                  scope=f"Внутренняя методика · {body.day} · {ic.revision(body.case,body.day)}")
        with server.jobs.monitor_slot(user,profile,body.id) as acquired:
            if not acquired:
                raise error(409,"Подключение занято. Повторите проверку позже.")
            result=ic.run(profile,body.table,spec,include_rows=True)
        check_finance_source(request,user,body,stored)
        start=body.day if body.case=="ov1" else body.day[:7]+"-01"
        spec.update(baseline=result.pop("baseline"),valid_from=start,
                    valid_to=(date.fromisoformat(body.day)+timedelta(days=1)).isoformat())
        draft={}
        if result["checks"] and not result["incomplete"]:
            draft=create_draft(user,body,stored,spec)
        return dict(result=result,policy=ic.policy(body.case,body.day),summary=spec["summary"],
                    scope=spec["scope"],token=draft.get("token"),replacement=draft.get("replacement"))

    @app.get("/api/rules/finance-map-fields")
    def finance_map_fields(request: Request):
        from .report_map import allowed_fields
        owner(request)
        return dict(fields=allowed_fields())

    @app.get("/api/rules/finance-map-example")
    def finance_map_example(request: Request):
        from .reporting_examples import MAP_SHEETS,MAP_DAY,map_workbook
        user=owner(request)
        data=map_workbook()
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        return dict(synthetic=True,day=MAP_DAY,sheets=MAP_SHEETS,xlsx=base64.b64encode(data).decode("ascii"))

    @app.post("/api/rules/finance-map")
    def finance_map(request: Request,body: ReportMap):
        from . import report_map as mapping
        user=owner(request)
        if (len({(p.id,p.table) for p in body.sources})!=len(body.sources)
                or body.offset and (not body.snapshot or not body.include_rows)
                or body.snapshot and not body.as_of):
            raise error(400,"Проверьте выбранные листы и параметры страницы.")
        try:
            mapping._calendar(body.day)
        except ValueError:
            raise error(400,"Укажите корректную дату отчёта.") from None
        point=mapping._instant(body.as_of) if body.as_of is not None else datetime.now(timezone.utc)
        def versions():
            saved={}
            with state.transaction() as db:
                db.execute("BEGIN")
                for cid in sorted({p.id for p in body.sources}):
                    row=db.execute("SELECT profile FROM connections WHERE user_id=? AND id=?",(user,cid)).fetchone()
                    if not row:
                        raise error(404,"Подключение не найдено.")
                    saved[cid]=row[0]
            return saved
        stored=versions()
        profiles={cid:dict(state.source_profile(user,json.loads(raw)),id=cid) for cid,raw in stored.items()}
        if (any(p["engine"]!="duckdb" for p in profiles.values()) or
                len({p.get("project") or "Личное" for p in profiles.values()})!=1):
            raise error(400,"Выберите загруженные витрины одного проекта.")
        query=body.model_dump(exclude={"snapshot","include_rows","offset","limit","as_of"})
        revisions=[(cid,profile["_sandbox_key"]) for cid,profile in profiles.items()]
        signature=json.dumps([user,query,point.isoformat(),revisions],sort_keys=True).encode()
        snapshot=hmac.digest(server.schema_key,signature,"sha256").hex()
        if body.snapshot and not hmac.compare_digest(snapshot,body.snapshot):
            raise error(409,"Набор данных или настройки изменились. Соберите карту заново.")
        with server.jobs.monitor_slots(user,*profiles.values()) as acquired,ExitStack() as stack:
            if not acquired:
                raise error(409,"Витрина занята. Повторите проверку позже.")
            sheets=[]
            for entry in body.sources:
                profile=profiles[entry.id]
                item=next((s for s in profile["sheets"] if entry.table==s["table"]),None)
                if not item or not item.get("headers"):
                    raise error(400,"Выберите существующий лист, для которого известны поля.")
                columns=item["headers"]
                rows=stack.enter_context(closing(mapping.workbook_rows(profile,entry.table,columns)))
                sheets.append(mapping.Sheet(columns,rows,entry.aliases))
            result=mapping.combine(sheets,standard=body.standard,organization=body.organization,
                day=body.day,as_of=point.isoformat(),include_rows=body.include_rows,limit=body.limit,offset=body.offset)
        if owner(request)!=user:
            raise error(403,"Доступ изменился.")
        if versions()!=stored:
            raise error(409,"Один из источников изменился. Соберите карту заново.")
        return dict(result,snapshot=snapshot)

    @app.post("/api/rules/finance-scope")
    def finance_scope(request: Request,body: Source):
        user,stored,profile=finance_source(request,body)
        with server.jobs.monitor_slot(user,profile,body.id) as acquired:
            if not acquired:
                raise error(409,"Подключение занято. Повторите проверку позже.")
            result=finance.standards(profile,body.table)
        check_finance_source(request,user,body,stored)
        return result

    @app.get("/api/rules/regulatory")
    def regulatory_catalog(request: Request):
        from . import regulatory_monitor
        owner(request)
        with state.transaction() as db:
            additions = [card for card, _ in regulatory_approval.active(db)]
        return regulatory_monitor.cards() + additions

    @app.post("/api/rules/regulatory")
    def regulatory_preview(request: Request, body: RegulatoryReport):
        from . import regulatory_monitor
        from .monitoring import confirmed_import
        user, stored, profile = finance_source(request, body)
        if body.key.startswith(regulatory_policy.PREFIX):
            with state.transaction() as db:
                item = regulatory_approval.lookup(db, body.key, body.day)
            if not item or body.organization is not None:
                raise error(409, "Нет утверждённой редакции на выбранную дату.")
            spec = regulatory_policy.plan(item, body.day)
        else:
            spec = regulatory_monitor.plan(body.key, body.day, body.organization)
        version = confirmed_import(profile)
        if not version:
            raise error(400, "Выберите локальный файл с подтверждаемой версией.")
        with server.jobs.monitor_slot(user, profile, body.id) as acquired:
            if not acquired:
                raise error(409, "Подключение занято. Повторите проверку позже.")
            result = finance.run(profile, body.table, spec)
        check_finance_source(request, user, body, stored)
        if version != confirmed_import(profile):
            raise error(409, "Версия файла изменилась. Повторите проверку.")
        spec.update(baseline=result.pop("baseline"), preview_input=version)
        draft = {}
        if result["checks"] and not result["incomplete"]:
            draft = create_draft(user, body, stored, spec)
        return dict(result=result, method=spec["method"], summary=spec["summary"], scope=spec["scope"],
                    token=draft.get("token"), replacement=draft.get("replacement"))

    @app.post("/api/rules/finance")
    def finance_preview(request: Request, body: FinancialReport):
        user,stored,profile=finance_source(request,body)
        standard=reporting_scope.resolve(body.form,body.standard)
        if body.form=="reporting":
            from . import reporting_rules
            selected=reporting_rules.select(standard,body.organization,body.link,body.day)
            doc={"url":selected.source.url}
            label=f"{selected.principle.title} · {selected.source.title} · {selected.clause}"
            org=finance.ORGS[body.organization]
        elif body.form=="links":
            from . import statement_monitor
            selected=statement_monitor.select(body.organization,body.link,body.day)
            doc={"url":selected.edition(int(body.day[:4]))}
            label=selected.title+" · "+selected.formula
            org=statement_monitor.ORG[body.organization]
        else:
            if body.link is not None:
                raise error(400,"Укажите сверку для набора отчётов.")
            finance.perimeter(body.organization, body.form, body.day)
            doc_id, name = finance.FORMS[body.form]
            doc = finance.DOCUMENTS[doc_id]
            label=f"{name} · {doc['title']} · ред. {doc['edition']}"
            org=finance.ORGS[body.organization]
        spec = {"engine":"finance", "day_column":"date", "day":body.day, "form":body.form,
                "organization":body.organization, "boundary_ok":True,
                "summary":label, "scope":f"{org} · {body.day} · отдельно по entity_id"}
        if body.standard:
            spec["standard"]=standard
        if body.form in ("links","reporting"):
            spec["link"]=body.link
        if body.form=="reporting":
            year=int(body.day[:4])
            spec.update(report_date=body.day,valid_from=f"{year}-01-01",valid_to=f"{year+1}-01-01",
                        document=selected.source.title,clause=selected.clause,reference=doc["url"],
                        scope=f"{org} · {body.day} · {selected.principle.level}")
        if body.fields is not None:
            if not body.fields or body.form!="balance":
                raise error(400,"Уточните привязку итогов баланса.")
            spec["fields"]={k:v.lower() for k,v in body.fields.items()}
            spec["summary"]=finance.BALANCE.title+" · "+doc["title"]+" · п. 24"
        with server.jobs.monitor_slot(user, profile, body.id) as acquired:
            if not acquired:
                raise error(409,"Подключение занято. Повтори проверку позже.")
            result = finance.run(profile, body.table, spec)
        check_finance_source(request,user,body,stored)
        if standard:
            spec.update(standard=standard,binding=result.pop("binding"),
                        summary=reporting_scope.STANDARDS[standard]+" · "+spec["summary"])
        spec["baseline"] = result.pop("baseline")
        draft = {}
        if result["checks"] and not result["incomplete"]:
            draft = create_draft(user, body, stored, spec)
        return {"result":result, "reference":doc["url"], "summary":spec["summary"], "scope":spec["scope"],
                "token":draft.get("token")}

    def update(request, body, action):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            rule = db.execute("""SELECT r.rowid AS rid,r.*, c.profile FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                              WHERE r.token=? AND c.user_id=?""", (body.token, user)).fetchone()
            if not rule:
                raise error(404, "Правило не найдено.")
            if rule["status"] == "archived":
                raise error(409, "Основание утратило силу. Эта редакция осталась в архиве.")
            spec = json.loads(rule["spec"])
            interval = rule["interval_seconds"]
            if action == "confirm":
                if interval is not None or rule["expires"] < time.time():
                    raise error(409, "Черновик уже использован или истёк. Разбери условие заново.")
                if not body.confirmed or body.boundary_ok != spec["boundary_ok"]:
                    raise error(400, "Ответ на границе не совпадает с условием. Проверь знак и уточни формулировку.")
                interval = body.interval_seconds
            elif interval is None or rule["enabled"] != (action == "pause"):
                raise error(409, "Состояние правила изменилось. Обнови список.")
            enabled = action != "pause"
            if enabled:
                if timeline.barred(db,rule["connection_id"],rule["table_name"],spec):
                    raise error(409,"Редакция отменена или заменена для этого среза.")
                ref=spec.get("evidence")
                if ref and corpus.citation(corpus.ROOT,ref["id"])!=ref:
                    raise error(409,"Источник изменился. Сверьте редакцию и создайте новый черновик.")
                key = rule["secret_key"]
                if key and not os.getenv(key):
                    raise error(409, "Для фоновой проверки задай переменную сервера " + key)
                connection,table=rule["connection_id"],rule["table_name"]
                if spec.get("engine")=="finance" and spec.get("form") in ("internal", "regulatory"):
                    from .finance_controls import method_current
                    if not regulatory_approval.current(db, spec):
                        raise error(409, "Администратор обновил условие. Проверьте новую редакцию.")
                    if action == "confirm" and spec["form"] == "regulatory":
                        from .monitoring import confirmed_import
                        version = confirmed_import(state.source_profile(user, json.loads(rule["profile"])))
                        if not version or version != spec.get("preview_input"):
                            raise error(409, "Файл изменился после предпросмотра. Сверьте результат заново.")
                    if not method_current(spec):
                        raise error(409,"Методика изменилась. Сравните редакции перед подтверждением.")
                    if action=="confirm":
                        plan=method_plan(db,user,connection,table,json.loads(rule["profile"]),spec,confirming=True)
                        if plan!=spec.get("plan",[]) or bool(plan)!=body.replace_method:
                            raise error(409,"Сверьте предыдущую редакцию и явно подтвердите замену.")
                        if plan:
                            interval=plan[0]["interval"]
                elif action=="confirm" and body.replace_method:
                    raise error(409,"В предпросмотре нет замены методики.")
                if action=="confirm" and spec.get("plan"):
                    if not spec.get("method"):
                        plan=timeline.replacement(db,connection,table,spec)
                        verify_import(db,user,json.loads(rule["profile"]),connection,plan)
                    if plan!=spec["plan"]:
                        raise error(409,"Набор срезов изменился. Повторите предпросмотр.")
                    accepted = datetime.now(timezone.utc).isoformat()
                    for entry in plan:
                        i=entry["id"]
                        replacement=timeline.for_slice(spec,entry["day"])
                        if timeline.barred(db,connection,table,replacement):
                            raise error(409, "Основание утратило силу для одного из срезов.")
                        rule_repeal.close_incidents(db,user,connection,table,i,accepted,"amended",spec["valid_from"])
                        db.execute("""UPDATE custom_rules SET spec=?,secret_key=?,interval_seconds=?,
                            next_at=CASE WHEN enabled THEN ? END,
                            confirmed_input=NULL,status=CASE WHEN enabled THEN 'pending' ELSE 'paused' END,
                            checked_at=NULL,failures=0,detail=''
                            WHERE rowid=? AND connection_id=?""",
                            (json.dumps(replacement,ensure_ascii=False),key,interval,time.time(),i,connection))
                        timeline.edition(db,connection,i,replacement,accepted)
                    for entry in plan:
                        if not entry["paused"]:
                            support.register(db,connection,table,entry["id"],timeline.for_slice(spec,entry["day"]))
                    db.execute("DELETE FROM custom_rules WHERE token=?",(body.token,))
                    if owner(request) != user:
                        raise error(403,"Доступ изменился.")
                    scheduled = [x["day"] for x in plan if not x["paused"]]
                    return {"enabled":bool(scheduled),"queued":scheduled,
                            "paused":[x["day"] for x in plan if x["paused"]]}
                count = db.execute("""SELECT count(*) FROM custom_rules r JOIN connections c ON c.id=r.connection_id
                                    WHERE c.user_id=? AND r.enabled=1""", (user,)).fetchone()[0]
                if count >= 32:
                    raise error(409, "Уже запущено 32 проверки. Приостанови одну из них.")
                duplicate = db.execute("""SELECT 1 FROM custom_rules WHERE connection_id=? AND table_name=?
                                        AND enabled=1 AND spec=?""", (rule["connection_id"], rule["table_name"],
                                                                     rule["spec"])).fetchone()
                if duplicate:
                    raise error(409, "Такое правило уже включено.")
            db.execute("""UPDATE custom_rules SET enabled=?, interval_seconds=?, next_at=?, status=?,
                        failures=0,detail='',confirmed_input=NULL WHERE token=?""",
                       (enabled, interval, time.time(), "pending" if enabled else "paused", body.token))
            if action=="confirm":
                timeline.edition(db,connection,rule["rid"],spec)
                regulatory_archive.request(state, db)
            if enabled:
                support.register(db,connection,table,rule["rid"],spec)
        return {"enabled": enabled}

    @app.post("/api/rules/confirm")
    def confirm(request: Request, body: Confirmation):
        return update(request, body, "confirm")

    @app.post("/api/rules/pause")
    def pause(request: Request, body: Token):
        return update(request, body, "pause")

    @app.post("/api/rules/resume")
    def resume(request: Request, body: Token):
        return update(request, body, "resume")

    @app.get("/api/rules")
    def listing(request: Request):
        user = owner(request)
        with state.transaction() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT r.rowid AS rule_id, token, connection_id AS id, table_name AS 'table',
                    (SELECT min(a.effective_on) FROM rule_repeals a JOIN rule_editions e
                        ON e.connection_id=a.connection_id AND e.family=a.family
                        WHERE e.rule_id=r.rowid AND e.connection_id=r.connection_id AND e.superseded_at IS NULL)
                        AS repealed_from,
                    json_extract(spec,'$.report_date') AS report_date,json_extract(spec,'$.valid_from') AS valid_from,
                    json_extract(spec,'$.valid_to') AS valid_to, json_extract(spec,'$.evidence.id') AS candidate,
                    json_extract(profile,'$.label') AS label, json_extract(spec,'$.summary') AS summary,
                    json_extract(spec,'$.standard') AS standard, json_extract(spec,'$.form') AS form,
                    json_extract(spec,'$.scope') AS scope, status, detail, checked_at, failures, interval_seconds,
                    CASE WHEN enabled THEN next_at END AS next_at FROM custom_rules r
                    JOIN connections c ON c.id=r.connection_id
                    WHERE c.user_id=? AND interval_seconds IS NOT NULL AND r.status!='archived'
                    ORDER BY enabled DESC, r.rowid DESC""", (user,))
            return [dict(row) for row in rows]
