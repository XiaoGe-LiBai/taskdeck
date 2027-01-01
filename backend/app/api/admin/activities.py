"""Admin activity (Project) CRUD, live enrollment counts, bulk status, and enrollment list."""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, Request
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pydantic import BaseModel, Field

from app.api.activities import (
    _build_task_mode_pre_post,
    _get_task_sync_lock,
    _load_project_sync_plan,
    _mask_command_for_log,
    _match_panel_task,
    _sync_project_aggregated_to_ql,
    get_live_enrolled_counts,
)
from app.api.notifications import push_notification
from app.core import db as core_db
from app.core.db import atomic_write_tx, get_db, run_in_db, utc_iso
from app.core.errors import AppError
from app.core.redact import redact_text
from app.deps import require_admin
from app.models import (
    ActivityResult,
    Project,
    ProjectEnrollment,
    ServiceEndpoint,
    TaskRun,
    User,
    UserBoundAccount,
)
from app.schemas.admin import (
    AdminActivityBulkStatusRequest,
    AdminActivityCreateRequest,
    AdminActivityEnrollmentItem,
    AdminActivityEnrollmentsResponse,
    AdminActivityItem,
    AdminActivityListResponse,
    AdminActivityUpdateRequest,
)
from app.schemas.common import ActionMessageResponse
from app.services import daidai_async, qinglong_async
from app.services.events import event_bus
from app.services.ledger import credit_points, write_audit_log

router = APIRouter(tags=["admin-activities"])


_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _normalize_task_inject_var(raw: str | None) -> str:
    val = (raw or "").strip() or "YYB_SERVER"
    if not _VAR_NAME_RE.match(val):
        raise AppError(
            400,
            "INVALID_INJECT_VAR_NAME",
            "账号注入变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）",
        )
    if qinglong_async.is_protected_task_var(val):
        raise AppError(
            400,
            "PROTECTED_VAR_NAME",
            f"变量 {val} 为全局密钥或面板保留变量（YYB_API_KEY / YYB_PROTOCOL_TOKEN / TTOCR_APPKEY / MI_COMMUNITY_NOTIFY / DAIDAI_*），禁止按任务覆盖",
        )
    return val


def _validate_task_env_overrides(raw: str | None) -> str | None:
    cleaned = (raw or "").strip() or None
    if not cleaned:
        return None
    bad = qinglong_async.find_protected_task_env_vars(cleaned)
    if bad:
        raise AppError(
            400,
            "PROTECTED_VAR_NAME",
            f"附加环境变量包含受保护的全局/保留变量（{', '.join(bad)}），禁止按任务覆盖",
        )
    return cleaned


def _normalize_mini_program_link(raw: str | None) -> str | None:
    if raw is None:
        return None
    lines = [line.strip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned or None


def _to_admin_item(row: Project, live_enrolled_count: int) -> AdminActivityItem:
    item = AdminActivityItem.model_validate(row)
    item.enrolled_count = live_enrolled_count
    return item


def _validate_channel_and_endpoints(
    db: Session,
    *,
    channel: str,
    bind_type: str,
    endpoint_id: int | None,
    ql_endpoint_id: int | None,
    env_name: str,
) -> str:
    """Enforce coherent channel / bind_type / endpoint pairing. Returns normalized bind_type."""
    if channel == "yyb":
        effective_bind = "yyb_qr"
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None:
                raise AppError(404, "ENDPOINT_NOT_FOUND", "关联服务端点不存在")
            if ep.kind != "yyb":
                raise AppError(400, "INVALID_ENDPOINT_KIND", "YYB 活动主端点必须是应用宝（yyb）节点")
    elif channel == "qinglong":
        if bind_type not in ("env", "config"):
            raise AppError(
                400,
                "INVALID_BIND_TYPE",
                "青龙活动仅支持环境变量（env）或配置文件（config）模式",
            )
        effective_bind = bind_type
        if endpoint_id is None:
            raise AppError(
                400,
                "ENDPOINT_REQUIRED",
                "青龙活动必须选择青龙节点",
            )
        ep = db.get(ServiceEndpoint, endpoint_id)
        if ep is None:
            raise AppError(404, "ENDPOINT_NOT_FOUND", "关联服务端点不存在")
        if ep.kind != "qinglong":
            raise AppError(400, "INVALID_ENDPOINT_KIND", "青龙活动主端点必须是青龙（qinglong）节点")
        if not env_name.strip():
            label = "环境变量名" if bind_type == "env" else "config.sh 变量名"
            raise AppError(
                400,
                "ENV_NAME_REQUIRED",
                f"青龙 {bind_type} 活动必须填写{label}（env_name）",
            )
    else:
        raise AppError(400, "INVALID_CHANNEL", "仅支持 yyb 或 qinglong 活动类型")

    if ql_endpoint_id is not None:
        ql_ep = db.get(ServiceEndpoint, ql_endpoint_id)
        if ql_ep is None or ql_ep.kind not in ("qinglong", "daidai"):
            raise AppError(400, "INVALID_QL_ENDPOINT", "关联调度面板节点不存在或类型不是 qinglong / daidai")

    return effective_bind


@router.get(
    "/activities",
    response_model=AdminActivityListResponse,
    operation_id="adminListActivities",
)
def list_activities(db: Session = Depends(get_db)) -> AdminActivityListResponse:
    rows = db.scalars(select(Project).order_by(Project.sort_order, Project.id)).all()
    live_counts = get_live_enrolled_counts(db, [r.id for r in rows])
    return AdminActivityListResponse(
        items=[_to_admin_item(r, live_counts.get(r.id, 0)) for r in rows],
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

        effective_bind = _validate_channel_and_endpoints(
            db,
            channel=payload.channel,
            bind_type=payload.bind_type,
            endpoint_id=payload.endpoint_id,
            ql_endpoint_id=payload.ql_endpoint_id,
            env_name=payload.env_name,
        )

        is_task_mode = payload.channel == "yyb" and payload.ql_endpoint_id is not None and payload.ql_sync_mode == "task"
        row = Project(
            project_key=project_key,
            channel=payload.channel,
            category=payload.category.strip(),
            name=payload.name.strip(),
            description=payload.description.strip(),
            bind_type=effective_bind,
            env_name=payload.env_name.strip(),
            endpoint_id=payload.endpoint_id,
            ql_endpoint_id=payload.ql_endpoint_id if payload.channel == "yyb" else None,
            ql_sync_mode=payload.ql_sync_mode if payload.channel == "yyb" else payload.bind_type,
            inject_var_name=_normalize_task_inject_var(payload.inject_var_name) if is_task_mode else "",
            inject_format=payload.inject_format if is_task_mode else "at",
            inject_server_prefix=(payload.inject_server_prefix or "").strip() if is_task_mode else "",
            task_env_overrides=_validate_task_env_overrides(payload.task_env_overrides) if is_task_mode else None,
            pre_run_command=((payload.pre_run_command or "").strip() or None) if is_task_mode else None,
            post_run_command=((payload.post_run_command or "").strip() or None) if is_task_mode else None,
            pre_run_fail_abort=bool(payload.pre_run_fail_abort) if is_task_mode else True,
            points_cost=payload.points_cost,
            priority_cost=payload.priority_cost,
            reward_hint=payload.reward_hint.strip(),
            schedule_hint=payload.schedule_hint.strip(),
            mini_program_link=_normalize_mini_program_link(payload.mini_program_link),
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

        item = _to_admin_item(row, 0)
        write_audit_log(
            db,
            admin,
            action="admin.activity.create",
            target_type="project",
            target_id=row.id,
            before_obj={},
            after_obj=item.model_dump(),
        )
        return item


@router.post(
    "/activities/bulk-status",
    response_model=ActionMessageResponse,
    operation_id="adminBulkUpdateActivityStatus",
)
def bulk_update_activity_status(
    payload: AdminActivityBulkStatusRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    ids = list(dict.fromkeys(payload.activity_ids))
    with atomic_write_tx(db):
        rows = db.scalars(select(Project).where(Project.id.in_(ids))).all()
        if not rows:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "未找到目标活动")
        updated = 0
        for row in rows:
            if row.status != payload.status:
                before = {"status": row.status}
                row.status = payload.status
                write_audit_log(
                    db,
                    admin,
                    action="admin.activity.bulk_status",
                    target_type="project",
                    target_id=row.id,
                    before_obj=before,
                    after_obj={"status": payload.status},
                )
                updated += 1
        db.flush()
    label = "启用" if payload.status == "enabled" else "停用"
    return ActionMessageResponse(ok=True, message=f"已批量{label} {updated} 个活动")


@router.get(
    "/activities/{activity_id}/enrollments",
    response_model=AdminActivityEnrollmentsResponse,
    operation_id="adminListActivityEnrollments",
)
def list_activity_enrollments(
    activity_id: int,
    db: Session = Depends(get_db),
) -> AdminActivityEnrollmentsResponse:
    project = db.get(Project, activity_id)
    if not project:
        raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")

    rows = db.scalars(
        select(ProjectEnrollment)
        .where(ProjectEnrollment.project_id == activity_id)
        .order_by(desc(ProjectEnrollment.priority_weight), ProjectEnrollment.id.asc())
    ).all()

    user_ids = list({r.user_id for r in rows})
    users_map = (
        {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
        if user_ids
        else {}
    )
    all_acc_ids: set[int] = set()
    row_selected_ids: dict[int, list[int]] = {}
    for r in rows:
        sids: list[int] = []
        if r.preferences_json:
            try:
                parsed = json.loads(r.preferences_json)
                raw_ids = parsed.get("bound_account_ids") if isinstance(parsed, dict) else None
                if isinstance(raw_ids, list):
                    for item in raw_ids:
                        if isinstance(item, int) and item not in sids:
                            sids.append(item)
            except Exception:
                pass
        if not sids and r.bound_account_id is not None:
            sids.append(int(r.bound_account_id))
        row_selected_ids[r.id] = sids
        all_acc_ids.update(sids)

    acc_map = (
        {
            a.id: a
            for a in db.scalars(
                select(UserBoundAccount).where(UserBoundAccount.id.in_(list(all_acc_ids)))
            ).all()
        }
        if all_acc_ids
        else {}
    )

    items: list[AdminActivityEnrollmentItem] = []
    enrolled_count = 0
    for r in rows:
        if r.status == "enrolled":
            enrolled_count += 1
        u = users_map.get(r.user_id)
        sids = row_selected_ids.get(r.id, [])
        labels: list[str] = []
        for aid in sids:
            acc = acc_map.get(aid)
            if acc is not None:
                labels.append(acc.nickname or acc.external_ref)
            else:
                labels.append(f"#{aid}")
        acc_label = " / ".join(labels)
        items.append(
            AdminActivityEnrollmentItem(
                id=r.id,
                user_id=r.user_id,
                user_email=u.email if u else f"user#{r.user_id}",
                user_nickname=u.nickname if u else "",
                bound_account_id=r.bound_account_id,
                bound_account_label=acc_label,
                bound_account_labels=labels,
                status=r.status,
                points_cost=int(r.points_cost or 0),
                priority_cost=int(r.priority_cost or 0),
                priority_weight=int(r.priority_weight or 0),
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
        )

    return AdminActivityEnrollmentsResponse(
        activity_id=project.id,
        activity_name=project.name,
        enrolled_count=enrolled_count,
        items=items,
    )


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

        live_before = get_live_enrolled_counts(db, [row.id]).get(row.id, 0)
        before = _to_admin_item(row, live_before).model_dump()

        if payload.project_key is not None:
            new_key = payload.project_key.strip()
            dup = db.scalar(
                select(Project.id).where(Project.project_key == new_key, Project.id != activity_id)
            )
            if dup is not None:
                raise AppError(409, "ACTIVITY_KEY_EXISTS", "活动标识已存在")
            row.project_key = new_key

        next_channel = payload.channel if payload.channel is not None else row.channel
        next_bind = payload.bind_type if payload.bind_type is not None else row.bind_type
        next_ep_id = (
            payload.endpoint_id if "endpoint_id" in payload.model_fields_set else row.endpoint_id
        )
        next_ql_id = (
            payload.ql_endpoint_id
            if "ql_endpoint_id" in payload.model_fields_set
            else row.ql_endpoint_id
        )
        next_env_name = payload.env_name.strip() if payload.env_name is not None else row.env_name
        effective_bind = _validate_channel_and_endpoints(
            db,
            channel=next_channel,
            bind_type=next_bind,
            endpoint_id=next_ep_id,
            ql_endpoint_id=next_ql_id,
            env_name=next_env_name,
        )
        row.channel = next_channel
        row.bind_type = effective_bind
        row.endpoint_id = next_ep_id
        row.ql_endpoint_id = next_ql_id if next_channel == "yyb" else None
        if next_channel == "yyb":
            if payload.ql_sync_mode is not None:
                row.ql_sync_mode = payload.ql_sync_mode
        else:
            row.ql_sync_mode = effective_bind
        row.env_name = next_env_name

        next_is_task_mode = (
            row.channel == "yyb" and row.ql_endpoint_id is not None and row.ql_sync_mode == "task"
        )
        if not next_is_task_mode:
            row.inject_var_name = ""
            row.inject_format = "at"
            row.inject_server_prefix = ""
            row.task_env_overrides = None
            row.pre_run_command = None
            row.post_run_command = None
            row.pre_run_fail_abort = True
        else:
            if payload.inject_var_name is not None:
                row.inject_var_name = _normalize_task_inject_var(payload.inject_var_name)
            elif not (row.inject_var_name or "").strip():
                row.inject_var_name = "YYB_SERVER"
            if payload.inject_format is not None:
                row.inject_format = payload.inject_format
            if payload.inject_server_prefix is not None:
                row.inject_server_prefix = payload.inject_server_prefix.strip()
            if "task_env_overrides" in payload.model_fields_set:
                row.task_env_overrides = _validate_task_env_overrides(payload.task_env_overrides)
            if "pre_run_command" in payload.model_fields_set:
                row.pre_run_command = (payload.pre_run_command or "").strip() or None
            if "post_run_command" in payload.model_fields_set:
                row.post_run_command = (payload.post_run_command or "").strip() or None
            if payload.pre_run_fail_abort is not None:
                row.pre_run_fail_abort = bool(payload.pre_run_fail_abort)

        if payload.category is not None:
            row.category = payload.category.strip()
        if payload.name is not None:
            row.name = payload.name.strip()
        if payload.description is not None:
            row.description = payload.description.strip()
        if payload.env_name is not None:
            row.env_name = payload.env_name.strip()
        if payload.points_cost is not None:
            row.points_cost = payload.points_cost
        if payload.priority_cost is not None:
            row.priority_cost = payload.priority_cost
        if payload.reward_hint is not None:
            row.reward_hint = payload.reward_hint.strip()
        if payload.schedule_hint is not None:
            row.schedule_hint = payload.schedule_hint.strip()
        if "mini_program_link" in payload.model_fields_set:
            row.mini_program_link = _normalize_mini_program_link(payload.mini_program_link)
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
        after_item = _to_admin_item(row, live_before)
        write_audit_log(
            db,
            admin,
            action="admin.activity.update",
            target_type="project",
            target_id=activity_id,
            before_obj=before,
            after_obj=after_item.model_dump(),
        )
        return after_item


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

        active_enrollments = int(
            db.scalar(
                select(func.count(ProjectEnrollment.id)).where(
                    ProjectEnrollment.project_id == activity_id,
                    ProjectEnrollment.status == "enrolled",
                )
            )
            or 0
        )
        if active_enrollments > 0:
            raise AppError(
                409,
                "ACTIVITY_HAS_ENROLLMENTS",
                f"该活动当前有 {active_enrollments} 人报名中，禁止物理删除，请改为「停用」",
            )

        hist_enrollments = int(
            db.scalar(
                select(func.count(ProjectEnrollment.id)).where(
                    ProjectEnrollment.project_id == activity_id
                )
            )
            or 0
        )
        hist_results = int(
            db.scalar(
                select(func.count(ActivityResult.id)).where(
                    ActivityResult.project_id == activity_id
                )
            )
            or 0
        )
        if hist_enrollments > 0 or hist_results > 0:
            raise AppError(
                409,
                "ACTIVITY_DELETE_PROTECTED",
                "该活动已有历史报名或开奖记录，禁止物理删除以保护流水溯源，请改为「停用」",
            )

        before = _to_admin_item(row, 0).model_dump()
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


@router.post(
    "/activities/{activity_id}/sync-task",
    response_model=ActionMessageResponse,
    operation_id="adminSyncActivityTask",
)
async def sync_activity_task(
    activity_id: int,
    request: Request,
    admin: User = Depends(require_admin),
) -> ActionMessageResponse:
    """Manually push aggregated account variables or task_before/task_after directly to QingLong / Daidai."""
    http_client = getattr(request.app.state, "http_client", None)
    ok, msg = await _sync_project_aggregated_to_ql(activity_id, client=http_client)
    return ActionMessageResponse(ok=ok, message=msg)


class ActivityRunTaskResponse(BaseModel):
    ok: bool = True
    run_id: int
    status: str
    panel_kind: str
    panel_task_id: int | None = None
    message: str
    effective_pre_masked: str = ""


@router.post(
    "/activities/{activity_id}/run-task",
    response_model=ActivityRunTaskResponse,
    operation_id="adminRunActivityTask",
)
async def run_activity_task(
    activity_id: int,
    request: Request,
    admin: User = Depends(require_admin),
) -> ActivityRunTaskResponse:
    """Sync latest enrolled accounts into panel task_before and trigger the task once, recording TaskRun + SSE."""
    import time
    from starlette.concurrency import run_in_threadpool

    http_client = getattr(request.app.state, "http_client", None)
    plan = await run_in_threadpool(_load_project_sync_plan, activity_id)
    ql_id = plan.get("ql_endpoint_id")
    sync_mode = str(plan.get("sync_mode") or "config")
    target_kind = str(plan.get("target_kind") or "qinglong")
    project_key = str(plan.get("project_key") or f"project_{activity_id}")
    task_command = str(plan.get("task_command") or "").strip()

    if ql_id is None or sync_mode != "task" or not task_command:
        raise AppError(
            400,
            "ACTIVITY_NOT_TASK_MODE",
            "仅已配置目标面板与任务命令口令的 task 模式活动支持直接触发运行",
        )

    effective_pre, effective_post = _build_task_mode_pre_post(plan)
    masked_pre = _mask_command_for_log(redact_text(effective_pre.replace("\n", " ; "))) if effective_pre else ""
    job_key = f"activity:{project_key}"
    t0 = time.monotonic()

    def _create_run(db: Session) -> int:
        with atomic_write_tx(db):
            # Prevent overlapping manual triggers for the same activity
            running = db.scalar(
                select(TaskRun.id).where(
                    TaskRun.job_key == job_key,
                    TaskRun.status == "running",
                )
            )
            if running is not None:
                raise AppError(409, "ACTIVITY_TASK_RUNNING", "该活动任务正在运行中，请稍后再试")
            tr = TaskRun(
                job_id=None,
                job_key=job_key,
                endpoint_id=int(ql_id),
                trigger_type="manual",
                triggered_by=admin.email,
                started_at=utc_iso(),
                status="running",
                error_summary="",
                output_excerpt=f"准备同步并触发 {target_kind} 任务：{task_command}",
            )
            db.add(tr)
            db.flush()
            return int(tr.id)

    run_id = await run_in_db(_create_run)
    event_bus.publish_nowait(
        "activities",
        "activity_status",
        {"project_id": activity_id, "project_key": project_key, "status": "running", "run_id": run_id},
    )

    panel_task_id: int | None = None
    ok = False
    status_final = "failed"
    summary_msg = ""

    try:
        async with _get_task_sync_lock(target_kind, int(ql_id)):
            if target_kind == "daidai":
                tasks = await daidai_async.list_tasks(int(ql_id), client=http_client)
                matched = _match_panel_task(tasks, task_command)
                if not matched or matched.get("id") is None:
                    raise AppError(404, "PANEL_TASK_NOT_FOUND", f"在呆呆面板未找到唯一匹配任务：{task_command}")
                panel_task_id = int(matched["id"])
                await daidai_async.apply_task_command_isolation(
                    int(ql_id),
                    matched,
                    task_before=effective_pre or None,
                    task_after=effective_post or None,
                    client=http_client,
                )
                await daidai_async.run_task(int(ql_id), panel_task_id, client=http_client)
                summary_msg = f"已同步 task_before 并触发呆呆任务 #{panel_task_id}（{len(plan.get('refs') or [])} 个已选账号）"
            else:
                crons = await qinglong_async.list_crons(int(ql_id), client=http_client)
                matched = _match_panel_task(crons, task_command)
                if not matched or matched.get("id") is None:
                    raise AppError(404, "PANEL_TASK_NOT_FOUND", f"在青龙面板未找到唯一匹配任务：{task_command}")
                panel_task_id = int(matched["id"])
                await qinglong_async.apply_cron_command_isolation(
                    int(ql_id),
                    matched,
                    pre_run_command=effective_pre or None,
                    post_run_command=effective_post or None,
                    pre_run_fail_abort=bool(plan.get("pre_run_fail_abort", True)),
                    client=http_client,
                )
                await qinglong_async.run_crons(int(ql_id), [panel_task_id], client=http_client)
                summary_msg = f"已同步 task_before 并触发青龙任务 #{panel_task_id}（{len(plan.get('refs') or [])} 个已选账号）"
        ok = True
        status_final = "success"
    except (AppError, qinglong_async.QingLongError, daidai_async.DaidaiError) as exc:
        summary_msg = redact_text(getattr(exc, "message", str(exc)))
        status_final = "failed"
    except Exception as exc:
        summary_msg = redact_text(f"触发异常: {type(exc).__name__}")
        status_final = "failed"

    duration_ms = int((time.monotonic() - t0) * 1000)

    def _finish_run(db: Session) -> None:
        with atomic_write_tx(db):
            tr = db.get(TaskRun, run_id)
            if tr is not None:
                tr.finished_at = utc_iso()
                tr.duration_ms = duration_ms
                tr.status = status_final
                tr.error_summary = "" if ok else summary_msg[:500]
                tr.output_excerpt = redact_text(
                    f"{summary_msg}\ntask_before: {masked_pre}" if masked_pre else summary_msg
                )[:2000]
            write_audit_log(
                db,
                admin,
                action="admin.activity.run_task",
                target_type="project",
                target_id=activity_id,
                before_obj={"task_command": task_command, "panel_kind": target_kind},
                after_obj={
                    "ok": ok,
                    "run_id": run_id,
                    "panel_task_id": panel_task_id,
                    "effective_pre_masked": masked_pre,
                    "message": summary_msg,
                },
            )

    await run_in_db(_finish_run)
    event_bus.publish_nowait(
        "activities",
        "activity_status",
        {
            "project_id": activity_id,
            "project_key": project_key,
            "status": "completed" if ok else "enrolled",
            "run_id": run_id,
        },
    )
    event_bus.publish_nowait(
        "runtime",
        "task_run",
        {
            "run_id": run_id,
            "job_key": job_key,
            "status": status_final,
            "duration_ms": duration_ms,
            "summary": summary_msg,
        },
    )
    return ActivityRunTaskResponse(
        ok=ok,
        run_id=run_id,
        status=status_final,
        panel_kind=target_kind,
        panel_task_id=panel_task_id,
        message=summary_msg,
        effective_pre_masked=masked_pre,
    )


class ActivityResultImportItem(BaseModel):
    user_id: int | None = None
    external_ref: str = Field(default="", max_length=128)
    prize_name: str = Field(..., min_length=1, max_length=120)
    reward_points: int = Field(default=0, ge=0)
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    note: str = Field(default="", max_length=255)
    auto_pay: bool = True


class ActivityResultImportRequest(BaseModel):
    items: list[ActivityResultImportItem] = Field(..., min_length=1, max_length=200)


@router.post("/activities/{activity_id}/results", operation_id="adminImportActivityResults")
def import_activity_results(
    activity_id: int,
    payload: ActivityResultImportRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    created = 0
    skipped = 0
    paid = 0
    with atomic_write_tx(db):
        project = db.get(Project, activity_id)
        if not project:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")

        for item in payload.items:
            idem = item.idempotency_key.strip()
            exists = db.scalar(
                select(ActivityResult.id).where(ActivityResult.idempotency_key == idem)
            )
            if exists is not None:
                skipped += 1
                continue

            target_user_id = item.user_id
            if target_user_id is None and item.external_ref.strip():
                acct = db.scalar(
                    select(UserBoundAccount).where(
                        UserBoundAccount.external_ref == item.external_ref.strip()
                    )
                )
                if acct:
                    target_user_id = acct.user_id

            now_ts = utc_iso()
            status = "pending"
            paid_at = None
            if item.auto_pay and target_user_id is not None and item.reward_points > 0:
                credit_points(
                    db,
                    target_user_id,
                    item.reward_points,
                    "activity_reward",
                    ref_id=f"activity_result:{idem}",
                    operator=admin,
                    idempotency_key=f"activity_reward:{idem}",
                    note=f"活动「{project.name}」开奖奖励：{item.prize_name}",
                )
                status = "paid"
                paid_at = now_ts
                paid += 1

            row = ActivityResult(
                project_id=activity_id,
                user_id=target_user_id,
                external_ref=item.external_ref.strip(),
                prize_name=item.prize_name.strip(),
                reward_points=item.reward_points,
                status=status,
                idempotency_key=idem,
                note=item.note.strip(),
                paid_at=paid_at,
                created_at=now_ts,
            )
            db.add(row)
            db.flush()
            created += 1

            if target_user_id is not None:
                pts_text = f"，已自动发放 {item.reward_points / 100:.2f} PTS" if status == "paid" else ""
                push_notification(
                    db,
                    target_user_id,
                    kind="activity_result",
                    title=f"活动开奖：{project.name}",
                    body=f"恭喜获得「{item.prize_name}」{pts_text}",
                    ref_id=f"activity:{activity_id}",
                )

        write_audit_log(
            db,
            admin,
            action="admin.activity.results.import",
            target_type="project",
            target_id=activity_id,
            before_obj={},
            after_obj={"created": created, "skipped": skipped, "paid": paid},
        )
    return {"ok": True, "created": created, "skipped": skipped, "paid": paid}
