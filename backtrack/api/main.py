"""FastAPI app: `uvicorn backtrack.api.main:app --reload`. OpenAPI docs at /docs."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import ConnectionPool
from starlette.exceptions import HTTPException as StarletteHTTPException

from backtrack import __version__
from backtrack.api import (
    routes_admin,
    routes_ask,
    routes_rows,
    routes_stream,
    routes_timeline,
    routes_undo,
)
from backtrack.api.common import ApiError, error_body, ok
from backtrack.ask.llm import LLM, OpenAICompatLLM
from backtrack.config import Settings, get_settings
from backtrack.undo import UndoError

log = logging.getLogger("backtrack.api")
WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
STATUS_CODES = {400: "bad_request", 404: "not_found", 405: "method_not_allowed", 409: "conflict"}


def _configure_connection(conn: psycopg.Connection[Any]) -> None:
    conn.execute("set timezone = 'UTC'")  # API timestamps are always UTC


def create_app(settings: Settings | None = None, llm: LLM | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.pool.open(wait=False)
        try:
            yield
        finally:
            app.state.pool.close()

    app = FastAPI(
        title="Agent Backtrack",
        version=__version__,
        description="Ctrl+Z for Postgres and the AI agents touching it.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.llm = llm or OpenAICompatLLM(settings)
    app.state.pool = ConnectionPool(
        settings.database_url,
        kwargs={"autocommit": True},
        min_size=1,
        max_size=10,
        open=False,
        name="backtrack-admin",
        configure=_configure_connection,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError) -> Any:
        return ok(error_body(e.code, e.message, e.details), e.status)

    @app.exception_handler(UndoError)
    async def _undo_error(_: Request, e: UndoError) -> Any:
        return ok(error_body(e.code, e.message, e.details), e.http_status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError) -> Any:
        errors = [
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in e.errors()
        ]
        return ok(error_body("validation_error", "Invalid request.", {"errors": errors}), 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> Any:
        return ok(
            error_body(STATUS_CODES.get(e.status_code, "http_error"), str(e.detail)), e.status_code
        )

    @app.exception_handler(psycopg.OperationalError)
    async def _db_down(_: Request, e: psycopg.OperationalError) -> Any:
        return ok(error_body("database_unavailable", str(e)), 503)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, e: Exception) -> Any:
        log.exception("unhandled error")
        return ok(error_body("internal_error", f"{type(e).__name__}: {e}"), 500)

    for module in (
        routes_admin,
        routes_timeline,
        routes_rows,
        routes_undo,
        routes_ask,
        routes_stream,
    ):
        app.include_router(module.router)

    # Serve the built UI (npm run build) from the same process, if present.
    if WEB_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise ApiError(404, "not_found", f"No route /{path}")
            candidate = WEB_DIST / path
            if path and candidate.is_file() and WEB_DIST in candidate.resolve().parents:
                return FileResponse(candidate)
            return FileResponse(WEB_DIST / "index.html")

    return app


app = create_app()
