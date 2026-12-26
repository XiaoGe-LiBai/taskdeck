"""Admin runtime jobs, task runs, logs, and SSE runtime event stream."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func, select

from app.core.db import atomic_write_tx, run_in_db, utc_iso
from app.core.errors import AppError
from app.core.scheduler import scheduler_status_label, sync_scheduler_job
from app.deps import get_current_user_sse, require_admin_async
from app.models import JobLog, RuntimeJob, TaskRun, User
from app.schemas.runtime import (
    JobItem,
    JobListResponse,
    LogEntry,
    LogListResponse,
    RuntimeJobToggleRequest,
    TaskRunItem,
    TaskRunListResponse,
    TaskTriggerResponse,
)
from app.services.events import SSE_RESPONSE_HEADERS, event_bus, parse_last_event_id
from app.services.executor import task_executor as default_task_executor
from app.services.ledger import operator_label, write_audit_log

router = APIRouter(prefix="/runtime", tags=["admin-runtime"])
events_router = APIRouter(tags=["runtime-sse"])


@router.get("/jobs", response_model=JobListResponse, operation_id="adminListRuntimeJobs")
async def list_runtime_jobs() -> JobListResponse:
    def _read(db) -> JobListResponse:
        rows = db.scalars(select(RuntimeJob).order_by(RuntimeJob.id.asc())).all()
        return JobListResponse(
            items=[JobItem.model_validate(r) for r in rows],
            active_count=sum(1 for r in rows if r.enabled),
            scheduler_status=scheduler_status_label(),
        )

    return await run_in_db(_read)


@router.post(
    "/jobs/{job_id}/run",
    response_model=TaskTriggerResponse,
    operation_id="adminRunRuntimeJob",
)
async def run_runtime_job(
    job_id: int,
    request: Request,
    admin: User = Depends(require_admin_async),
) -> TaskTriggerResponse:
    def _ensure_exists(db) -> None:
        if db.get(RuntimeJob, job_id) is None:
            raise AppError(404, "RUNTIME_JOB_NOT_FOUND", "托管任务不存在")

    await run_in_db(_ensure_exists)

    executor = getattr(request.app.state, "task_executor", None) or default_task_executor
    http_client = getattr(request.app.state, "http_client", None)
    run_row = await executor.run_job(
        job_id,
        trigger_type="manual",
        triggered_by=operator_label(admin),
        http_client=http_client,
    )
    if run_row is None:
        raise AppError(404, "RUNTIME_JOB_NOT_FOUND", "托管任务不存在")

    def _audit_and_fetch(db) -> TaskTriggerResponse:
        with atomic_write_tx(db):
            job = db.get(RuntimeJob, job_id)
            fresh_run = db.get(TaskRun, run_row.id)
            if job is None:
                raise AppError(404, "RUNTIME_JOB_NOT_FOUND", "托管任务不存在")
            write_audit_log(
                db,
                admin,
                action="admin.runtime.run_job",
                target_type="runtime_job",
                target_id=job_id,
                before_obj={},
                after_obj={
                    "run_id": run_row.id,
                    "status": run_row.status,
                    "duration_ms": run_row.duration_ms,
                },
            )
            run_item = TaskRunItem.model_validate(fresh_run or run_row)
            return TaskTriggerResponse(
                ok=(run_item.status != "failed"),
                job=JobItem.model_validate(job),
                run=run_item,
                message=job.last_summary or f"任务已执行（{run_item.status}）",
            )

    return await run_in_db(_audit_and_fetch)


@router.post(
    "/jobs/{job_id}/toggle",
    response_model=JobItem,
    operation_id="adminToggleRuntimeJob",
)
async def toggle_runtime_job(
    job_id: int,
    payload: RuntimeJobToggleRequest | None = None,
    admin: User = Depends(require_admin_async),
) -> JobItem:
    def _toggle(db) -> int:
        with atomic_write_tx(db):
            job = db.get(RuntimeJob, job_id)
            if job is None:
                raise AppError(404, "RUNTIME_JOB_NOT_FOUND", "托管任务不存在")
            before = {"enabled": bool(job.enabled), "status": job.status}
            new_enabled = (
                bool(payload.enabled)
                if (payload is not None and payload.enabled is not None)
                else (not bool(job.enabled))
            )
            job.enabled = new_enabled
            job.status = "standby" if new_enabled else "disabled"
            if not new_enabled:
                job.next_run_at = None
            db.flush()
            write_audit_log(
                db,
                admin,
                action="admin.runtime.toggle_job",
                target_type="runtime_job",
                target_id=job_id,
                before_obj=before,
                after_obj={"enabled": job.enabled, "status": job.status, "updated_at": utc_iso()},
            )
            return int(job.id)

    toggled_job_id = await run_in_db(_toggle)
    await sync_scheduler_job(toggled_job_id)

    def _reload(db) -> JobItem:
        fresh = db.get(RuntimeJob, job_id)
        if fresh is None:
            raise AppError(404, "RUNTIME_JOB_NOT_FOUND", "托管任务不存在")
        return JobItem.model_validate(fresh)

    return await run_in_db(_reload)


@router.get("/runs", response_model=TaskRunListResponse, operation_id="adminListTaskRuns")
async def list_task_runs(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    job_key: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> TaskRunListResponse:
    def _read(db) -> TaskRunListResponse:
        stmt = select(TaskRun)
        count_stmt = select(func.count(TaskRun.id))
        if job_key:
            stmt = stmt.where(TaskRun.job_key == job_key)
            count_stmt = count_stmt.where(TaskRun.job_key == job_key)
        if status:
            stmt = stmt.where(TaskRun.status == status)
            count_stmt = count_stmt.where(TaskRun.status == status)

        total = int(db.scalar(count_stmt) or 0)
        rows = db.scalars(
            stmt.order_by(desc(TaskRun.id)).offset((page - 1) * size).limit(size)
        ).all()
        return TaskRunListResponse(
            items=[TaskRunItem.model_validate(r) for r in rows],
            total=total,
            page=page,
            size=size,
        )

    return await run_in_db(_read)


@router.get("/logs", response_model=LogListResponse, operation_id="adminListRuntimeLogs")
async def list_runtime_logs(
    limit: int = Query(default=100, ge=1, le=500),
    job_key: str | None = Query(default=None),
    level: str | None = Query(default=None),
) -> LogListResponse:
    def _read(db) -> LogListResponse:
        stmt = select(JobLog)
        count_stmt = select(func.count(JobLog.id))
        if job_key:
            stmt = stmt.where(JobLog.job_key == job_key)
            count_stmt = count_stmt.where(JobLog.job_key == job_key)
        if level:
            stmt = stmt.where(JobLog.level == level)
            count_stmt = count_stmt.where(JobLog.level == level)

        total = int(db.scalar(count_stmt) or 0)
        rows = db.scalars(stmt.order_by(desc(JobLog.id)).limit(limit)).all()
        return LogListResponse(
            items=[LogEntry.model_validate(r) for r in rows],
            total=total,
        )

    return await run_in_db(_read)


@events_router.get("/runtime/events", operation_id="streamRuntimeEvents")
async def stream_runtime_events(
    request: Request,
    user: User = Depends(get_current_user_sse),
) -> StreamingResponse:
    if user.role != "admin":
        raise AppError(403, "FORBIDDEN_ADMIN_ONLY", "需要管理员权限")

    last_id = parse_last_event_id(
        request.headers.get("Last-Event-ID") or request.query_params.get("last_event_id")
    )
    return StreamingResponse(
        event_bus.stream(
            topic="runtime",
            last_event_id=last_id,
            heartbeat_seconds=15.0,
        ),
        media_type="text/event-stream",
        headers=dict(SSE_RESPONSE_HEADERS),
    )
