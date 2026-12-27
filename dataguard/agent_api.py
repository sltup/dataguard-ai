"""FastAPI routes and graph state for the workspace agent."""

from datetime import date
from threading import BoundedSemaphore
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from .agent_graph import build_graph
from .agent_provider import available_models
from .agent_history import remember, setup_history
from .product_controls import PRODUCT_SCOPES


class AgentQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=700)
    project: str | None = Field(default=None, max_length=256)
    use_model: bool = False
    provider: Literal["local", "external", "gemini"] = "local"
    model: str | None = Field(default=None, min_length=1, max_length=96)
    incident_id: int | None = Field(default=None, gt=0, lt=10**18)
    connection_id: int | None = Field(default=None, gt=0, lt=2**63)
    table: str | None = Field(default=None, min_length=1, max_length=120)

    regulation: Literal["library", "basic", "universal", "systemic", "group", "systemic_group", "settlement_group", "basel",
                        "payment_days", "mpl_universal", "mpl_mfo"] | None = None
    product_confirmed: bool = False
    report_date: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    @model_validator(mode="after")
    def check_scope(self):
        if self.product_confirmed != (self.regulation in PRODUCT_SCOPES):
            raise ValueError("Confirm applicability for product checks.")
        if (self.connection_id is None) != (self.table is None):
            raise ValueError("A sheet requires both a connection and table.")
        if self.incident_id is not None and (self.connection_id is not None or self.project):
            raise ValueError("An incident has its own scope.")
        if self.regulation == "library" and (self.connection_id or self.incident_id or self.project):
            raise ValueError("The library is public.")
        if self.regulation and self.regulation != "library":
            if not self.connection_id or not self.report_date:
                raise ValueError("Select a sheet and a reporting date.")
            date.fromisoformat(self.report_date)
        elif self.report_date is not None:
            raise ValueError("Select a regulatory scope.")
        if self.provider != "local" and self.use_model:
            raise ValueError("Select exactly one provider.")
        if self.model is not None or self.provider == "gemini":
            if {"provider":self.provider, "model":self.model} not in available_models():
                raise ValueError("Select an enabled model.")
        if any("\0" in text for text in (self.question, self.project or "", self.table or "")):
            raise ValueError("Invalid input.")
        return self


def create_agent_app(server, error_type, cookie_name):
    setup_history(server.state)
    app = FastAPI(title="DataGuard AI", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.graph = build_graph(server, error_type)
    slots = BoundedSemaphore(4)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({"error": "Проверь вопрос и выбранный источник."}, 400)

    @app.exception_handler(error_type)
    async def error_response(request, error):
        return JSONResponse({"error": str(error)}, error.status)

    @app.get("/api/agent/models")
    def models(request: Request):
        if not server.state.user(request.cookies.get(cookie_name)):
            raise error_type(401, "Войди в рабочее пространство.")
        return JSONResponse({"models":available_models()},headers={"Cache-Control":"no-store"})

    @app.post("/api/agent/search")
    async def search(query: AgentQuery, request: Request):
        if (request.headers.getlist("origin") != [server.origin]
                or request.headers.getlist("host") != [server.expected_host]):
            raise error_type(403, "Запрос отклонён.")
        token = request.cookies.get(cookie_name)
        user = await run_in_threadpool(server.state.user, token)
        if not user:
            raise error_type(401, "Войди в рабочее пространство.")
        if not slots.acquire(blocking=False):
            raise error_type(429, "Агент занят. Повтори вопрос через несколько секунд.")
        try:
            with tracing_context(enabled=False):
                final = await app.state.graph.ainvoke({"owner": user[0], "query": query.model_dump()})
            if await run_in_threadpool(server.state.user, token) != user:
                raise error_type(401, "Сеанс завершён.")
            await run_in_threadpool(remember, server.state, user[0], query.model_dump(), final["result"])
            return JSONResponse(final["result"], headers={"Cache-Control": "no-store"})
        finally:
            slots.release()

    return app
