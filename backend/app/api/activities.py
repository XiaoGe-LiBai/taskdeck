"""Activity center core endpoints: browse, enroll, cancel/refund, preferences, and YYB QR binding."""
from __future__ import annotations

import asyncio
import contextlib
import json

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core import db as core_db
from app.core.db import atomic_write_tx, get_db, utc_iso, utc_now
from app.core.errors import AppError
from app.deps import get_current_user, get_current_user_async, get_current_user_sse
from app.models import (
    Project,
    ProjectEnrollment,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.schemas.activities import (
    ActivityEnrollRequest,
    ActivityEnrollResponse,
    ActivityItem,
    ActivityListResponse,
    ActivityPreferences,
    YybQrStartRequest,
    YybQrStartResponse,
    YybQrStatusResponse,
)
from app.schemas.sse import SseQrStatusEvent
from app.services import qinglong_async, qrcode_svc
from app.services.events import SSE_RESPONSE_HEADERS, event_bus, parse_last_event_id
from app.services.ledger import (
    deduct_points,
    record_job_log,
    refund_enrollment_atomic,
)
from app.services.vip import (
    apply_activity_discount,
    effective_level,
    parse_utc_iso,
    vip_meta,
)

router = APIRouter(prefix="/activities", tags=["activities"])


def _parse_prefs(raw: str | None) -> ActivityPreferences:
    if not raw:
        return ActivityPreferences()
    try:
        return ActivityPreferences.model_validate(json.loads(raw))
    except Exception:
        return ActivityPreferences()


def project_to_item(
    project: Project,
    enrollment: ProjectEnrollment | None,
    pay_bps: int = 10000,
) -> ActivityItem:
    enrolled = bool(enrollment and enrollment.status == "enrolled")
    return ActivityItem(
        id=project.id,
        project_key=project.project_key,
        channel=project.channel,
        category=project.category,
        name=project.name,
        description=project.description,
        bind_type=project.bind_type,  # type: ignore[arg-type]
        env_name=project.env_name,
        endpoint_id=project.endpoint_id,
        ql_endpoint_id=project.ql_endpoint_id,
        points_cost=int(project.points_cost or 0),
        pay_points_cost=apply_activity_discount(project.points_cost, pay_bps),
        priority_cost=int(project.priority_cost or 0),
        reward_hint=project.reward_hint,
        schedule_hint=project.schedule_hint,
        min_vip_level=int(project.min_vip_level or 0),
        deadline_at=project.deadline_at,
        status=project.status,
        featured=bool(project.featured),
        enrolled_count=int(project.enrolled_count or 0),
        enrolled=enrolled,
        enrollment_status=enrollment.status if enrollment else None,
        priority_weight=int(enrollment.priority_weight or 0) if enrollment else 0,
        bound_account_id=enrollment.bound_account_id if enrollment else None,
        preferences=_parse_prefs(enrollment.preferences_json if enrollment else None),
        last_run_at=enrollment.last_run_at if enrollment else None,
    )


@router.get("", response_model=ActivityListResponse, operation_id="listActivities")
def list_activities(
    channel: str | None = Query(default=None),
    category: str | None = Query(default=None),
    enrolled_only: bool = Query(default=False),
    q: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ActivityListResponse:
    stmt = select(Project).where(Project.status == "enabled").order_by(Project.sort_order, Project.id)
    if channel and channel != "all":
        stmt = stmt.where(Project.channel == channel)
    if category and category != "all":
        stmt = stmt.where(Project.category == category)
    projects = db.scalars(stmt).all()

    enrollments = db.scalars(
        select(ProjectEnrollment).where(ProjectEnrollment.user_id == user.id)
    ).all()
    enroll_map = {e.project_id: e for e in enrollments}

    lvl = effective_level(user)
    pay_bps = int(vip_meta(lvl, db=db)["pay_bps"])

    yyb_active_count = sum(
        1
        for ep in db.scalars(
            select(ServiceEndpoint).where(
                ServiceEndpoint.kind == "yyb",
                ServiceEndpoint.enabled.is_(True),
                ServiceEndpoint.status == "active",
            )
        ).all()
    )

    items: list[ActivityItem] = []
    keyword = (q or "").strip().lower()
    active_count = 0
    for proj in projects:
        enroll = enroll_map.get(proj.id)
        item = project_to_item(proj, enroll, pay_bps)
        if item.enrolled:
            active_count += 1
        if enrolled_only and not item.enrolled:
            continue
        if keyword and keyword not in f"{proj.name} {proj.description} {proj.channel}".lower():
            continue
        items.append(item)

    return ActivityListResponse(
        items=items,
        total=len(items),
        active_count=active_count,
        yyb_standby=yyb_active_count == 0,
    )


def _resolve_ql_sync_target(
    db: Session,
    project: Project,
    user_id: int,
    bound_account_id: int | None,
) -> tuple[int | None, str, str, str]:
    """Return (ql_endpoint_id, env_name, external_ref, comment) for config.sh sync."""
    env_name = (project.env_name or "").strip()
    if not env_name:
        return None, "", "", ""

    ql_id = project.ql_endpoint_id
    if ql_id is None:
        ql_id = db.scalar(
            select(ServiceEndpoint.id)
            .where(ServiceEndpoint.kind == "qinglong", ServiceEndpoint.enabled.is_(True))
            .order_by(ServiceEndpoint.id)
            .limit(1)
        )
    if ql_id is None:
        return None, env_name, "", project.name

    external_ref = ""
    if bound_account_id is not None:
        acc = db.get(UserBoundAccount, bound_account_id)
        if acc and acc.user_id == user_id:
            external_ref = (acc.external_ref or "").strip()
    if not external_ref:
        acc_stmt = (
            select(UserBoundAccount)
            .where(UserBoundAccount.user_id == user_id, UserBoundAccount.status == "active")
            .order_by(UserBoundAccount.id.desc())
        )
        if project.endpoint_id is not None:
            acc = db.scalar(acc_stmt.where(UserBoundAccount.endpoint_id == project.endpoint_id).limit(1))
            if acc:
                external_ref = (acc.external_ref or "").strip()
        if not external_ref and project.channel in ("yyb", "qinglong"):
            acc = db.scalar(acc_stmt.where(UserBoundAccount.channel == project.channel).limit(1))
            if acc:
                external_ref = (acc.external_ref or "").strip()

    return int(ql_id), env_name, external_ref, project.name


def _enroll_activity_sync(
    activity_id: int,
    payload: ActivityEnrollRequest | None,
    user_id: int,
) -> tuple[ActivityEnrollResponse, tuple[int | None, str, str, str]]:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(401, "AUTH_REQUIRED", "请先登录")
        project = db.get(Project, activity_id)
        if not project or project.status != "enabled":
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在或已下线")

        if project.deadline_at:
            deadline = parse_utc_iso(project.deadline_at)
            if deadline is not None and deadline <= utc_now():
                raise AppError(400, "ACTIVITY_DEADLINE_PASSED", "活动报名已截止")

        lvl = effective_level(user)
        if lvl < int(project.min_vip_level or 0):
            raise AppError(
                403,
                "VIP_LEVEL_REQUIRED",
                f"需要 VIP{project.min_vip_level} 及以上等级参与",
            )

        bound_account_id = payload.bound_account_id if payload else None
        if bound_account_id is not None:
            account = db.get(UserBoundAccount, bound_account_id)
            if not account or account.user_id != user.id or account.status != "active":
                raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "指定的托管账号不可用")

        existing = db.scalar(
            select(ProjectEnrollment).where(
                ProjectEnrollment.user_id == user.id,
                ProjectEnrollment.project_id == project.id,
            )
        )
        if existing and existing.status == "enrolled":
            raise AppError(409, "ACTIVITY_ALREADY_ENROLLED", "您已报名该活动")

        prefs = payload.preferences if (payload and payload.preferences) else ActivityPreferences()
        use_priority = bool(payload and payload.use_priority)
        pay_bps = int(vip_meta(lvl, db=db)["pay_bps"])

        # VIP discount applies ONLY to points_cost; priority_cost is ALWAYS full price.
        paid_points = apply_activity_discount(project.points_cost, pay_bps)
        paid_priority = max(0, int(project.priority_cost or 0)) if use_priority else 0
        priority_weight = 1 if (use_priority and int(project.priority_cost or 0) > 0) else 0

        if paid_points > 0:
            deduct_points(
                db,
                user.id,
                paid_points,
                "enroll",
                ref_id=f"project:{project.id}",
                operator=user,
                note=f"报名活动 {project.name}",
            )
        if paid_priority > 0:
            deduct_points(
                db,
                user.id,
                paid_priority,
                "enroll_priority",
                ref_id=f"project:{project.id}",
                operator=user,
                note=f"活动优先权 {project.name}",
            )

        now_ts = utc_iso()
        prefs_json = prefs.model_dump_json()
        if existing is None:
            enrollment = ProjectEnrollment(
                user_id=user.id,
                project_id=project.id,
                bound_account_id=bound_account_id,
                status="enrolled",
                points_cost=paid_points,
                priority_cost=paid_priority,
                priority_weight=priority_weight,
                preferences_json=prefs_json,
                refunded_at=None,
                created_at=now_ts,
                updated_at=now_ts,
            )
            db.add(enrollment)
            try:
                db.flush()
            except IntegrityError as exc:
                raise AppError(409, "ACTIVITY_ALREADY_ENROLLED", "您已报名该活动") from exc
        else:
            res = db.execute(
                update(ProjectEnrollment)
                .where(
                    ProjectEnrollment.id == existing.id,
                    ProjectEnrollment.status != "enrolled",
                )
                .values(
                    status="enrolled",
                    refunded_at=None,
                    points_cost=paid_points,
                    priority_cost=paid_priority,
                    priority_weight=priority_weight,
                    bound_account_id=bound_account_id,
                    preferences_json=prefs_json,
                    updated_at=now_ts,
                )
            )
            if res.rowcount != 1:
                raise AppError(409, "ACTIVITY_ALREADY_ENROLLED", "您已报名该活动")

        db.execute(
            update(Project)
            .where(Project.id == project.id)
            .values(enrolled_count=Project.enrolled_count + 1)
        )
        balance = int(db.scalar(select(User.points_balance).where(User.id == user.id)) or 0)
        sync_target = _resolve_ql_sync_target(db, project, user.id, bound_account_id)

        record_job_log(
            db,
            f"[{user.nickname or user.email}] 已报名活动：{project.name}（偏好时段 {prefs.preferred_window}）",
            level="OK",
            channel=project.channel,
            job_key=project.project_key,
        )
        return (
            ActivityEnrollResponse(
                ok=True,
                activity_id=project.id,
                enrolled=True,
                enrollment_status="enrolled",
                paid_points=paid_points,
                paid_priority=paid_priority,
                refunded=0,
                balance=balance,
                message=f"已报名「{project.name}」",
                preferences=prefs,
            ),
            sync_target,
        )


def _record_ql_sync_log(activity_id: int, message: str, ok: bool) -> None:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        project = db.get(Project, activity_id)
        record_job_log(
            db,
            message,
            level="OK" if ok else "WARN",
            channel="qinglong",
            job_key=project.project_key if project else "ql.config_sync",
        )


@router.post(
    "/{activity_id}/enroll",
    response_model=ActivityEnrollResponse,
    operation_id="enrollActivity",
)
async def enroll_activity(
    activity_id: int,
    request: Request,
    payload: ActivityEnrollRequest | None = None,
    user: User = Depends(get_current_user_async),
) -> ActivityEnrollResponse:
    resp, (ql_id, env_name, external_ref, comment) = await run_in_threadpool(
        _enroll_activity_sync, activity_id, payload, user.id
    )
    if ql_id and env_name and external_ref:
        http_client = getattr(request.app.state, "http_client", None)
        ok, sync_msg = await qinglong_async.sync_config_sh_ref(
            ql_id,
            env_name,
            external_ref,
            action="add",
            comment=comment,
            client=http_client,
        )
        resp.ql_sync_status = "synced" if ok else "failed"
        resp.ql_sync_message = sync_msg
        if ok:
            resp.message = f"{resp.message} · {sync_msg}"
        else:
            resp.message = f"{resp.message}（{sync_msg}）"
        await run_in_threadpool(_record_ql_sync_log, activity_id, f"[config.sh 同步] {sync_msg}", ok)
    elif env_name and not external_ref:
        resp.ql_sync_status = "skipped"
        resp.ql_sync_message = "未绑定外部账号，未写入 config.sh"
    return resp


def _cancel_activity_sync(
    activity_id: int,
    user_id: int,
) -> tuple[ActivityEnrollResponse, tuple[int | None, str, str, str]]:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(401, "AUTH_REQUIRED", "请先登录")
        project = db.get(Project, activity_id)
        if not project:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")

        enrollment = db.scalar(
            select(ProjectEnrollment).where(
                ProjectEnrollment.user_id == user.id,
                ProjectEnrollment.project_id == project.id,
            )
        )
        if not enrollment or enrollment.status != "enrolled":
            return (
                ActivityEnrollResponse(
                    ok=True,
                    activity_id=project.id,
                    enrolled=False,
                    enrollment_status=enrollment.status if enrollment else "cancelled",
                    paid_points=0,
                    paid_priority=0,
                    refunded=0,
                    balance=int(user.points_balance or 0),
                    message="当前未报名该活动",
                    preferences=_parse_prefs(enrollment.preferences_json if enrollment else None),
                ),
                (None, "", "", ""),
            )

        bound_account_id = enrollment.bound_account_id
        deadline = parse_utc_iso(project.deadline_at)
        pre_deadline = deadline is None or utc_now() <= deadline

        refunded = 0
        if pre_deadline:
            refunded, _ = refund_enrollment_atomic(
                db,
                enrollment.id,
                user,
                project_name=project.name,
            )
        else:
            db.execute(
                update(ProjectEnrollment)
                .where(
                    ProjectEnrollment.id == enrollment.id,
                    ProjectEnrollment.status == "enrolled",
                )
                .values(status="cancelled", updated_at=utc_iso())
            )

        db.execute(
            update(Project)
            .where(Project.id == project.id)
            .values(
                enrolled_count=case(
                    (Project.enrolled_count > 0, Project.enrolled_count - 1),
                    else_=0,
                )
            )
        )
        balance = int(db.scalar(select(User.points_balance).where(User.id == user.id)) or 0)
        sync_target = _resolve_ql_sync_target(db, project, user.id, bound_account_id)

        record_job_log(
            db,
            f"[{user.nickname or user.email}] 已取消报名：{project.name}"
            + (f"（退分 {refunded / 100:.2f}）" if refunded > 0 else ""),
            level="INFO",
            channel=project.channel,
            job_key=project.project_key,
        )
        return (
            ActivityEnrollResponse(
                ok=True,
                activity_id=project.id,
                enrolled=False,
                enrollment_status="cancelled",
                paid_points=0,
                paid_priority=0,
                refunded=refunded,
                balance=balance,
                message=(
                    f"已取消「{project.name}」，已退回 {refunded / 100:.2f} 积分"
                    if refunded > 0
                    else f"已取消「{project.name}」"
                ),
                preferences=_parse_prefs(enrollment.preferences_json),
            ),
            sync_target,
        )


@router.post(
    "/{activity_id}/cancel",
    response_model=ActivityEnrollResponse,
    operation_id="cancelActivity",
)
async def cancel_activity(
    activity_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> ActivityEnrollResponse:
    resp, (ql_id, env_name, external_ref, comment) = await run_in_threadpool(
        _cancel_activity_sync, activity_id, user.id
    )
    if ql_id and env_name and external_ref:
        http_client = getattr(request.app.state, "http_client", None)
        ok, sync_msg = await qinglong_async.sync_config_sh_ref(
            ql_id,
            env_name,
            external_ref,
            action="remove",
            comment=comment,
            client=http_client,
        )
        resp.ql_sync_status = "synced" if ok else "failed"
        resp.ql_sync_message = sync_msg
        if ok:
            resp.message = f"{resp.message} · {sync_msg}"
        else:
            resp.message = f"{resp.message}（{sync_msg}）"
        await run_in_threadpool(_record_ql_sync_log, activity_id, f"[config.sh 同步] {sync_msg}", ok)
    return resp


@router.put(
    "/{activity_id}/preferences",
    response_model=ActivityEnrollResponse,
    operation_id="updateActivityPreferences",
)
def update_preferences(
    activity_id: int,
    prefs: ActivityPreferences,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ActivityEnrollResponse:
    with atomic_write_tx(db):
        project = db.get(Project, activity_id)
        if not project:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")

        enrollment = db.scalar(
            select(ProjectEnrollment).where(
                ProjectEnrollment.user_id == user.id,
                ProjectEnrollment.project_id == project.id,
            )
        )
        if not enrollment or enrollment.status != "enrolled":
            raise AppError(
                400,
                "ACTIVITY_NOT_ENROLLED",
                "请先完成活动报名后再保存偏好设置",
            )

        enrollment.preferences_json = prefs.model_dump_json()
        enrollment.updated_at = utc_iso()
        db.flush()

        return ActivityEnrollResponse(
            ok=True,
            activity_id=project.id,
            enrolled=True,
            enrollment_status="enrolled",
            paid_points=int(enrollment.points_cost or 0),
            paid_priority=int(enrollment.priority_cost or 0),
            refunded=0,
            balance=int(user.points_balance or 0),
            message="参与偏好已保存",
            preferences=prefs,
        )


# ---------------------------------------------------------------------------
# In-activity YYB QR binding & SSE status stream
# ---------------------------------------------------------------------------


_TERMINAL_QR_STATUSES = frozenset(("confirmed", "expired", "cancelled", "failed"))


def _is_terminal_qr_chunk(chunk: str) -> bool:
    if "event: qr_status\n" not in chunk:
        return False
    for line in chunk.splitlines():
        if line.startswith("data: "):
            try:
                payload = json.loads(line[6:])
                return payload.get("status") in _TERMINAL_QR_STATUSES
            except ValueError:
                return False
    return False


@router.post(
    "/yyb-qr/start",
    response_model=YybQrStartResponse,
    status_code=201,
    operation_id="startYybQr",
)
async def start_yyb_qr(
    request: Request,
    payload: YybQrStartRequest | None = None,
    user: User = Depends(get_current_user_async),
) -> YybQrStartResponse:
    http_client = getattr(request.app.state, "http_client", None)
    return await qrcode_svc.start_qr_session(
        user,
        endpoint_id=payload.endpoint_id if payload else None,
        project_id=payload.project_id if payload else None,
        proxy=payload.proxy if payload else None,
        http_client=http_client,
    )


@router.get("/yyb-qr/{sid}/image", operation_id="getYybQrImage")
async def get_yyb_qr_image(
    sid: str,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> Response:
    http_client = getattr(request.app.state, "http_client", None)
    img_bytes, content_type = await qrcode_svc.get_qr_image(
        sid,
        user.id,
        http_client=http_client,
    )
    return Response(
        content=img_bytes,
        media_type=content_type or "image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/yyb-qr/{sid}/status",
    response_model=YybQrStatusResponse,
    operation_id="getYybQrStatus",
)
async def get_yyb_qr_status(
    sid: str,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> YybQrStatusResponse:
    http_client = getattr(request.app.state, "http_client", None)
    return await qrcode_svc.poll_qr_status(sid, user.id, http_client=http_client)


@router.post(
    "/yyb-qr/{sid}/cancel",
    response_model=YybQrStatusResponse,
    operation_id="cancelYybQr",
)
async def cancel_yyb_qr(
    sid: str,
    user: User = Depends(get_current_user_async),
) -> YybQrStatusResponse:
    return await qrcode_svc.cancel_qr_session(sid, user.id)


@router.get("/yyb-qr/{sid}/events", operation_id="streamYybQrEvents")
async def stream_yyb_qr_events(
    sid: str,
    request: Request,
    user: User = Depends(get_current_user_sse),
) -> StreamingResponse:
    # Validate existence and ownership before opening the SSE response.
    await qrcode_svc.get_qr_snapshot(sid, user.id)
    last_id = parse_last_event_id(
        request.headers.get("Last-Event-ID") or request.query_params.get("last_event_id")
    )
    http_client = getattr(request.app.state, "http_client", None)
    topic = qrcode_svc.qr_topic(sid)

    async def _event_generator():
        poller_task: asyncio.Task[None] | None = None

        async def _poll_loop() -> None:
            while True:
                await asyncio.sleep(2.0)
                try:
                    res = await qrcode_svc.poll_qr_status(
                        sid,
                        user.id,
                        http_client=http_client,
                    )
                except AppError:
                    break
                except Exception:
                    break
                if res.status in _TERMINAL_QR_STATUSES:
                    break

        async def _load_after_subscribe(
            replay: list[object],
        ) -> list[tuple[str, SseQrStatusEvent]] | None:
            nonlocal poller_task
            if any(
                getattr(ev, "event", None) == "qr_status"
                and isinstance(getattr(ev, "data", None), dict)
                and ev.data.get("status") in _TERMINAL_QR_STATUSES
                for ev in replay
            ):
                return None

            snap = await qrcode_svc.get_qr_snapshot(sid, user.id)
            if snap.status in ("waiting", "scanned"):
                if poller_task is None:
                    poller_task = asyncio.create_task(_poll_loop())
                if last_id is not None:
                    return None

            return [
                (
                    "qr_status",
                    SseQrStatusEvent(
                        session_id=snap.session_id,
                        status=snap.status,
                        external_ref=snap.external_ref,
                        nickname=snap.nickname,
                        error_message=snap.error_message or None,
                        expires_at=snap.expires_at,
                    ),
                )
            ]

        try:
            async for chunk in event_bus.stream(
                topic,
                last_event_id=last_id,
                heartbeat_seconds=15.0,
                initial_events_fn=_load_after_subscribe,
            ):
                yield chunk
                if _is_terminal_qr_chunk(chunk):
                    break
        finally:
            if poller_task is not None and not poller_task.done():
                poller_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poller_task

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers=dict(SSE_RESPONSE_HEADERS),
    )

