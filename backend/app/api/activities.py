"""Activity center core endpoints: browse, enroll, cancel/refund, preferences, and YYB QR binding."""
from __future__ import annotations

import asyncio
import contextlib
import json

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core import db as core_db
from app.core.db import atomic_write_tx, get_db, utc_iso, utc_now
from app.core.errors import AppError
from app.deps import get_current_user, get_current_user_async, get_current_user_sse
from app.models import (
    ActivityResult,
    Project,
    ProjectEnrollment,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.schemas.activities import (
    ActivityAccountsUpdateRequest,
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
from app.services import daidai_async, qinglong_async, qrcode_svc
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


def get_live_enrolled_counts(db: Session, project_ids: list[int]) -> dict[int, int]:
    """Return real count of active enrolled rows per project (status='enrolled' only)."""
    if not project_ids:
        return {}
    rows = db.execute(
        select(ProjectEnrollment.project_id, func.count(ProjectEnrollment.id))
        .where(
            ProjectEnrollment.project_id.in_(project_ids),
            ProjectEnrollment.status == "enrolled",
        )
        .group_by(ProjectEnrollment.project_id)
    ).all()
    return {int(pid): int(cnt) for pid, cnt in rows}


def _extract_selected_account_ids(enrollment: ProjectEnrollment | None) -> list[int]:
    if not enrollment:
        return []
    out: list[int] = []
    if enrollment.preferences_json:
        try:
            parsed = json.loads(enrollment.preferences_json)
            raw_ids = parsed.get("bound_account_ids") if isinstance(parsed, dict) else None
            if isinstance(raw_ids, list):
                for item in raw_ids:
                    if isinstance(item, int) and item not in out:
                        out.append(item)
        except Exception:
            pass
    if not out and enrollment.bound_account_id is not None:
        out.append(int(enrollment.bound_account_id))
    return out


def project_to_item(
    project: Project,
    enrollment: ProjectEnrollment | None,
    pay_bps: int = 10000,
    live_enrolled_count: int | None = None,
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
        ql_sync_mode=(
            getattr(project, "ql_sync_mode", "config")
            if getattr(project, "ql_sync_mode", "config") in ("config", "env", "task")
            else "config"
        ),
        points_cost=int(project.points_cost or 0),
        pay_points_cost=apply_activity_discount(project.points_cost, pay_bps),
        priority_cost=int(project.priority_cost or 0),
        reward_hint=project.reward_hint,
        schedule_hint=project.schedule_hint,
        mini_program_link=project.mini_program_link,
        min_vip_level=int(project.min_vip_level or 0),
        deadline_at=project.deadline_at,
        status=project.status,
        featured=bool(project.featured),
        enrolled_count=int(
            live_enrolled_count if live_enrolled_count is not None else (project.enrolled_count or 0)
        ),
        enrolled=enrolled,
        enrollment_status=enrollment.status if enrollment else None,
        priority_weight=int(enrollment.priority_weight or 0) if enrollment else 0,
        bound_account_id=enrollment.bound_account_id if enrollment else None,
        selected_bound_account_ids=_extract_selected_account_ids(enrollment) if enrolled else [],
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
    live_counts = get_live_enrolled_counts(db, [p.id for p in projects])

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
        item = project_to_item(proj, enroll, pay_bps, live_counts.get(proj.id, 0))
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
) -> tuple[int | None, str, str, str, str]:
    """Return (ql_endpoint_id, sync_mode, env_name, external_ref, comment) for QL sync."""
    env_name = (project.env_name or "").strip()
    if not env_name:
        return None, "config", "", "", ""

    if project.channel == "qinglong":
        ql_id = project.endpoint_id
        sync_mode = "env" if project.bind_type == "env" else "config"
    else:
        # YYB activity syncs only when a target QingLong endpoint is explicitly configured.
        ql_id = project.ql_endpoint_id
        raw_mode = getattr(project, "ql_sync_mode", "config")
        if raw_mode == "task":
            # Task mode writes native task_before / task_after on QingLong or Daidai
            return (
                int(ql_id) if ql_id is not None else None,
                "task",
                env_name,
                "",
                project.name,
            )
        sync_mode = "env" if raw_mode == "env" else "config"

    if ql_id is None:
        return None, sync_mode, env_name, "", project.name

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

    return int(ql_id), sync_mode, env_name, external_ref, project.name


def get_enrolled_yyb_refs(db: Session, project_id: int) -> list[str]:
    """Return deduplicated external_ref values for enrolled & selected accounts of a project."""
    rows = db.scalars(
        select(ProjectEnrollment)
        .where(
            ProjectEnrollment.project_id == project_id,
            ProjectEnrollment.status == "enrolled",
        )
        .order_by(ProjectEnrollment.id.asc())
    ).all()
    acct_ids: list[int] = []
    seen_ids: set[int] = set()
    for row in rows:
        selected: list[int] = []
        if row.preferences_json:
            try:
                parsed = json.loads(row.preferences_json)
                raw_ids = parsed.get("bound_account_ids") if isinstance(parsed, dict) else None
                if isinstance(raw_ids, list):
                    for item in raw_ids:
                        if isinstance(item, int):
                            selected.append(item)
            except Exception:
                pass
        if not selected and row.bound_account_id is not None:
            selected.append(int(row.bound_account_id))
        for aid in selected:
            if aid not in seen_ids:
                seen_ids.add(aid)
                acct_ids.append(aid)

    if not acct_ids:
        return []
    acct_map = {
        a.id: (a.external_ref or "").strip()
        for a in db.scalars(
            select(UserBoundAccount).where(
                UserBoundAccount.id.in_(acct_ids),
                UserBoundAccount.status == "active",
            )
        ).all()
    }
    refs: list[str] = []
    seen_refs: set[str] = set()
    for aid in acct_ids:
        ref = acct_map.get(aid, "")
        if ref and ref not in seen_refs:
            seen_refs.add(ref)
            refs.append(ref)
    return refs


def get_project_yyb_server_lines(db: Session, project: Project) -> str:
    """Build newline-separated `{server_prefix}@{external_ref}` for enrolled accounts of a project."""
    server_prefix = ""
    if project.endpoint_id is not None:
        ep = db.get(ServiceEndpoint, project.endpoint_id)
        if ep and ep.base_url:
            server_prefix = qinglong_async.derive_server_prefix(ep.base_url)
    refs = get_enrolled_yyb_refs(db, project.id)
    return qinglong_async.build_yyb_server_lines(refs, server_prefix)


def _enroll_activity_sync(
    activity_id: int,
    payload: ActivityEnrollRequest | None,
    user_id: int,
) -> tuple[ActivityEnrollResponse, tuple[int | None, str, str, str, str]]:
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

        raw_ids = list(payload.bound_account_ids or []) if payload else []
        if not raw_ids and payload and payload.bound_account_id is not None:
            raw_ids = [payload.bound_account_id]
        selected_account_ids: list[int] = []
        for aid in raw_ids:
            if aid not in selected_account_ids:
                selected_account_ids.append(int(aid))

        for aid in selected_account_ids:
            account = db.get(UserBoundAccount, aid)
            if not account or account.user_id != user.id or account.status != "active":
                raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "指定的托管账号不可用")

        bound_account_id = selected_account_ids[0] if selected_account_ids else None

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
        prefs_dict = prefs.model_dump()
        if selected_account_ids:
            prefs_dict["bound_account_ids"] = selected_account_ids
        prefs_json = json.dumps(prefs_dict, ensure_ascii=False)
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
    resp, (ql_id, sync_mode, env_name, external_ref, comment) = await run_in_threadpool(
        _enroll_activity_sync, activity_id, payload, user.id
    )
    if ql_id and env_name:
        http_client = getattr(request.app.state, "http_client", None)
        ok, sync_msg = await _sync_project_aggregated_to_ql(activity_id, client=http_client)
        resp.ql_sync_status = "synced" if ok else "failed"
        resp.ql_sync_message = sync_msg
        if ok:
            resp.message = f"{resp.message} · {sync_msg}"
        else:
            resp.message = f"{resp.message}（{sync_msg}）"
    return resp


def _record_panel_sync_log(activity_id: int, channel: str, message: str, ok: bool) -> None:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        project = db.get(Project, activity_id)
        record_job_log(
            db,
            message,
            level="OK" if ok else "WARN",
            channel=channel or "qinglong",
            job_key=project.project_key if project else "panel.sync",
        )


import weakref

_task_sync_locks: weakref.WeakValueDictionary[tuple[int, str, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _get_task_sync_lock(target_kind: str, endpoint_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = (id(loop), target_kind, endpoint_id)
    lock = _task_sync_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _task_sync_locks[key] = lock
    return lock


def _match_panel_task(
    tasks: list[dict[str, Any]],
    task_command: str,
) -> dict[str, Any] | None:
    """Match a QingLong cron or Daidai task strictly:
    1) Exact command match (ignoring legacy wrapper)
    2) Exact script path token match
    3) Unique basename match (ONLY when exactly 1 task matches the exact script filename)
    """
    import posixpath

    needle = (task_command or "").strip()
    if not needle:
        return None
    needle_lower = needle.lower()
    needle_tokens = needle.split()
    needle_script = needle_tokens[-1].strip().strip("'\"").lower() if needle_tokens else ""
    needle_base = posixpath.basename(needle_script) if needle_script else ""

    path_matches: list[dict[str, Any]] = []
    base_matches: list[dict[str, Any]] = []

    for row in tasks:
        raw_cmd = str(row.get("command") or "")
        clean_cmd = qinglong_async.strip_wrapped_cron_command(raw_cmd).strip()
        clean_lower = clean_cmd.lower()
        if clean_lower == needle_lower:
            return row
        cmd_tokens = clean_cmd.split()
        cmd_script = cmd_tokens[-1].strip().strip("'\"").lower() if cmd_tokens else ""
        if needle_script and cmd_script == needle_script:
            path_matches.append(row)
        elif needle_base and len(needle_base) >= 4 and cmd_script:
            if posixpath.basename(cmd_script) == needle_base:
                base_matches.append(row)

    if len(path_matches) == 1:
        return path_matches[0]
    if len(base_matches) == 1:
        return base_matches[0]
    return None


def _mask_command_for_log(cmd: str) -> str:
    """Mask sensitive env assignments in logged task commands."""
    import re

    return re.sub(
        r"((?:TOKEN|SECRET|PASSWORD|API_KEY|COOKIE)[A-Za-z0-9_]*\s*=\s*)([^\s;'\"]+|'[^']*'|\"[^\"]*\")",
        r"\1***",
        cmd,
        flags=re.IGNORECASE,
    )


def _load_project_sync_plan(project_id: int) -> dict[str, Any]:
    """Return full sync plan dict for env/config/task synchronization."""
    with core_db.SessionLocal() as db:
        project = db.get(Project, project_id)
        if not project:
            return {"ql_endpoint_id": None, "sync_mode": "config", "var_name": "", "exact_value": "", "comment": ""}
        if project.channel == "qinglong":
            ql_id = project.endpoint_id
            sync_mode = "env" if project.bind_type == "env" else "config"
            var_name = (project.env_name or "").strip()
            fmt = "server_lines" if var_name.upper() == "YYB_SERVER" else "at"
            task_command = ""
        else:
            ql_id = project.ql_endpoint_id
            raw_mode = getattr(project, "ql_sync_mode", "config")
            sync_mode = raw_mode if raw_mode in ("config", "env", "task") else "config"
            if sync_mode == "task":
                var_name = (getattr(project, "inject_var_name", "") or "YYB_SERVER").strip()
                raw_fmt = (getattr(project, "inject_format", "") or "").strip()
                # YYB_SERVER must always use server_lines (`host:port@pcmgr:uid`)
                fmt = "server_lines" if var_name.upper() == "YYB_SERVER" else (raw_fmt or "at")
                task_command = (project.env_name or "").strip()
            else:
                var_name = (project.env_name or "").strip()
                fmt = "server_lines" if var_name.upper() == "YYB_SERVER" else "at"
                task_command = ""

        if ql_id is None or (not var_name and sync_mode != "task"):
            return {
                "ql_endpoint_id": None,
                "sync_mode": sync_mode,
                "var_name": var_name,
                "exact_value": "",
                "comment": project.name,
                "task_command": task_command,
            }

        target_ep = db.get(ServiceEndpoint, ql_id)
        target_kind = target_ep.kind if target_ep else "qinglong"
        endpoint_url = target_ep.base_url if target_ep else ""

        refs = get_enrolled_yyb_refs(db, project.id)
        server_prefix = (getattr(project, "inject_server_prefix", "") or "").strip()
        if not server_prefix and project.endpoint_id is not None:
            ep = db.get(ServiceEndpoint, project.endpoint_id)
            if ep and ep.base_url:
                server_prefix = qinglong_async.derive_server_prefix(ep.base_url)
        if fmt == "server_lines" and not server_prefix:
            server_prefix = "yyb-go:8000"

        exact_value = qinglong_async.format_account_refs_value(
            refs, fmt=fmt, server_prefix=server_prefix
        )
        yyb_server_lines = qinglong_async.build_yyb_server_lines(refs, server_prefix)
        return {
            "ql_endpoint_id": int(ql_id),
            "target_kind": target_kind,
            "endpoint_url": endpoint_url,
            "sync_mode": sync_mode,
            "var_name": var_name,
            "fmt": fmt,
            "exact_value": exact_value,
            "refs": refs,
            "yyb_server_lines": yyb_server_lines,
            "comment": project.name,
            "project_key": project.project_key,
            "task_command": task_command,
            "task_env_overrides": (getattr(project, "task_env_overrides", "") or "").strip(),
            "pre_run_command": (getattr(project, "pre_run_command", "") or "").strip(),
            "post_run_command": (getattr(project, "post_run_command", "") or "").strip(),
            "pre_run_fail_abort": bool(getattr(project, "pre_run_fail_abort", True)),
        }


def _build_task_mode_pre_post(plan: dict[str, Any]) -> tuple[str, str]:
    """Build effective (task_before, task_after) for task mode without leaking protected globals."""
    import shlex

    var_name = str(plan.get("var_name") or "").strip()
    exact_value = str(plan.get("exact_value") or "")
    ql_id = plan.get("ql_endpoint_id")
    ctx = {
        "project_key": plan.get("project_key") or "",
        "env_name": var_name,
        "yyb_account_ref": (plan.get("refs") or [""])[0],
        "yyb_server_lines": plan.get("yyb_server_lines") or "",
        "endpoint_url": plan.get("endpoint_url") or "",
        "ql_endpoint_id": ql_id,
    }
    pre_parts: list[str] = []
    if var_name and not qinglong_async.is_protected_task_var(var_name):
        if exact_value:
            pre_parts.append(qinglong_async.build_inject_export_line(var_name, exact_value))
        else:
            # Explicitly shadow global var with empty string when 0 accounts are enrolled
            pre_parts.append(f"export {var_name}=''")

    raw_overrides = str(plan.get("task_env_overrides") or "").strip()
    if raw_overrides:
        rendered_overrides = qinglong_async.render_command_placeholders(raw_overrides, **ctx).strip()
        for k, v in qinglong_async.parse_task_env_overrides(rendered_overrides, skip_protected=True):
            if k == var_name:
                continue
            pre_parts.append(f"export {k}={shlex.quote(v)}")

    custom_pre = str(plan.get("pre_run_command") or "").strip()
    if custom_pre:
        pre_parts.append(qinglong_async.render_command_placeholders(custom_pre, **ctx).strip())

    effective_pre = "\n".join(p for p in pre_parts if p).strip()
    custom_post = str(plan.get("post_run_command") or "").strip()
    effective_post = (
        qinglong_async.render_command_placeholders(custom_post, **ctx).strip()
        if custom_post
        else ""
    )
    return effective_pre, effective_post


async def _sync_project_aggregated_to_ql(
    project_id: int,
    *,
    client: Any = None,
) -> tuple[bool, str]:
    plan = await run_in_threadpool(_load_project_sync_plan, project_id)
    ql_id = plan.get("ql_endpoint_id")
    sync_mode = str(plan.get("sync_mode") or "config")
    var_name = str(plan.get("var_name") or "")
    exact_value = str(plan.get("exact_value") or "")
    comment = str(plan.get("comment") or "")
    target_kind = str(plan.get("target_kind") or "qinglong")

    if ql_id is None or (not var_name and sync_mode != "task"):
        return True, "未配置同步目标，已跳过"

    if sync_mode == "task":
        task_command = str(plan.get("task_command") or "").strip()
        if not task_command:
            msg = "task 模式未填写任务命令口令，无法定位面板任务"
            await run_in_threadpool(_record_panel_sync_log, project_id, target_kind, f"[task 同步] {msg}", False)
            return False, msg

        effective_pre, effective_post = _build_task_mode_pre_post(plan)
        fail_abort = bool(plan.get("pre_run_fail_abort", True))
        masked_pre = _mask_command_for_log(effective_pre.replace("\n", " ; ")) if effective_pre else "(清空)"

        async with _get_task_sync_lock(target_kind, int(ql_id)):
            if target_kind == "daidai":
                try:
                    tasks = await daidai_async.list_tasks(ql_id, client=client)
                except daidai_async.DaidaiError as exc:
                    hint = (
                        "（请在呆呆面板 Open API 应用中勾选 tasks 权限）"
                        if exc.status_code == 403
                        else ""
                    )
                    msg = f"读取呆呆面板任务失败：{exc.message}{hint}"
                    await run_in_threadpool(_record_panel_sync_log, project_id, "daidai", f"[呆呆 task 同步] {msg}", False)
                    return False, msg

                matched = _match_panel_task(tasks, task_command)
                if not matched:
                    msg = f"在呆呆面板未找到唯一匹配任务：{task_command}"
                    await run_in_threadpool(_record_panel_sync_log, project_id, "daidai", f"[呆呆 task 同步] {msg}", False)
                    return False, msg

                try:
                    await daidai_async.apply_task_command_isolation(
                        ql_id,
                        matched,
                        task_before=effective_pre or None,
                        task_after=effective_post or None,
                        client=client,
                    )
                    t_name = str(matched.get("name") or matched.get("id"))
                    msg = f"已直接写入呆呆面板任务「{t_name}」(#{matched.get('id')}) task_before：{masked_pre}"
                    await run_in_threadpool(_record_panel_sync_log, project_id, "daidai", f"[呆呆 task 同步] {msg}", True)
                    return True, msg
                except daidai_async.DaidaiError as exc:
                    msg = f"写入呆呆面板任务失败：{exc.message}"
                    await run_in_threadpool(_record_panel_sync_log, project_id, "daidai", f"[呆呆 task 同步] {msg}", False)
                    return False, msg

            # QingLong direct task write (uses native task_before/task_after if supported, else same-shell wrapper)
            try:
                crons = await qinglong_async.list_crons(ql_id, client=client)
            except qinglong_async.QingLongError as exc:
                msg = f"读取青龙任务列表失败：{exc.message}"
                await run_in_threadpool(_record_panel_sync_log, project_id, "qinglong", f"[青龙 task 同步] {msg}", False)
                return False, msg

            matched = _match_panel_task(crons, task_command)
            if not matched:
                msg = f"在青龙面板未找到唯一匹配任务：{task_command}"
                await run_in_threadpool(_record_panel_sync_log, project_id, "qinglong", f"[青龙 task 同步] {msg}", False)
                return False, msg

            try:
                await qinglong_async.apply_cron_command_isolation(
                    ql_id,
                    matched,
                    pre_run_command=effective_pre or None,
                    post_run_command=effective_post or None,
                    pre_run_fail_abort=fail_abort,
                    client=client,
                )
                mode_note = (
                    "task_before/task_after"
                    if ("task_before" in matched or "task_after" in matched)
                    else "pre_command/post_command"
                    if ("pre_command" in matched or "post_command" in matched)
                    else "同 shell 命令包装"
                )
                c_name = str(matched.get("name") or matched.get("id"))
                msg = f"已直接写入青龙任务「{c_name}」(#{matched.get('id')}) [{mode_note}]：{masked_pre}"
                await run_in_threadpool(_record_panel_sync_log, project_id, "qinglong", f"[青龙 task 同步] {msg}", True)
                return True, msg
            except qinglong_async.QingLongError as exc:
                msg = f"写入青龙任务失败：{exc.message}"
                await run_in_threadpool(_record_panel_sync_log, project_id, "qinglong", f"[青龙 task 同步] {msg}", False)
                return False, msg

    if target_kind == "daidai":
        ok, sync_msg = await daidai_async.sync_env_exact(
            ql_id, var_name, exact_value, comment=comment, client=client
        )
        log_prefix = "[呆呆面板 env 同步]"
    elif sync_mode == "env":
        ok, sync_msg = await qinglong_async.sync_env_exact(
            ql_id, var_name, exact_value, comment=comment, client=client
        )
        log_prefix = "[env 同步]"
    else:
        ok, sync_msg = await qinglong_async.sync_config_sh_exact(
            ql_id, var_name, exact_value, comment=comment, client=client
        )
        log_prefix = "[config.sh 同步]"
        if ok:
            await qinglong_async.sync_yyb_account_names_to_ql(ql_id, client=client)
    await run_in_threadpool(_record_panel_sync_log, project_id, target_kind, f"{log_prefix} {sync_msg}", ok)
    return ok, sync_msg


def ensure_activity_not_running(db: Session, project: Project | None) -> None:
    """Block enrollment/account mutations while a job for this activity is actively running."""
    if project is None:
        return
    from app.models import RuntimeJob, TaskRun

    running_job = db.scalar(
        select(RuntimeJob.id).where(
            RuntimeJob.job_key == project.project_key,
            RuntimeJob.status == "running",
        )
    )
    if running_job is None:
        running_job = db.scalar(
            select(TaskRun.id).where(
                TaskRun.job_key == project.project_key,
                TaskRun.status == "running",
            )
        )
    if running_job is not None:
        raise AppError(
            409,
            "ACTIVITY_TASK_RUNNING",
            f"活动「{project.name}」任务正在执行中，请待本次运行结束后再修改账号或取消报名",
        )


def _update_enrolled_accounts_sync(
    activity_id: int,
    user_id: int,
    bound_account_ids: list[int],
) -> tuple[int, list[int]]:
    clean_ids: list[int] = []
    for aid in bound_account_ids:
        ival = int(aid)
        if ival not in clean_ids:
            clean_ids.append(ival)
    if not clean_ids:
        raise AppError(400, "EMPTY_ACCOUNT_SELECTION", "请至少选择 1 个参与账号；如需全部取消请选择「取消报名」")

    with core_db.SessionLocal() as db, atomic_write_tx(db):
        project = db.get(Project, activity_id)
        ensure_activity_not_running(db, project)
        enrollment = db.scalar(
            select(ProjectEnrollment).where(
                ProjectEnrollment.user_id == user_id,
                ProjectEnrollment.project_id == activity_id,
                ProjectEnrollment.status == "enrolled",
            )
        )
        if not enrollment:
            raise AppError(404, "ENROLLMENT_NOT_FOUND", "您尚未报名该活动")

        for aid in clean_ids:
            acc = db.get(UserBoundAccount, aid)
            if not acc or acc.user_id != user_id or acc.status != "active":
                raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "指定的托管账号不可用")

        prefs_dict: dict[str, Any] = {}
        if enrollment.preferences_json:
            try:
                parsed = json.loads(enrollment.preferences_json)
                if isinstance(parsed, dict):
                    prefs_dict = parsed
            except Exception:
                prefs_dict = {}
        prefs_dict["bound_account_ids"] = clean_ids
        enrollment.bound_account_id = clean_ids[0]
        enrollment.preferences_json = json.dumps(prefs_dict, ensure_ascii=False)
        enrollment.updated_at = utc_iso()
        db.flush()
    return activity_id, clean_ids


@router.put(
    "/{activity_id}/accounts",
    operation_id="updateActivityAccounts",
)
async def update_activity_accounts(
    activity_id: int,
    payload: ActivityAccountsUpdateRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> dict[str, Any]:
    _, saved_ids = await run_in_threadpool(
        _update_enrolled_accounts_sync,
        activity_id,
        user.id,
        payload.bound_account_ids,
    )
    http_client = getattr(request.app.state, "http_client", None)
    ok, sync_msg = await _sync_project_aggregated_to_ql(activity_id, client=http_client)
    return {
        "ok": True,
        "activity_id": activity_id,
        "selected_bound_account_ids": saved_ids,
        "ql_sync_status": "synced" if ok else "failed",
        "ql_sync_message": sync_msg,
        "message": f"已更新参与账号（{len(saved_ids)} 个）· {sync_msg}",
    }


def _cancel_activity_sync(
    activity_id: int,
    user_id: int,
) -> tuple[ActivityEnrollResponse, tuple[int | None, str, str, str, str]]:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(401, "AUTH_REQUIRED", "请先登录")
        project = db.get(Project, activity_id)
        if not project:
            raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在")
        ensure_activity_not_running(db, project)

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
                (None, "config", "", "", ""),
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
    resp, (ql_id, sync_mode, env_name, external_ref, comment) = await run_in_threadpool(
        _cancel_activity_sync, activity_id, user.id
    )
    if ql_id and env_name:
        http_client = getattr(request.app.state, "http_client", None)
        ok, sync_msg = await _sync_project_aggregated_to_ql(activity_id, client=http_client)
        resp.ql_sync_status = "synced" if ok else "failed"
        resp.ql_sync_message = sync_msg
        if ok:
            resp.message = f"{resp.message} · {sync_msg}"
        else:
            resp.message = f"{resp.message}（{sync_msg}）"
    return resp


@router.get("/{activity_id}/results", operation_id="listActivityResults")
def list_activity_results(
    activity_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = db.scalars(
        select(ActivityResult)
        .where(ActivityResult.project_id == activity_id)
        .order_by(ActivityResult.id.desc())
        .limit(100)
    ).all()
    from app.core.redact import mask_external_ref

    items = [
        {
            "id": r.id,
            "project_id": r.project_id,
            "user_id": r.user_id,
            "is_mine": r.user_id == user.id,
            "external_ref": r.external_ref if (r.user_id == user.id or user.role == "admin") else mask_external_ref(r.external_ref),
            "prize_name": r.prize_name,
            "reward_points": r.reward_points,
            "status": r.status,
            "note": r.note,
            "paid_at": r.paid_at,
            "created_at": r.created_at,
        }
        for r in rows
    ]
    return {
        "items": items,
        "my_results": [i for i in items if i["is_mine"]],
        "total": len(items),
    }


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
        scan_channel=payload.scan_channel if payload else None,
        rebind_account_id=payload.rebind_account_id if payload else None,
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


def _user_activity_topic(user_id: int) -> str:
    return f"user:{user_id}:activities"


def _build_user_activity_live_snapshot(db: Session, user_id: int) -> dict[str, Any]:
    """Build sanitized user-scoped activity status + recent friendly logs (no ops secrets)."""
    from app.models import JobLog, RuntimeJob

    enrollments = db.scalars(
        select(ProjectEnrollment)
        .where(
            ProjectEnrollment.user_id == user_id,
            ProjectEnrollment.status == "enrolled",
        )
        .order_by(ProjectEnrollment.id.desc())
    ).all()
    if not enrollments:
        return {"statuses": {}, "logs": []}

    project_ids = [int(e.project_id) for e in enrollments]
    projects = {
        int(p.id): p
        for p in db.scalars(select(Project).where(Project.id.in_(project_ids))).all()
    }

    # Check if any runtime job matching an enrolled project's channel/key is currently running
    running_jobs = db.scalars(
        select(RuntimeJob).where(RuntimeJob.status == "running")
    ).all()
    running_channels = {str(j.channel or "").lower() for j in running_jobs}
    running_keys = {str(j.job_key or "").lower() for j in running_jobs}

    results = db.scalars(
        select(ActivityResult)
        .where(
            ActivityResult.user_id == user_id,
            ActivityResult.project_id.in_(project_ids),
        )
        .order_by(ActivityResult.id.desc())
        .limit(40)
    ).all()
    completed_project_ids = {int(r.project_id) for r in results}

    statuses: dict[str, str] = {}
    logs: list[dict[str, Any]] = []
    for e in enrollments:
        pid = int(e.project_id)
        proj = projects.get(pid)
        if not proj:
            continue
        ch = str(proj.channel or "").lower()
        pkey = str(proj.project_key or "").lower()
        if pkey in running_keys or (ch in running_channels and ch in ("yyb", "qinglong")):
            statuses[str(pid)] = "running"
        elif e.last_run_at or pid in completed_project_ids:
            statuses[str(pid)] = "completed"
        else:
            statuses[str(pid)] = "enrolled"

        logs.append(
            {
                "id": f"enroll-{e.id}",
                "level": "OK" if statuses[str(pid)] == "completed" else "INFO",
                "channel": proj.name,
                "message": (
                    f"已报名「{proj.name}」"
                    + (
                        " · 任务运行中"
                        if statuses[str(pid)] == "running"
                        else f" · 最近执行 {e.last_run_at[:16].replace('T', ' ')}"
                        if e.last_run_at
                        else " · 等待调度执行"
                    )
                ),
                "created_at": e.last_run_at or e.updated_at or e.created_at,
            }
        )

    for r in results[:20]:
        proj = projects.get(int(r.project_id))
        pname = proj.name if proj else f"活动 #{r.project_id}"
        logs.append(
            {
                "id": f"result-{r.id}",
                "level": "OK" if r.status in ("paid", "completed", "success") else "INFO",
                "channel": pname,
                "message": f"「{pname}」结果：{r.prize_name or r.note or r.status}",
                "created_at": r.paid_at or r.created_at,
            }
        )

    # Also include latest sanitized JobLog entries scoped only to user's enrolled project keys
    enrolled_keys = [str(projects[pid].project_key) for pid in project_ids if pid in projects]
    if enrolled_keys:
        job_logs = db.scalars(
            select(JobLog)
            .where(JobLog.job_key.in_(enrolled_keys))
            .order_by(JobLog.id.desc())
            .limit(20)
        ).all()
        for jl in job_logs:
            logs.append(
                {
                    "id": f"jlog-{jl.id}",
                    "level": jl.level,
                    "channel": jl.channel,
                    "message": _mask_command_for_log(jl.message),
                    "created_at": jl.created_at,
                }
            )

    logs.sort(key=lambda item: str(item.get("created_at") or ""))
    return {"statuses": statuses, "logs": logs[-60:]}


@router.get("/live-status", operation_id="getActivityLiveStatus")
def get_activity_live_status(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _build_user_activity_live_snapshot(db, user.id)


@router.get("/events", operation_id="streamActivityEvents")
async def stream_activity_events(
    request: Request,
    user: User = Depends(get_current_user_sse),
) -> StreamingResponse:
    last_id = parse_last_event_id(
        request.headers.get("Last-Event-ID") or request.query_params.get("last_event_id")
    )
    topic = _user_activity_topic(user.id)

    async def _initial_snapshot(_replay: list[object]) -> list[tuple[str, dict[str, Any]]] | None:
        def _read() -> dict[str, Any]:
            with core_db.SessionLocal() as db:
                return _build_user_activity_live_snapshot(db, user.id)

        snap = await run_in_threadpool(_read)
        return [("activity_snapshot", snap)]

    return StreamingResponse(
        event_bus.stream(
            topic,
            last_event_id=last_id,
            heartbeat_seconds=15.0,
            initial_events_fn=_initial_snapshot,
        ),
        media_type="text/event-stream",
        headers=dict(SSE_RESPONSE_HEADERS),
    )


