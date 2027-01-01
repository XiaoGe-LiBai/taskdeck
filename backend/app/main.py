"""FastAPI application entrypoint — serves /api/* and hosts Vite static dist/."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic.json_schema import models_json_schema
from starlette.concurrency import run_in_threadpool

from app.api import api_router
from app.core import db as core_db
from app.core.config import get_settings
from app.core.errors import ErrorResponse, RequestIDMiddleware, register_error_handlers
from app.core.scheduler import start_scheduler, stop_scheduler
from app.core.security import CsrfOriginMiddleware, SecurityHeadersMiddleware
from app.schemas.sse import (
    SseLogEvent,
    SseNotificationEvent,
    SseQrStatusEvent,
    SseTaskRunEvent,
)
from app.services.events import event_bus
from app.services.executor import task_executor
from app.services.seed import ensure_seed


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    def _init_db_and_seed() -> None:
        core_db.Base.metadata.create_all(bind=core_db.engine)
        with core_db.SessionLocal() as db:
            ensure_seed(db)

    await run_in_threadpool(_init_db_and_seed)

    app.state.http_client = httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(connect=3.0, read=15.0, write=10.0, pool=5.0),
    )
    if hasattr(task_executor, "set_http_client"):
        task_executor.set_http_client(app.state.http_client)
    app.state.task_executor = task_executor

    event_bus.reopen()
    settings = get_settings()
    if settings.enable_scheduler:
        await start_scheduler()

    try:
        yield
    finally:
        stop_scheduler()
        await event_bus.close()
        if hasattr(task_executor, "set_http_client"):
            task_executor.set_http_client(None)
        await app.state.http_client.aclose()


def _install_custom_openapi(app: FastAPI) -> None:
    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        sse_models = [
            (ErrorResponse, "validation"),
            (SseLogEvent, "validation"),
            (SseTaskRunEvent, "validation"),
            (SseQrStatusEvent, "validation"),
            (SseNotificationEvent, "validation"),
        ]
        _, top_level = models_json_schema(
            sse_models,
            ref_template="#/components/schemas/{model}",
        )
        defs = top_level.get("$defs", {})
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for name, model_schema in defs.items():
            components.setdefault(name, model_schema)
        app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = custom_openapi  # type: ignore[method-assign]


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="TaskDeck API",
        description="会员/自动化运营控制台 — FastAPI + Pydantic v2 + SQLAlchemy 2.0 + SSE",
        version=settings.version,
        lifespan=lifespan,
    )

    register_error_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(CsrfOriginMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    # RequestIDMiddleware added last so it is outermost across CORS, SecurityHeaders & error paths.
    app.add_middleware(RequestIDMiddleware)

    app.include_router(api_router, prefix="/api")
    _install_custom_openapi(app)

    dist_dir: Path = settings.frontend_dist_dir
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        resolved_dist = dist_dir.resolve()
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_relative_to(resolved_dist)
                and candidate.is_file()
            ):
                if candidate.name == "index.html":
                    return FileResponse(
                        str(candidate),
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                    )
                return FileResponse(str(candidate))
            return FileResponse(
                str(dist_dir / "index.html"),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )

    return app


app = create_app()
