"""Health, runtime status & public site info endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db, utc_iso
from app.core.scheduler import scheduler_status_label
from app.models import ServiceEndpoint
from app.schemas.common import HealthResponse, SiteInfoResponse
from app.services.ledger import get_setting_str

router = APIRouter(tags=["system"])


def _aggregate_kind_status(endpoints: list[ServiceEndpoint], kind: str) -> str:
    rows = [ep for ep in endpoints if ep.kind == kind]
    if not rows:
        return "STANDBY"
    enabled_rows = [ep for ep in rows if ep.enabled]
    if not enabled_rows:
        return "DISABLED"
    statuses = {ep.status for ep in enabled_rows}
    if "active" in statuses:
        return "ACTIVE"
    if "degraded" in statuses:
        return "DEGRADED"
    return "STANDBY"


@router.get("/health", response_model=HealthResponse, operation_id="getHealth")
def get_health(db: Session = Depends(get_db)) -> HealthResponse:
    db.execute(text("SELECT 1"))
    settings = get_settings()
    db_kind = "sqlite-wal" if settings.database_url.startswith("sqlite:") else "postgresql"
    return HealthResponse(
        status="ok",
        runtime="ACTIVE",
        version=settings.version,
        arch=settings.arch_label,
        database=db_kind,
        scheduler=scheduler_status_label(),
        server_time=utc_iso(),
    )


@router.get("/ready", operation_id="getReadiness")
def get_readiness(response: Response, db: Session = Depends(get_db)) -> dict[str, object]:
    """Readiness probe verifying DB connectivity, core tables, and scheduler state."""
    checks: dict[str, str] = {}
    ready = True
    try:
        db.execute(text("SELECT 1"))
        db.execute(text("SELECT COUNT(*) FROM users"))
        db.execute(text("SELECT COUNT(*) FROM projects"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "error"
        ready = False

    sched = scheduler_status_label()
    checks["scheduler"] = sched
    if not ready:
        response.status_code = 503
    return {
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "server_time": utc_iso(),
    }


@router.get("/site-info", response_model=SiteInfoResponse, operation_id="getSiteInfo")
def get_site_info(db: Session = Depends(get_db)) -> SiteInfoResponse:
    settings = get_settings()
    site_name = get_setting_str(db, "site_name", settings.app_name)
    tagline = get_setting_str(db, "tagline", "极简运营与自动化托管控制台")
    endpoints = db.scalars(select(ServiceEndpoint)).all()
    return SiteInfoResponse(
        site_name=site_name,
        tagline=tagline,
        version=settings.version,
        arch=settings.arch_label,
        integrations={
            "qinglong": _aggregate_kind_status(endpoints, "qinglong"),
            "yyb": _aggregate_kind_status(endpoints, "yyb"),
            "daidai": _aggregate_kind_status(endpoints, "daidai"),
        },
    )
