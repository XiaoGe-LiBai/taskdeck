"""Admin audit logs inspection endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import AuditLog
from app.schemas.admin import AuditLogItem, AuditLogListResponse

router = APIRouter(tags=["admin-audit"])


@router.get("/audit-logs", response_model=AuditLogListResponse, operation_id="adminListAuditLogs")
def list_audit_logs(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    action: str | None = Query(default=None),
    target_type: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> AuditLogListResponse:
    stmt = select(AuditLog)
    count_stmt = select(func.count(AuditLog.id))

    if action:
        stmt = stmt.where(AuditLog.action == action)
        count_stmt = count_stmt.where(AuditLog.action == action)
    if target_type:
        stmt = stmt.where(AuditLog.target_type == target_type)
        count_stmt = count_stmt.where(AuditLog.target_type == target_type)
    if request_id:
        stmt = stmt.where(AuditLog.request_id == request_id)
        count_stmt = count_stmt.where(AuditLog.request_id == request_id)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(desc(AuditLog.id)).offset((page - 1) * size).limit(size)
    ).all()
    return AuditLogListResponse(
        items=[AuditLogItem.model_validate(r) for r in rows],
        total=total,
        page=page,
        size=size,
    )
