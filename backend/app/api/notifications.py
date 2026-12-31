"""In-app notifications center API and helper."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import get_current_user
from app.models import Notification, User

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    title: str
    body: str
    ref_id: str
    read_at: str | None = None
    created_at: str


class NotificationListResponse(BaseModel):
    items: list[NotificationOut]
    unread_count: int


def push_notification(
    db: Session,
    user_id: int,
    *,
    kind: str,
    title: str,
    body: str = "",
    ref_id: str = "",
) -> Notification:
    """Insert a persisted in-app notification inside the caller's DB transaction."""
    row = Notification(
        user_id=user_id,
        kind=(kind or "system")[:32],
        title=(title or "")[:120],
        body=body or "",
        ref_id=(ref_id or "")[:128],
        read_at=None,
        created_at=utc_iso(),
    )
    db.add(row)
    db.flush()
    return row


@router.get("", response_model=NotificationListResponse, operation_id="listNotifications")
def list_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NotificationListResponse:
    rows = db.scalars(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(desc(Notification.id))
        .limit(limit)
    ).all()
    unread = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == user.id,
                Notification.read_at.is_(None),
            )
        )
        or 0
    )
    return NotificationListResponse(
        items=[NotificationOut.model_validate(r) for r in rows],
        unread_count=unread,
    )


@router.post("/{notification_id}/read", operation_id="markNotificationRead")
def mark_read(
    notification_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    with atomic_write_tx(db):
        row = db.get(Notification, notification_id)
        if not row or row.user_id != user.id:
            raise AppError(404, "NOTIFICATION_NOT_FOUND", "通知不存在")
        if row.read_at is None:
            row.read_at = utc_iso()
            db.flush()
    return {"ok": True, "id": notification_id}


@router.post("/read-all", operation_id="markAllNotificationsRead")
def mark_all_read(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    with atomic_write_tx(db):
        now_ts = utc_iso()
        db.execute(
            update(Notification)
            .where(Notification.user_id == user.id, Notification.read_at.is_(None))
            .values(read_at=now_ts)
        )
    return {"ok": True}
