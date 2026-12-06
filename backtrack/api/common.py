"""Shared API plumbing: connection dependency, error envelope, exact JSON responses."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
from fastapi import Request, Response

from backtrack.ask.llm import LLM
from backtrack.config import Settings
from backtrack.undo.planner import dumps_exact


class ApiError(Exception):
    """Rendered as {"error": {"code", "message", "details"}} with the given status."""

    def __init__(
        self, status: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class ExactJSONResponse(Response):
    """JSON with exact numbers: numeric(10,2) 21.50 stays 21.50 (FastAPI's encoder would turn
    Decimals into floats or strings)."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return dumps_exact(content).encode()


def ok(content: Any, status_code: int = 200) -> ExactJSONResponse:
    if hasattr(content, "model_dump"):
        content = content.model_dump()
    return ExactJSONResponse(content, status_code=status_code)


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def get_conn(request: Request) -> Iterator[psycopg.Connection[Any]]:
    with request.app.state.pool.connection() as conn:
        yield conn


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_llm(request: Request) -> LLM:
    llm: LLM = request.app.state.llm
    return llm
