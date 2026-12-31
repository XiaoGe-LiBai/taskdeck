"""Bento dashboard aggregated endpoint (pure DB read, zero live upstream probes)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.activities import get_live_enrolled_counts, project_to_item
from app.api.checkin import compute_streak
from app.core.config import get_settings
from app.core.db import get_db, shanghai_today
from app.core.scheduler import scheduler_status_label
from app.deps import get_current_user, to_user_profile
from app.models import (
    Announcement,
    CheckinRecord,
    JobLog,
    Project,
    ProjectEnrollment,
    RuntimeJob,
    ServiceEndpoint,
    User,
)
from app.schemas.common import AnnouncementItem
from app.schemas.dashboard import DashboardResponse, IntegrationStatus
from app.schemas.runtime import LogEntry
from app.services.ledger import get_economy_settings
from app.services.vip import effective_level, effective_slots, vip_meta

router = APIRouter(tags=["dashboard"])


def _build_integration_statuses(db: Session) -> list[IntegrationStatus]:
    endpoints = db.scalars(select(ServiceEndpoint)).all()
    specs = [("qinglong", "青龙面板"), ("yyb", "应用宝节点")]
    result: list[IntegrationStatus] = []
    for kind, label in specs:
        rows = [ep for ep in endpoints if ep.kind == kind]
        if not rows:
            result.append(
                IntegrationStatus(
                    key=kind,
                    label=label,
                    status="standby",
                    configured=False,
                    detail="未配置服务端点",
                )
            )
            continue
        enabled_rows = [ep for ep in rows if ep.enabled]
        if not enabled_rows:
            result.append(
                IntegrationStatus(
                    key=kind,
                    label=label,
                    status="disabled",
                    configured=True,
                    detail="已禁用",
                )
            )
            continue
        statuses = {ep.status for ep in enabled_rows}
        if "active" in statuses:
            active_n = sum(1 for ep in enabled_rows if ep.status == "active")
            result.append(
                IntegrationStatus(
                    key=kind,
                    label=label,
                    status="active",
                    configured=True,
                    detail=f"{active_n}/{len(enabled_rows)} 节点在线",
                )
            )
        elif "degraded" in statuses:
            result.append(
                IntegrationStatus(
                    key=kind,
                    label=label,
                    status="degraded",
                    configured=True,
                    detail="部分节点状态降级",
                )
            )
        else:
            result.append(
                IntegrationStatus(
                    key=kind,
                    label=label,
                    status="standby",
                    configured=True,
                    detail=f"{len(enabled_rows)} 节点待命",
                )
            )
    return result


@router.get("/dashboard", response_model=DashboardResponse, operation_id="getDashboard")
def get_dashboard(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DashboardResponse:
    settings = get_settings()
    today_val = shanghai_today()
    today_recs = db.scalars(
        select(CheckinRecord).where(
            CheckinRecord.user_id == user.id,
            CheckinRecord.date == today_val,
        )
    ).all()
    daily_rec = next((r for r in today_recs if r.kind == "daily"), None)
    surprise_rec = next((r for r in today_recs if r.kind == "gamble"), None)
    is_admin = user.role == "admin"

    jobs = db.scalars(select(RuntimeJob)).all() if is_admin else []
    enrollments = db.scalars(
        select(ProjectEnrollment).where(ProjectEnrollment.user_id == user.id)
    ).all()
    enroll_map = {e.project_id: e for e in enrollments}

    featured_projects = db.scalars(
        select(Project)
        .where(Project.status == "enabled")
        .order_by(desc(Project.featured), Project.sort_order, Project.id)
        .limit(4)
    ).all()
    live_counts = get_live_enrolled_counts(db, [p.id for p in featured_projects])
    # Ordinary users MUST NOT see system logs, VIP cleanup, QingLong sync, or node status.
    recent_logs = (
        db.scalars(select(JobLog).order_by(desc(JobLog.id)).limit(6)).all()
        if is_admin
        else []
    )
    announcements = db.scalars(
        select(Announcement).order_by(desc(Announcement.id)).limit(5)
    ).all()

    econ = get_economy_settings(db)
    lvl = effective_level(user)
    pay_bps = int(vip_meta(lvl, db=db)["pay_bps"])
    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))

    running_jobs = sum(1 for j in jobs if j.status == "running")
    active_jobs = sum(1 for j in jobs if j.enabled)
    enrolled_count = sum(1 for e in enrollments if e.status == "enrolled")

    latest_ann = announcements[0] if announcements else None

    return DashboardResponse(
        user=to_user_profile(user, db),
        checked_in_today=daily_rec is not None,
        streak_days=compute_streak(db, user.id, today_val),
        today_reward=daily_rec.reward if daily_rec else None,
        surprise_checked_in_today=surprise_rec is not None,
        surprise_today_reward=surprise_rec.reward if surprise_rec else None,
        surprise_pool=[int(x) for x in econ["checkin_surprise_pool"]],
        daily_base_reward=int(econ["checkin_base_reward"]),
        slot_used=slot_used,
        slot_effective=slot_eff,
        over_limit=slot_used > slot_eff,
        active_jobs=active_jobs if is_admin else 0,
        total_jobs=len(jobs) if is_admin else 0,
        enrolled_activities=enrolled_count,
        runtime_state=(
            "RUNNING" if running_jobs > 0 else ("ACTIVE" if active_jobs > 0 else "STANDBY")
        )
        if is_admin
        else "ACTIVE",
        arch=settings.arch_label,
        scheduler_status=scheduler_status_label() if is_admin else "",
        featured_activities=[
            project_to_item(p, enroll_map.get(p.id), pay_bps, live_counts.get(p.id, 0))
            for p in featured_projects
        ],
        integrations=_build_integration_statuses(db) if is_admin else [],
        announcements=[AnnouncementItem.model_validate(a) for a in announcements],
        announcement_title=latest_ann.title if latest_ann else None,
        announcement_content=latest_ann.content if latest_ann else None,
        recent_logs=[LogEntry.model_validate(r) for r in recent_logs],
    )
