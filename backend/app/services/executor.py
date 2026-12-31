"""TaskExecutor abstraction and LocalAsyncExecutor for single-worker SQLite WAL deployments."""
from __future__ import annotations

import asyncio
import time
import weakref
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

import httpx
from sqlalchemy import select

from app.core.db import atomic_write_tx, run_in_db, utc_iso
from app.core.redact import redact_text
from app.models import RuntimeJob, ServiceEndpoint, TaskRun
from app.services import daidai_async, qinglong_async, yyb_async
from app.services.daidai_async import DaidaiError
from app.services.events import event_bus
from app.services.ledger import record_job_log
from app.services.notify import notification_service
from app.services.qinglong_async import QingLongError
from app.services.yyb_async import YybError

TriggerType = Literal["schedule", "manual", "system"]
RunStatus = Literal["running", "success", "failed", "skipped"]


@dataclass(frozen=True)
class _StartSnapshot:
    run_id: int
    job_id: int
    job_key: str
    job_name: str
    channel: str
    endpoint_id: int | None
    started_at: str
    log_id: int
    log_level: str
    log_message: str
    log_created_at: str


@dataclass(frozen=True)
class _FinishSnapshot:
    run_row: TaskRun
    job_name: str
    log_id: int
    log_level: str
    log_message: str
    log_created_at: str


class TaskExecutor(ABC):
    """Abstract task execution boundary.

    Future multi-worker deployments can replace LocalAsyncExecutor with an
    ArqExecutor or TaskIQExecutor backed by Redis without changing routers or
    APScheduler callers.
    """

    @abstractmethod
    async def dispatch(
        self,
        job_id: int,
        *,
        trigger_type: TriggerType = "manual",
        triggered_by: str = "scheduler",
        http_client: httpx.AsyncClient | None = None,
    ) -> TaskRun | None:
        """Execute a RuntimeJob by ID and persist a TaskRun record."""

    @abstractmethod
    async def run_job(
        self,
        job_id: int,
        *,
        trigger_type: TriggerType = "manual",
        triggered_by: str = "scheduler",
        http_client: httpx.AsyncClient | None = None,
    ) -> TaskRun | None:
        """Alias for dispatch accepting optional http_client."""

    @abstractmethod
    async def run_vip_expiry_cleanup(
        self,
        *,
        trigger_type: TriggerType = "schedule",
        triggered_by: str = "scheduler",
        job_id: int | None = None,
    ) -> TaskRun:
        """Execute overdue VIP cleanup and persist a TaskRun record."""


class LocalAsyncExecutor(TaskExecutor):
    """In-process asyncio task executor serialized per job_id."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http_client = http_client
        self._job_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    def set_http_client(self, http_client: httpx.AsyncClient | None) -> None:
        self._http_client = http_client

    def _get_lock(self, job_id: int) -> asyncio.Lock:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key = (loop_id, int(job_id))
        lock = self._job_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._job_locks[key] = lock
        return lock

    async def run_job(
        self,
        job_id: int,
        *,
        trigger_type: TriggerType = "manual",
        triggered_by: str = "scheduler",
        http_client: httpx.AsyncClient | None = None,
    ) -> TaskRun | None:
        return await self.dispatch(
            job_id,
            trigger_type=trigger_type,
            triggered_by=triggered_by,
            http_client=http_client,
        )

    async def dispatch(
        self,
        job_id: int,
        *,
        trigger_type: TriggerType = "manual",
        triggered_by: str = "scheduler",
        http_client: httpx.AsyncClient | None = None,
    ) -> TaskRun | None:
        lock = self._get_lock(job_id)
        async with lock:
            start_snap = await self._start_job_tx(
                job_id,
                trigger_type=trigger_type,
                triggered_by=triggered_by,
            )
            if start_snap is None:
                return None

            event_bus.publish_nowait(
                "runtime",
                "task_run",
                {
                    "run_id": start_snap.run_id,
                    "job_id": start_snap.job_id,
                    "job_key": start_snap.job_key,
                    "status": "running",
                    "trigger_type": trigger_type,
                    "started_at": start_snap.started_at,
                    "finished_at": None,
                    "duration_ms": None,
                    "summary": None,
                    "error_summary": None,
                },
            )
            event_bus.publish_nowait(
                "runtime",
                "log",
                {
                    "id": start_snap.log_id,
                    "job_id": start_snap.job_id,
                    "job_key": start_snap.job_key,
                    "level": start_snap.log_level,
                    "channel": start_snap.channel,
                    "message": start_snap.log_message,
                    "created_at": start_snap.log_created_at,
                },
            )

            t0 = time.perf_counter()
            active_client = http_client or self._http_client
            run_status, output_excerpt, error_summary = await self._execute_payload(
                job_key=start_snap.job_key,
                channel=start_snap.channel,
                endpoint_id=start_snap.endpoint_id,
                http_client=active_client,
            )
            duration_ms = max(1, int((time.perf_counter() - t0) * 1000))

            finish_snap = await self._finish_job_tx(
                start_snap=start_snap,
                run_status=run_status,
                duration_ms=duration_ms,
                output_excerpt=output_excerpt,
                error_summary=error_summary,
            )

            event_bus.publish_nowait(
                "runtime",
                "task_run",
                {
                    "run_id": finish_snap.run_row.id,
                    "job_id": start_snap.job_id,
                    "job_key": start_snap.job_key,
                    "status": run_status,
                    "trigger_type": trigger_type,
                    "started_at": start_snap.started_at,
                    "finished_at": finish_snap.run_row.finished_at,
                    "duration_ms": duration_ms,
                    "summary": output_excerpt or error_summary,
                    "error_summary": error_summary or None,
                },
            )
            event_bus.publish_nowait(
                "runtime",
                "log",
                {
                    "id": finish_snap.log_id,
                    "job_id": start_snap.job_id,
                    "job_key": start_snap.job_key,
                    "level": finish_snap.log_level,
                    "channel": start_snap.channel,
                    "message": finish_snap.log_message,
                    "created_at": finish_snap.log_created_at,
                },
            )
            if run_status == "failed":
                notification_service.send_nowait(
                    "error",
                    f"任务失败: {finish_snap.job_name}",
                    error_summary or "任务执行失败",
                    topic="runtime",
                )
            return finish_snap.run_row

    async def run_vip_expiry_cleanup(
        self,
        *,
        trigger_type: TriggerType = "schedule",
        triggered_by: str = "scheduler",
        job_id: int | None = None,
    ) -> TaskRun:
        if job_id is not None:
            dispatched = await self.dispatch(
                job_id,
                trigger_type=trigger_type,
                triggered_by=triggered_by,
            )
            if dispatched is not None:
                return dispatched

        def _find_vip_job_id(db) -> int | None:
            return db.scalar(
                select(RuntimeJob.id).where(
                    RuntimeJob.job_key.in_(("vip.expire_cleanup", "vip.expire_overdue_vips"))
                )
            )

        found_id = await run_in_db(_find_vip_job_id)
        if found_id is not None:
            dispatched = await self.dispatch(
                found_id,
                trigger_type=trigger_type,
                triggered_by=triggered_by,
            )
            if dispatched is not None:
                return dispatched

        # Fallback when RuntimeJob row does not exist: still record TaskRun & JobLog.
        t0 = time.perf_counter()
        started_ts = utc_iso()

        def _run_standalone(db) -> tuple[TaskRun, int, str, str]:
            from app.core.scheduler import expire_overdue_vips

            reset_count = expire_overdue_vips(db, now_iso=started_ts)
            finished_ts = utc_iso()
            duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
            summary = f"已巡检过期 VIP：重置 {reset_count} 个账号为 VIP0"
            with atomic_write_tx(db):
                run_row = TaskRun(
                    job_id=None,
                    job_key="vip.expire_cleanup",
                    endpoint_id=None,
                    trigger_type=trigger_type,
                    triggered_by=triggered_by,
                    started_at=started_ts,
                    finished_at=finished_ts,
                    duration_ms=duration_ms,
                    status="success",
                    error_summary="",
                    output_excerpt=summary,
                )
                db.add(run_row)
                log_row = record_job_log(
                    db,
                    f"[VIP 过期状态巡检] {summary}",
                    level="OK",
                    channel="system",
                    job_key="vip.expire_cleanup",
                    job_id=None,
                )
                db.flush()
                db.refresh(run_row)
                return run_row, log_row.id, log_row.message, log_row.created_at

        run_row, log_id, log_msg, log_ts = await run_in_db(_run_standalone)
        event_bus.publish_nowait(
            "runtime",
            "log",
            {
                "id": log_id,
                "job_id": None,
                "job_key": "vip.expire_cleanup",
                "level": "OK",
                "channel": "system",
                "message": log_msg,
                "created_at": log_ts,
            },
        )
        return run_row

    async def _start_job_tx(
        self,
        job_id: int,
        *,
        trigger_type: TriggerType,
        triggered_by: str,
    ) -> _StartSnapshot | None:
        def _write(db) -> _StartSnapshot | None:
            with atomic_write_tx(db):
                job = db.get(RuntimeJob, job_id)
                if job is None:
                    return None
                started_ts = utc_iso()
                job.status = "running"
                run_row = TaskRun(
                    job_id=job.id,
                    job_key=job.job_key,
                    endpoint_id=job.endpoint_id,
                    trigger_type=trigger_type,
                    triggered_by=triggered_by,
                    started_at=started_ts,
                    status="running",
                )
                db.add(run_row)
                log_row = record_job_log(
                    db,
                    f"[{job.name}] 开始执行（触发：{trigger_type} · {triggered_by}）",
                    level="INFO",
                    channel=job.channel,
                    job_key=job.job_key,
                    job_id=job.id,
                )
                db.flush()
                return _StartSnapshot(
                    run_id=run_row.id,
                    job_id=job.id,
                    job_key=job.job_key,
                    job_name=job.name,
                    channel=job.channel,
                    endpoint_id=job.endpoint_id,
                    started_at=started_ts,
                    log_id=log_row.id,
                    log_level=log_row.level,
                    log_message=log_row.message,
                    log_created_at=log_row.created_at,
                )

        return await run_in_db(_write)

    async def _finish_job_tx(
        self,
        *,
        start_snap: _StartSnapshot,
        run_status: RunStatus,
        duration_ms: int,
        output_excerpt: str,
        error_summary: str,
    ) -> _FinishSnapshot:
        def _write(db) -> _FinishSnapshot:
            with atomic_write_tx(db):
                finished_ts = utc_iso()
                run_row = db.get(TaskRun, start_snap.run_id)
                if run_row is None:
                    run_row = TaskRun(
                        job_id=start_snap.job_id,
                        job_key=start_snap.job_key,
                        endpoint_id=start_snap.endpoint_id,
                        started_at=start_snap.started_at,
                    )
                    db.add(run_row)
                run_row.finished_at = finished_ts
                run_row.duration_ms = duration_ms
                run_row.status = run_status
                safe_output = redact_text(output_excerpt)[:2000]
                safe_error = redact_text(error_summary)[:1000]
                run_row.output_excerpt = safe_output
                run_row.error_summary = safe_error

                job = db.get(RuntimeJob, start_snap.job_id)
                job_name = start_snap.job_name
                if job is not None:
                    job_name = job.name
                    job.last_run_at = finished_ts
                    job.last_duration_ms = duration_ms
                    job.last_summary = (safe_output or safe_error)[:500]
                    if run_status == "success":
                        job.status = "active" if job.enabled else "disabled"
                        job.success_count = int(job.success_count or 0) + 1
                    elif run_status == "skipped":
                        job.status = "standby" if job.enabled else "disabled"
                    else:
                        job.status = "failed" if job.enabled else "disabled"
                        job.fail_count = int(job.fail_count or 0) + 1

                level = "OK" if run_status == "success" else ("WARN" if run_status == "skipped" else "ERR")
                summary_text = safe_output or safe_error or run_status
                log_row = record_job_log(
                    db,
                    f"[{job_name}] {summary_text}（{duration_ms}ms）",
                    level=level,
                    channel=start_snap.channel,
                    job_key=start_snap.job_key,
                    job_id=start_snap.job_id,
                )
                if run_status == "failed":
                    self._notify_admins_task_failed_tx(
                        db,
                        job_key=start_snap.job_key,
                        job_name=job_name,
                        error_summary=safe_error or "任务执行失败",
                    )
                db.flush()
                db.refresh(run_row)
                return _FinishSnapshot(
                    run_row=run_row,
                    job_name=job_name,
                    log_id=log_row.id,
                    log_level=log_row.level,
                    log_message=log_row.message,
                    log_created_at=log_row.created_at,
                )

        return await run_in_db(_write)

    @staticmethod
    def _notify_admins_task_failed_tx(
        db,
        *,
        job_key: str,
        job_name: str,
        error_summary: str,
    ) -> None:
        """Persist task_failed notification for admin users with 1-hour per-job_key dedup."""
        from datetime import timedelta

        from app.api.notifications import push_notification
        from app.core.db import utc_now
        from app.models import Notification, User

        cutoff = utc_iso(utc_now() - timedelta(hours=1))
        ref_id = f"task_failed:{job_key}"
        admins = db.scalars(
            select(User).where(User.role == "admin", User.status == "normal")
        ).all()
        for adm in admins:
            recent = db.scalar(
                select(Notification.id)
                .where(
                    Notification.user_id == adm.id,
                    Notification.kind == "task_failed",
                    Notification.ref_id == ref_id,
                    Notification.created_at >= cutoff,
                )
                .limit(1)
            )
            if recent is not None:
                continue
            push_notification(
                db,
                adm.id,
                kind="task_failed",
                title=f"调度任务失败：{job_name}",
                body=error_summary[:200],
                ref_id=ref_id,
            )

    async def _execute_payload(
        self,
        *,
        job_key: str,
        channel: str,
        endpoint_id: int | None,
        http_client: httpx.AsyncClient | None,
    ) -> tuple[RunStatus, str, str]:
        try:
            if job_key in ("vip.expire_cleanup", "vip.expire_overdue_vips"):
                def _expire(db) -> int:
                    from app.core.scheduler import expire_overdue_vips

                    return expire_overdue_vips(db)

                count = await run_in_db(_expire)
                return "success", f"已巡检过期 VIP：重置 {count} 个账号为 VIP0", ""

            if job_key == "ql.sync_tasks" or channel == "qinglong":
                ep_id = await self._resolve_endpoint_id("qinglong", endpoint_id)
                if ep_id is None:
                    return "skipped", "青龙端点未配置或已禁用（STANDBY），跳过同步", ""
                try:
                    envs = await qinglong_async.list_envs(ep_id, client=http_client)
                    crons = await qinglong_async.list_crons(ep_id, client=http_client)
                    return (
                        "success",
                        f"已同步青龙环境变量 {len(envs)} 条、定时任务 {len(crons)} 条",
                        "",
                    )
                except QingLongError as exc:
                    if exc.code in ("ENDPOINT_STANDBY", "ENDPOINT_DISABLED"):
                        return "skipped", exc.message, ""
                    return "failed", "", exc.message

            if job_key == "daidai.sync_tasks" or channel == "daidai":
                ep_id = await self._resolve_endpoint_id("daidai", endpoint_id)
                if ep_id is None:
                    return "skipped", "呆呆面板端点未配置或已禁用（STANDBY），跳过同步", ""
                try:
                    envs = await daidai_async.list_envs(ep_id, client=http_client)
                    tasks = await daidai_async.list_tasks(ep_id, client=http_client)
                    return (
                        "success",
                        f"已同步呆呆面板环境变量 {len(envs)} 条、定时任务 {len(tasks)} 条",
                        "",
                    )
                except DaidaiError as exc:
                    if exc.code in ("DAIDAI_STANDBY", "DAIDAI_DISABLED"):
                        return "skipped", exc.message, ""
                    return "failed", "", exc.message

            if job_key == "yyb.keepalive" or channel == "yyb":
                ep_id = await self._resolve_endpoint_id("yyb", endpoint_id)
                if ep_id is None:
                    return "skipped", "应用宝端点未配置或已禁用（STANDBY），跳过保活", ""
                try:
                    accounts = await yyb_async.list_accounts(ep_id, client=http_client)
                    return (
                        "success",
                        f"已刷新应用宝节点账号状态（{len(accounts)} 个账号）",
                        "",
                    )
                except YybError as exc:
                    if exc.code in ("ENDPOINT_STANDBY", "ENDPOINT_DISABLED"):
                        return "skipped", exc.message, ""
                    return "failed", "", exc.message

            return "success", "本地托管任务巡检完成", ""
        except Exception as exc:
            return "failed", "", f"{type(exc).__name__}: {exc}"[:500]

    async def _resolve_endpoint_id(
        self,
        kind: Literal["qinglong", "daidai", "yyb"],
        endpoint_id: int | None,
    ) -> int | None:
        def _read(db) -> int | None:
            if endpoint_id is not None:
                ep = db.get(ServiceEndpoint, endpoint_id)
                if (
                    ep is not None
                    and ep.kind == kind
                    and ep.enabled
                    and ep.status != "disabled"
                    and bool((ep.base_url or "").strip())
                ):
                    return ep.id
                return None

            ep = db.scalar(
                select(ServiceEndpoint)
                .where(
                    ServiceEndpoint.kind == kind,
                    ServiceEndpoint.enabled.is_(True),
                    ServiceEndpoint.status != "disabled",
                )
                .order_by(ServiceEndpoint.id.asc())
            )
            if ep is None or not (ep.base_url or "").strip():
                return None
            return ep.id

        return await run_in_db(_read)


task_executor: TaskExecutor = LocalAsyncExecutor()
