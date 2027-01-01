"""Admin cross-container backup export, listing, download, and restore endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import atomic_write_tx, get_db
from app.core.errors import AppError
from app.deps import require_admin, require_admin_async
from app.models import User
from app.services import backup_svc
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-backups"])


class BackupArchiveItem(BaseModel):
    filename: str
    size_bytes: int
    created_at: str
    alembic_version: str = ""
    counts: dict[str, int] = Field(default_factory=dict)


class BackupListResponse(BaseModel):
    items: list[BackupArchiveItem]
    total: int
    sqlite_supported: bool = True
    secret_source: str = "runtime_secret_file"


class BackupRestoreResponse(BaseModel):
    ok: bool = True
    message: str
    alembic_version: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    pre_restore_backup: str = ""
    secret_mode: str = "adopted_runtime_secret"
    relogin_recommended: bool = False
    warnings: list[str] = Field(default_factory=list)


@router.get("/backups", response_model=BackupListResponse, operation_id="adminListBackups")
async def list_backups_view(
    _admin: User = Depends(require_admin),
) -> BackupListResponse:
    settings = get_settings()
    sqlite_ok = settings.database_url.startswith("sqlite:///") and ":memory:" not in settings.database_url
    secret_source = "env" if settings.secret_key.strip() else "runtime_secret_file"
    raw_items = await run_in_threadpool(backup_svc.list_backup_archives) if sqlite_ok else []
    items = [BackupArchiveItem(**it) for it in raw_items]
    return BackupListResponse(
        items=items,
        total=len(items),
        sqlite_supported=sqlite_ok,
        secret_source=secret_source,
    )


@router.post(
    "/backups/export",
    operation_id="adminExportBackup",
    responses={200: {"content": {"application/gzip": {}}, "description": "TaskDeck backup archive (.tar.gz)"}},
)
async def export_backup_view(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> FileResponse:
    info = await run_in_threadpool(backup_svc.create_backup_archive)
    with atomic_write_tx(db):
        write_audit_log(
            db,
            admin,
            action="admin.backup.export",
            target_type="system",
            target_id="database",
            before_obj={},
            after_obj={
                "filename": info["filename"],
                "size_bytes": info["size_bytes"],
                "alembic_version": info["alembic_version"],
                "counts": info["counts"],
            },
        )
    return FileResponse(
        path=info["path"],
        media_type="application/gzip",
        filename=info["filename"],
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/backups/{filename}/download",
    operation_id="adminDownloadBackup",
    responses={200: {"content": {"application/gzip": {}}, "description": "Download stored backup archive"}},
)
async def download_backup_view(
    filename: str,
    _admin: User = Depends(require_admin),
) -> FileResponse:
    target = await run_in_threadpool(backup_svc.validate_backup_filename, filename)
    return FileResponse(
        path=str(target),
        media_type="application/gzip",
        filename=target.name,
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/backups/restore",
    response_model=BackupRestoreResponse,
    operation_id="adminRestoreBackup",
)
async def restore_backup_view(
    request: Request,
    confirm: bool = Query(default=False, description="必须传入 confirm=true 确认覆盖当前容器数据"),
    admin: User = Depends(require_admin_async),
) -> BackupRestoreResponse:
    if not confirm:
        raise AppError(
            400,
            "RESTORE_CONFIRM_REQUIRED",
            "恢复操作将覆盖当前容器的全部数据，请勾选确认后重试",
        )

    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > backup_svc.MAX_BACKUP_UPLOAD_BYTES:
        raise AppError(413, "BACKUP_FILE_TOO_LARGE", "备份文件超过 200MB 限制")

    raw_bytes = await request.body()
    result = await run_in_threadpool(
        backup_svc.restore_backup_archive,
        raw_bytes,
        actor_email=admin.email,
    )
    return BackupRestoreResponse(**result)
