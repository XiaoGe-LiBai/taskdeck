"""Unified error contract, AppError, RequestIDMiddleware, and FastAPI exception handlers."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextvars import ContextVar
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.redact import redact_obj, redact_text
from app.core.security import BASELINE_SECURITY_HEADERS

logger = logging.getLogger(__name__)

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")


def get_request_id() -> str:
    return _request_id_ctx.get()


class ErrorResponse(BaseModel):
    code: str
    message: str
    detail: Any | None = None
    request_id: str


class AppError(Exception):
    def __init__(
        self,
        status_code: int = 400,
        code: str = "BAD_REQUEST",
        message: str = "请求错误",
        detail: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = message if detail is None else detail
        self.headers = headers or {}


class RequestIDMiddleware:
    """Pure ASGI middleware extracting/generating X-Request-ID safely across SSE streams."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        req_id: str | None = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"x-request-id":
                candidate = value.decode("latin-1").strip()
                if _REQUEST_ID_PATTERN.match(candidate):
                    req_id = candidate
                break

        if not req_id:
            req_id = uuid.uuid4().hex

        scope.setdefault("state", {})["request_id"] = req_id
        token = _request_id_ctx.set(req_id)
        t0 = time.perf_counter()
        resp_status = 500
        path = str(scope.get("path", ""))
        method = str(scope.get("method", "GET"))

        async def send_wrapper(message: Message) -> None:
            nonlocal resp_status
            if message["type"] == "http.response.start":
                resp_status = int(message.get("status", 200))
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", req_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if scope["type"] == "http" and path.startswith("/api/") and path != "/api/health":
                dur_ms = round((time.perf_counter() - t0) * 1000, 1)
                logger.info(
                    json.dumps(
                        {
                            "event": "http_request",
                            "request_id": req_id,
                            "method": method,
                            "path": path,
                            "status": resp_status,
                            "duration_ms": dur_ms,
                        },
                        ensure_ascii=False,
                    )
                )
            _request_id_ctx.reset(token)


def _req_id_from(request: Request) -> str:
    req_id = getattr(request.state, "request_id", None)
    if isinstance(req_id, str) and req_id:
        return req_id
    return get_request_id()


def _error_json(
    status_code: int,
    code: str,
    message: str,
    detail: Any,
    request_id: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    merged_headers = dict(headers) if headers else {}
    existing_lower = {k.lower() for k in merged_headers}
    for key, value in BASELINE_SECURITY_HEADERS.items():
        if key.lower() not in existing_lower:
            merged_headers[key] = value
    merged_headers["X-Request-ID"] = request_id
    body = ErrorResponse(
        code=code,
        message=redact_text(message),
        detail=redact_obj(detail),
        request_id=request_id,
    ).model_dump()
    return JSONResponse(
        status_code=status_code,
        content=body,
        headers=merged_headers,
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        req_id = _req_id_from(request)
        return _error_json(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            detail=exc.detail,
            request_id=req_id,
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        req_id = _req_id_from(request)
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        return _error_json(
            status_code=exc.status_code,
            code=f"HTTP_{exc.status_code}",
            message=message,
            detail=exc.detail,
            request_id=req_id,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        req_id = _req_id_from(request)
        errors = exc.errors()
        first_msg = "参数校验失败"
        if errors and isinstance(errors[0], dict):
            msg = errors[0].get("msg")
            if isinstance(msg, str) and msg.strip():
                first_msg = msg.strip()
        sanitized = jsonable_encoder(
            errors,
            custom_encoder={Exception: lambda e: str(e)},
        )
        return _error_json(
            status_code=422,
            code="VALIDATION_ERROR",
            message=first_msg,
            detail=sanitized,
            request_id=req_id,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = _req_id_from(request)
        logger.exception("Unhandled exception [request_id=%s]: %s", req_id, exc)
        detail = str(exc) if get_settings().debug else None
        return _error_json(
            status_code=500,
            code="INTERNAL_ERROR",
            message="服务器内部错误",
            detail=detail,
            request_id=req_id,
        )
