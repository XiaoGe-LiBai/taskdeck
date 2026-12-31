"""APScheduler (Asia/Shanghai) runtime scheduler and hourly VIP expiry cleanup."""
from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SHANGHAI_TZ, atomic_write_tx, run_in_db, utc_iso, utc_now
from app.models import RuntimeJob, User

logger = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
_scheduler_sync_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_BUILTIN_VIP_JOB_ID = "builtin:vip_expire_cleanup"
_VIP_JOB_KEYS = ("vip.expire_cleanup", "vip.expire_overdue_vips")


def _get_scheduler_sync_lock() -> asyncio.Lock:
    loop_key = id(asyncio.get_running_loop())
    lock = _scheduler_sync_locks.get(loop_key)
    if lock is None:
        lock = asyncio.Lock()
        _scheduler_sync_locks[loop_key] = lock
    return lock


@dataclass(frozen=True)
class _JobSpec:
    id: int
    job_key: str
    enabled: bool
    cron_expr: str


def _to_job_spec(job: RuntimeJob | _JobSpec) -> _JobSpec:
    if isinstance(job, _JobSpec):
        return job
    return _JobSpec(
        id=int(job.id),
        job_key=str(job.job_key),
        enabled=bool(job.enabled),
        cron_expr=str(job.cron_expr or ""),
    )


def expire_overdue_vips(db: Session, *, now_iso: str | None = None) -> int:
    """Reset overdue VIP users to VIP0 while retaining existing UserBoundAccount rows."""
    from app.services.vip import parse_utc_iso

    cutoff = parse_utc_iso(now_iso) if now_iso else None
    if cutoff is None:
        cutoff = utc_now()

    with atomic_write_tx(db):
        rows = db.execute(
            select(User.id, User.vip_expire).where(
                User.vip_level > 0,
                User.vip_expire.is_not(None),
            )
        ).all()
        expired_ids: list[int] = []
        for uid, raw_exp in rows:
            exp_dt = parse_utc_iso(raw_exp)
            if exp_dt is not None and exp_dt <= cutoff:
                expired_ids.append(int(uid))
        if not expired_ids:
            return 0

        from app.api.notifications import push_notification

        total_updated = 0
        for i in range(0, len(expired_ids), 500):
            batch = expired_ids[i : i + 500]
            res = db.execute(
                update(User)
                .where(User.id.in_(batch), User.vip_level > 0)
                .values(vip_level=0)
            )
            total_updated += int(res.rowcount or 0)
            for uid in batch:
                push_notification(
                    db,
                    uid,
                    kind="vip_expire",
                    title="会员权益已到期",
                    body="您的 VIP 会员已到期并回落为普通会员，既有账号绑定已保留，可前往积分页续期。",
                    ref_id=f"vip_expire:{cutoff.strftime('%Y-%m-%d')}",
                )
        return total_updated


async def _run_scheduled_job(job_id: int) -> None:
    from app.services.executor import task_executor

    await task_executor.dispatch(
        job_id,
        trigger_type="schedule",
        triggered_by="scheduler",
    )


async def _run_builtin_vip_cleanup() -> None:
    from app.services.executor import task_executor

    await task_executor.run_vip_expiry_cleanup(
        trigger_type="schedule",
        triggered_by="scheduler",
        job_id=None,
    )


def run_retention_cleanup(db: Session, *, retention_days: int = 30) -> dict[str, int]:
    """Batched cleanup of high-growth operational/ephemeral tables.

    STRICTLY NEVER touches audit_logs, points_transactions, orders, cards, or activity_results.
    """
    from datetime import timedelta
    from sqlalchemy import delete

    from app.models import EmailVerificationCode, JobLog, QrSession, TaskRun

    now = utc_now()
    log_cutoff = utc_iso(now - timedelta(days=retention_days))
    ephemeral_cutoff = utc_iso(now - timedelta(hours=24))
    deleted: dict[str, int] = {
        "task_runs": 0,
        "job_logs": 0,
        "qr_sessions": 0,
        "email_verification_codes": 0,
    }

    def _delete_batch(model, col, cutoff_iso: str, key: str) -> None:
        ids = list(
            db.scalars(select(model.id).where(col < cutoff_iso).limit(500)).all()
        )
        if not ids:
            return
        with atomic_write_tx(db):
            res = db.execute(delete(model).where(model.id.in_(ids)))
            deleted[key] += int(res.rowcount or 0)

    _delete_batch(TaskRun, TaskRun.started_at, log_cutoff, "task_runs")
    _delete_batch(JobLog, JobLog.created_at, log_cutoff, "job_logs")
    _delete_batch(QrSession, QrSession.expires_at, ephemeral_cutoff, "qr_sessions")
    _delete_batch(
        EmailVerificationCode,
        EmailVerificationCode.expires_at,
        ephemeral_cutoff,
        "email_verification_codes",
    )
    return deleted


def run_online_backup(*, max_keep: int = 7) -> dict[str, object]:
    """SQLite online hot backup using sqlite3.Connection.backup() + paired .runtime_secret."""
    import shutil
    import sqlite3
    from pathlib import Path

    from app.core.config import get_settings

    settings = get_settings()
    if not settings.database_url.startswith("sqlite:///"):
        return {"ok": False, "skipped": True, "reason": "non-sqlite"}

    db_path = Path(settings.database_url[len("sqlite:///") :])
    if not db_path.exists():
        return {"ok": False, "skipped": True, "reason": "db_missing"}

    stamp = utc_now().strftime("%Y%m%d_%H%M%S")
    bak_root = db_path.parent / "backups"
    bak_dir = bak_root / f"td_{stamp}"
    bak_dir.mkdir(parents=True, exist_ok=True)
    dst_db = bak_dir / "taskdeck.db"

    src_conn = sqlite3.connect(str(db_path), timeout=10.0)
    dst_conn = sqlite3.connect(str(dst_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    secret_copied = False
    secret_src = db_path.parent / ".runtime_secret"
    if secret_src.exists():
        shutil.copy2(secret_src, bak_dir / ".runtime_secret")
        secret_copied = True

    dirs = sorted(
        [p for p in bak_root.iterdir() if p.is_dir() and p.name.startswith("td_")],
        reverse=True,
    )
    pruned = 0
    for old_dir in dirs[max_keep:]:
        shutil.rmtree(old_dir, ignore_errors=True)
        pruned += 1

    return {
        "ok": True,
        "backup_dir": str(bak_dir),
        "secret_copied": secret_copied,
        "pruned": pruned,
    }


async def _run_builtin_maintenance() -> None:
    from app.services.ledger import record_job_log

    def _work(db: Session) -> None:
        cleaned = run_retention_cleanup(db)
        bak = run_online_backup()
        with atomic_write_tx(db):
            record_job_log(
                db,
                f"[每日维护] 清理过期记录={cleaned}，在线热备={bak.get('ok', False)}",
                level="INFO",
                channel="system",
                job_key="system.daily_maintenance",
            )

    await run_in_db(_work)


def _runtime_aps_id(job_id: int) -> str:
    return f"runtime_job:{job_id}"


def _build_cron_trigger(cron_expr: str) -> CronTrigger:
    cleaned = " ".join((cron_expr or "").split())
    parts = cleaned.split(" ")
    if len(parts) == 5:
        return CronTrigger.from_crontab(cleaned, timezone=SHANGHAI_TZ)
    logger.warning("Invalid cron_expr %r; falling back to hourly schedule", cron_expr)
    return CronTrigger(minute=0, timezone=SHANGHAI_TZ)


def _register_or_remove_job(scheduler: AsyncIOScheduler, job: RuntimeJob | _JobSpec) -> str | None:
    spec = _to_job_spec(job)
    aps_id = _runtime_aps_id(spec.id)
    existing = scheduler.get_job(aps_id)

    if not spec.enabled:
        if existing is not None:
            scheduler.remove_job(aps_id)
        return None

    trigger = _build_cron_trigger(spec.cron_expr)
    aps_job = scheduler.add_job(
        _run_scheduled_job,
        trigger=trigger,
        args=[spec.id],
        id=aps_id,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    next_run = getattr(aps_job, "next_run_time", None)
    return utc_iso(next_run) if next_run is not None else None


def _apply_builtin_vip_fallback(scheduler: AsyncIOScheduler, *, has_enabled_vip_job: bool) -> None:
    has_builtin = scheduler.get_job(_BUILTIN_VIP_JOB_ID) is not None
    if not has_enabled_vip_job:
        if not has_builtin:
            scheduler.add_job(
                _run_builtin_vip_cleanup,
                trigger=CronTrigger(minute=0, timezone=SHANGHAI_TZ),
                id=_BUILTIN_VIP_JOB_ID,
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
    elif has_builtin:
        scheduler.remove_job(_BUILTIN_VIP_JOB_ID)


async def sync_scheduler_job(job_or_id: RuntimeJob | _JobSpec | int) -> None:
    """Update a single RuntimeJob inside the active APScheduler (no-op if scheduler stopped)."""
    if _scheduler is None or not _scheduler.running:
        return
    job_id = int(job_or_id) if isinstance(job_or_id, int) else int(job_or_id.id)

    async with _get_scheduler_sync_lock():
        for _ in range(3):
            if _scheduler is None or not _scheduler.running:
                return

            def _load_job_spec(db: Session) -> _JobSpec | None:
                row = db.get(RuntimeJob, job_id)
                return _to_job_spec(row) if row is not None else None

            spec = await run_in_db(_load_job_spec)
            if _scheduler is None or not _scheduler.running:
                return

            if spec is None:
                aps_id = _runtime_aps_id(job_id)
                if _scheduler.get_job(aps_id) is not None:
                    _scheduler.remove_job(aps_id)
                next_run_iso = None
                is_vip_job = True
            else:
                next_run_iso = _register_or_remove_job(_scheduler, spec)
                is_vip_job = spec.job_key in _VIP_JOB_KEYS

            def _persist_and_check_vip(db: Session) -> tuple[bool, bool]:
                changed = False
                with atomic_write_tx(db):
                    if spec is not None:
                        row = db.get(RuntimeJob, spec.id)
                        if row is None:
                            changed = True
                        elif bool(row.enabled) != spec.enabled or str(row.cron_expr or "") != spec.cron_expr:
                            changed = True
                        else:
                            row.next_run_at = next_run_iso
                if changed:
                    return True, True
                if not is_vip_job:
                    return True, False
                vip_job_id = db.scalar(
                    select(RuntimeJob.id).where(
                        RuntimeJob.job_key.in_(_VIP_JOB_KEYS),
                        RuntimeJob.enabled.is_(True),
                    )
                )
                return (vip_job_id is not None), False

            has_enabled_vip_job, changed = await run_in_db(_persist_and_check_vip)
            if changed:
                continue
            if is_vip_job and _scheduler is not None and _scheduler.running:
                _apply_builtin_vip_fallback(_scheduler, has_enabled_vip_job=has_enabled_vip_job)
            break


async def _sync_scheduler_jobs_locked() -> None:
    if _scheduler is None or not _scheduler.running:
        return

    def _load_specs(db: Session) -> list[_JobSpec]:
        jobs = db.scalars(select(RuntimeJob).order_by(RuntimeJob.id.asc())).all()
        return [_to_job_spec(job) for job in jobs]

    specs = await run_in_db(_load_specs)
    if _scheduler is None or not _scheduler.running:
        return

    active_ids: set[str] = set()
    next_runs: dict[int, tuple[_JobSpec, str | None]] = {}
    has_enabled_vip_job = False

    for spec in specs:
        aps_id = _runtime_aps_id(spec.id)
        if spec.enabled:
            active_ids.add(aps_id)
            if spec.job_key in _VIP_JOB_KEYS:
                has_enabled_vip_job = True
        next_runs[spec.id] = (spec, _register_or_remove_job(_scheduler, spec))

    # Remove orphaned runtime_job:* entries that were deleted from DB
    for aps_job in list(_scheduler.get_jobs()):
        if aps_job.id.startswith("runtime_job:") and aps_job.id not in active_ids:
            _scheduler.remove_job(aps_job.id)

    _apply_builtin_vip_fallback(_scheduler, has_enabled_vip_job=has_enabled_vip_job)
    if _scheduler.get_job("builtin:daily_maintenance") is None:
        _scheduler.add_job(
            _run_builtin_maintenance,
            trigger=CronTrigger(hour=3, minute=30, timezone=ZoneInfo("Asia/Shanghai")),
            id="builtin:daily_maintenance",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )

    def _save_next_runs(db: Session) -> None:
        with atomic_write_tx(db):
            for job_id, (spec, next_iso) in next_runs.items():
                row = db.get(RuntimeJob, job_id)
                if (
                    row is not None
                    and bool(row.enabled) == spec.enabled
                    and str(row.cron_expr or "") == spec.cron_expr
                ):
                    row.next_run_at = next_iso

    await run_in_db(_save_next_runs)


async def sync_scheduler_jobs() -> None:
    """Synchronize all RuntimeJob rows from DB into APScheduler idempotently."""
    if _scheduler is None or not _scheduler.running:
        return
    async with _get_scheduler_sync_lock():
        await _sync_scheduler_jobs_locked()


async def start_scheduler() -> AsyncIOScheduler | None:
    global _scheduler
    if not get_settings().enable_scheduler:
        return None
    async with _get_scheduler_sync_lock():
        if _scheduler is not None and _scheduler.running:
            await _sync_scheduler_jobs_locked()
            return _scheduler

        _scheduler = AsyncIOScheduler(
            timezone=SHANGHAI_TZ,
            job_defaults={"max_instances": 1, "coalesce": True},
        )
        _scheduler.start()
        if _scheduler.get_job("builtin:daily_maintenance") is None:
            _scheduler.add_job(
                _run_builtin_maintenance,
                trigger=CronTrigger(hour=3, minute=30, timezone=SHANGHAI_TZ),
                id="builtin:daily_maintenance",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=600,
            )
        await _sync_scheduler_jobs_locked()
        return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
    _scheduler_sync_locks.clear()


def scheduler_status_label() -> str:
    return "running" if (_scheduler is not None and _scheduler.running) else "standby"


async def trigger_job_manual(job_id: int, operator_label: str) -> Any:
    from app.services.executor import task_executor

    return await task_executor.dispatch(
        job_id,
        trigger_type="manual",
        triggered_by=operator_label,
    )


async def toggle_job_enabled(job_id: int, enabled: bool) -> RuntimeJob | None:
    def _toggle(db: Session) -> RuntimeJob | None:
        with atomic_write_tx(db):
            job = db.get(RuntimeJob, job_id)
            if job is None:
                return None
            job.enabled = bool(enabled)
            job.status = "standby" if job.enabled else "disabled"
            if not job.enabled:
                job.next_run_at = None
            db.flush()
            return job

    job = await run_in_db(_toggle)
    if job is None:
        return None
    await sync_scheduler_job(job_id)

    def _reload(db: Session) -> RuntimeJob | None:
        return db.get(RuntimeJob, job_id)

    return await run_in_db(_reload)
