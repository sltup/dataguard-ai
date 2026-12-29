"""One ASGI boundary for the UI, owned data, agent, event stream and machine ingestion."""

import asyncio
import re
import sqlite3
import time
from urllib.parse import parse_qs

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response, StreamingResponse

from .agent_api import create_agent_app
from .analysis_jobs import AnalysisJobError
from .dbt_lineage import MAX_ARTIFACT_BYTES
from .excel_source import MAX_UPLOAD_BYTES
from .investigations import MAX_LINEAGE_BYTES, canonical
from .table_source import SourceError
from .rule_api import install_rule_routes
from .mart_api import install_marts
from .one_c_api import install_one_c_demo
from .one_c_file_api import MAX_PACKAGE, install_file_routes

LIMITS = {"/api/excel/inspect": MAX_UPLOAD_BYTES, "/api/marts/preview": 256_000, "/api/marts/create": 256_000, "/api/one-c/import": MAX_PACKAGE,
          "/api/rules/document": 1_400_000, "/api/excel": MAX_UPLOAD_BYTES, "/api/excel/preview": MAX_UPLOAD_BYTES, "/api/excel/repair": MAX_UPLOAD_BYTES, "/api/dbt/import": MAX_ARTIFACT_BYTES,
          "/api/v1/lineage": MAX_LINEAGE_BYTES, "/api/investigations/events": MAX_LINEAGE_BYTES}
SECURITY = {"cache-control": "no-store", "x-content-type-options": "nosniff", "x-frame-options": "DENY",
            "referrer-policy": "no-referrer", "content-security-policy":
            "default-src 'self'; style-src 'self'; font-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"}


def error(status, text):
    return JSONResponse({"error": text}, status_code=status)


class Boundary:
    def __init__(self, app, server):
        self.app, self.server = app, server

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path = scope["path"]
        started = False

        async def deliver(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message).update(SECURITY)
            await send(message)

        async def reject(status, text):
            await error(status, text)(scope, receive, deliver)

        if [h.lower() for h in headers.getlist("host")] != [self.server.expected_host]:
            return await reject(403, "Открой DataGuard по адресу рабочего пространства.")
        if scope["method"] == "POST":
            if path != "/api/v1/lineage" and headers.getlist("origin") != [self.server.origin]:
                return await reject(403, "Запрос отклонён. Повтори действие на странице DataGuard.")
            size = headers.get("content-length", "")
            if not re.fullmatch(r"[0-9]{1,10}", size) or not 1 <= int(size) <= LIMITS.get(path, 16000):
                return await reject(413, "Некорректный размер запроса.")
            if path not in ("/api/excel", "/api/excel/inspect", "/api/excel/preview", "/api/excel/repair") and headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return await reject(415, "Ожидается запрос JSON.")
        slots = self.server.stream_slots if path == "/api/monitor/events" else self.server.request_slots
        if not slots.acquire(blocking=False):
            return await reject(503, "Достигнут лимит одновременных запросов.")
        try:
            if scope["method"] == "POST":
                try:
                    raw = await asyncio.wait_for(Request(scope, receive).body(), timeout=10)
                except asyncio.TimeoutError:
                    return await reject(408, "Не удалось получить запрос целиком.")
                if len(raw) != int(size):
                    return await reject(400, "Не удалось получить запрос целиком.")
                async def replay():
                    nonlocal raw
                    if raw is None:
                        return await receive()
                    chunk, raw = raw, None
                    return {"type": "http.request", "body": chunk, "more_body": False}
                await self.app(scope, replay, deliver)
            else:
                await self.app(scope, receive, deliver)
        except Exception:
            if started:
                raise
            await reject(500, "Сервер не смог обработать запрос.")
        finally:
            slots.release()


GET = ("session", "connections", "import-log", "monitors", "monitor/incidents", "monitor/incidents/{event}",
       "jobs", "jobs/{job_id}", "jobs/{job_id}/parquet", "investigations/bank-ml", "investigations/runs",
       "investigations/runs/{run_id}", "investigations/demo/{scenario}", "investigations/passports",
       "investigations/passports/{key}", "investigations/reconciliations", "investigations/reconciliations/{key}")
POST = ("monitor/schema/catalog", "monitor/schema/preview", "monitor/schema/apply",
        "signup", "login", "logout", "connections", "connections/delete", "tables", "profile", "mart-history",
        "monthly-reporting", "monthly-cohort", "jobs/monthly-cohort", "jobs/portfolio-risk", "jobs/mart-history",
        "jobs/{job_id}/cancel", "jobs/{job_id}/retry", "monitor/settings", "monitor/pause", "monitor-demo",
        "monitor-demo/stage", "excel", "excel/inspect", "excel/preview", "excel/repair", "dbt/import", "dbt/lineage", "v1/lineage", "investigations/events",
        "investigations/ask", "investigations/passports", "investigations/passports/{key}/verify",
        "investigations/reconciliations", "investigations/reconciliations/jobs")


def create_workspace_app(server, handler, files, request_error, cookie):
    app = create_agent_app(server, request_error, cookie)
    app.add_middleware(Boundary, server=server)
    app.router.redirect_slashes = False

    @app.exception_handler(AnalysisJobError)
    async def job_error(request, exc):
        return error(exc.status, str(exc))

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return error(400, str(exc))

    @app.exception_handler(ImportError)
    async def missing(request, exc):
        return error(503, "Драйвер источника не установлен. См. инструкции в README.")

    @app.exception_handler(SourceError)
    async def unavailable(request, exc):
        return error(502, str(exc))

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    def owner(request):
        user = server.state.user(request.cookies.get(cookie))
        if not user:
            raise request_error(401, "Войди в рабочее пространство.")
        return user[0]

    install_rule_routes(app, server, owner, request_error)
    install_marts(app, server, owner, request_error, cookie)
    install_one_c_demo(app, server.state, owner, request_error)
    install_file_routes(app, server.state, owner, request_error)

    @app.get("/api/agent/cbr/{doc}/{digest}.pdf")
    def cbr_snapshot(request: Request, doc: str, digest: str):
        from .cbr import pdf
        owner(request)
        try:
            data = pdf(doc, digest)
        except (OSError, ValueError, sqlite3.Error):
            raise request_error(404, "Версия публикации ЦБ отсутствует или повреждена.") from None
        return Response(data, media_type="application/pdf", headers={
            "Content-Disposition": f'inline; filename="cbr-{doc}.pdf"',
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox",
        })

    @app.get("/api/agent/product-example/{mode}.csv")
    def product_example(request: Request, mode: str):
        from .product_controls import PRODUCT_SCOPES, SQL
        owner(request)
        if mode not in PRODUCT_SCOPES:
            raise request_error(404, "Пример не найден.")
        return Response((SQL / f"{mode}.csv").read_bytes(), media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{mode}.csv"',
        })

    @app.get("/api/agent/basel.pdf")
    def basel_snapshot(request: Request):
        from .basel import snapshot_bytes
        owner(request)
        try:
            data = snapshot_bytes()
        except (OSError, ValueError):
            raise request_error(503, "Локальный снимок Basel отсутствует или повреждён.") from None
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": 'inline; filename="basel-framework-2026-12-19.pdf"'})

    @app.get("/api/monitor/overview")
    def overview(request: Request):
        return server.state.monitor_overview(owner(request))

    @app.get("/api/monitor/events")
    async def events(request: Request):
        account = await run_in_threadpool(owner, request)
        values = parse_qs(request.url.query, max_num_fields=4)
        cursor = request.headers.get("last-event-id") or values.get("after", ["0"])[0]
        if not re.fullmatch(r"[0-9]{1,18}", cursor):
            raise request_error(400, "Недопустимый номер события.")

        async def stream():
            yield b"retry: 500\n: connected\n\n"
            after = int(cursor)
            one_c_revision = 0
            expires = time.monotonic() + 18
            heartbeat = time.monotonic() + 4
            while time.monotonic() < expires and not server.monitor_stop.is_set():
                user = await run_in_threadpool(server.state.user, request.cookies.get(cookie), with_one_c_revision=True)
                if not user or user[0] != account:
                    return
                if user[2] != one_c_revision:
                    one_c_revision = user[2]
                    # Signal only. Always reauthorize before fetching any client details.
                    yield f"event: one-c-changed\ndata: {one_c_revision}\n\n"
                for event in await run_in_threadpool(server.state.monitor_incidents, account, after):
                    after = event["id"]
                    yield f"id: {after}\nevent: incident\ndata: {canonical(event)}\n\n"
                if time.monotonic() >= heartbeat:
                    yield b": alive\n\n"
                    heartbeat = time.monotonic() + 4
                await asyncio.sleep(.35)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    def static(request: Request):
        file, content_type = files[request.url.path]
        return Response(file.read_bytes(), headers={"content-type": content_type})

    async def dispatch(request: Request):
        raw = await request.body() if request.method == "POST" else None
        return await run_in_threadpool(handler(server, request, raw).dispatch)

    for path in files:
        app.add_api_route(path, static, methods=["GET"], include_in_schema=False)
    for method, paths in (("GET", GET), ("POST", POST)):
        for path in paths:
            app.add_api_route("/api/" + path, dispatch, methods=[method], name=method.lower() + "_" + path)
    return app
