"""Admin activity (Project) CRUD endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import Project, ServiceEndpoint, User
from app.schemas.admin import (
    AdminActivityCreateRequest,
    AdminActivityItem,
    AdminActivityListResponse,
    AdminActivityUpdateRequest,
)
from app.schemas.common import ActionMessageResponse
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-activities"])


@router.get(
    "/activities",
    response_model=AdminActivityListResponse,
    operation_id="adminListActivities",
)
def list_activities(db: Session = Depends(get_db)) -> AdminActivityListResponse:
    rows = db.scalars(select(Project).order_by(Project.sort_order, Project.id)).all()
    return AdminActivityListResponse(
        items=[AdminActivityItem.model_validate(r) for r in rows],
        total=len(rows),
    )


@router.post(
    "/activities",
    response_model=AdminActivityItem,
    status_code=201,
    operation_id="adminCreateActivity",
)
def create_activity(
    payload: AdminActivityCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminActivityItem:
    project_key = payload.project_key.strip()
    with atomic_write_tx(db):
        if db.scalar(select(Project.id).where(Project.project_key == project_key)) is not None:
            raise AppError(409, "ACTIVITY_KEY_EXISTS", "活动标识已存在")

        if payload.endpoint_id is not None and db.get(ServiceEndpoint, payload.endpoint_id) is None:
            raise AppError(404, "ENDPOINT_NOT_FOUND", "关联服务端点不存在")

        if payload.ql_endpoint_id is not None:
            ql_ep = db.get(ServiceEndpoint, payload.ql_endpoint_id)
            if ql_ep is None or ql_ep.kind != "qinglong":
                raise AppError(400, "INVALID_QL_ENDPOINT", "关联青龙节点不存在或类型不是 qinglong")

        row = Project(
            project_key=project_key,
            channel=payload.channel,
            category=payload.category.strip(),
            name=payload.name.strip(),
            description=payload.description.strip(),
            bind_type=payload.bind_type,
            env_name=payload.env_name.strip(),
            endpoint_id=payload.endpoint_id,
            ql_endpoint_id=payload.ql_endpoint_id,
            points_cost=payload.points_cost,
            priority_cost=payload.priority_cost,
            reward_hint=payload.reward_hint.strip(),
            schedule_hint=payload.schedule_hint.strip(),
            min_vip_level=payload.min_vip_level,
            deadline_at=(payload.deadline_at or "").strip() or None,
            status=payload.status,
            featured=payload.featured,
            sort_order=payload.sort_order,
            enrolled_count=0,
            created_at=utc_iso(),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(409, "ACTIVITY_KEY_EXISTS", "活动标识已存在") from exc

        write_audit_log(
            db,
            admin,
            action="admin.activity.create",
            target_type="project",
            target_id=row.id,
            before_obj={},
            after_obj=AdminActivityItem.model_validate(row).model_dump(),
        )
        return AdminActivityItem.model_validate(row)


@router.put(
    "/activities/{activity_id}",
    response_model=AdminActivityItem,
    operation_id="adminUpdateActivity",
)
def update_activity(
    activity_id: int,
    payload: AdminActivityUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminActivityItem:
    with atomic_write_tx(db):
        row = db.get(Project, activity_id)
        if not row:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")

        before = AdminActivityItem.model_validate(row).model_dump()
        if payload.project_key is not None:
            new_key = payload.project_key.strip()
            dup = db.scalar(
                select(Project.id).where(Project.project_key == new_key, Project.id != activity_id)
            )
            if dup is not None:
                raise AppError(409, "ACTIVITY_KEY_EXISTS", "活动标识已存在")
            row.project_key = new_key
        if payload.channel is not None:
            row.channel = payload.channel
        if payload.category is not None:
            row.category = payload.category.strip()
        if payload.name is not None:
            row.name = payload.name.strip()
        if payload.description is not None:
            row.description = payload.description.strip()
        if payload.bind_type is not None:
            row.bind_type = payload.bind_type
        if payload.env_name is not None:
            row.env_name = payload.env_name.strip()
        if "endpoint_id" in payload.model_fields_set:
            if (
                payload.endpoint_id is not None
                and db.get(ServiceEndpoint, payload.endpoint_id) is None
            ):
                raise AppError(404, "ENDPOINT_NOT_FOUND", "关联服务端点不存在")
            row.endpoint_id = payload.endpoint_id
        if "ql_endpoint_id" in payload.model_fields_set:
            if payload.ql_endpoint_id is not None:
                ql_ep = db.get(ServiceEndpoint, payload.ql_endpoint_id)
                if ql_ep is None or ql_ep.kind != "qinglong":
                    raise AppError(400, "INVALID_QL_ENDPOINT", "关联青龙节点不存在或类型不是 qinglong")
            row.ql_endpoint_id = payload.ql_endpoint_id
        if payload.points_cost is not None:
            row.points_cost = payload.points_cost
        if payload.priority_cost is not None:
            row.priority_cost = payload.priority_cost
        if payload.reward_hint is not None:
            row.reward_hint = payload.reward_hint.strip()
        if payload.schedule_hint is not None:
            row.schedule_hint = payload.schedule_hint.strip()
        if payload.min_vip_level is not None:
            row.min_vip_level = payload.min_vip_level
        if "deadline_at" in payload.model_fields_set:
            row.deadline_at = (payload.deadline_at or "").strip() or None
        if payload.status is not None:
            row.status = payload.status
        if payload.featured is not None:
            row.featured = payload.featured
        if payload.sort_order is not None:
            row.sort_order = payload.sort_order

        db.flush()
        after = AdminActivityItem.model_validate(row).model_dump()
        write_audit_log(
            db,
            admin,
            action="admin.activity.update",
            target_type="project",
            target_id=activity_id,
            before_obj=before,
            after_obj=after,
        )
        return AdminActivityItem.model_validate(row)


@router.delete(
    "/activities/{activity_id}",
    response_model=ActionMessageResponse,
    operation_id="adminDeleteActivity",
)
def delete_activity(
    activity_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        row = db.get(Project, activity_id)
        if not row:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")
        before = AdminActivityItem.model_validate(row).model_dump()
        db.delete(row)
        db.flush()
        write_audit_log(
            db,
            admin,
            action="admin.activity.delete",
            target_type="project",
            target_id=activity_id,
            before_obj=before,
            after_obj={},
        )
    return ActionMessageResponse(ok=True, message="活动已删除")
