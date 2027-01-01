"""Cross-container online backup & restore service (SQLite WAL + paired .runtime_secret).

Creates self-contained `.tar.gz` archives containing:
  - `manifest.json` (format_version, alembic_version, created_at, sha256 checksums, row counts)
  - `taskdeck.db`   (online consistent snapshot via sqlite3.Connection.backup)
  - `runtime_secret` (active master key so Container B can decrypt endpoints, SMTP, and verify cards)

NEVER logs, prints, or returns the plaintext `runtime_secret`.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import select

from app.core import db as core_db
from app.core.config import BACKEND_DIR, get_settings
from app.core.crypto import (
    decrypt_secret,
    decrypt_smtp_secret,
    encrypt_secret,
    encrypt_smtp_secret,
)
from app.core.db import atomic_write_tx, utc_iso
from app.core.errors import AppError
from app.models import AuditLog, ServiceEndpoint, SystemSetting
from app.services import daidai_async, qinglong_async, yyb_async

BACKUP_FORMAT_VERSION = 1
MAX_BACKUP_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_MEMBER_UNCOMPRESSED_BYTES = 300 * 1024 * 1024  # 300 MB
MAX_LOCAL_BACKUPS = 20
_ALLOWED_ARCHIVE_MEMBERS = frozenset({"manifest.json", "taskdeck.db", "runtime_secret"})
_SAFE_BACKUP_FILENAME_RE = re.compile(
    r"^(?:taskdeck-backup|pre-restore)-\d{8}_\d{6}(?:-\d+)?\.tar\.gz$"
)
_RESTORE_LOCK = threading.Lock()


def resolve_sqlite_db_path() -> Path:
    url = get_settings().database_url
    if not url.startswith("sqlite:///") or ":memory:" in url:
        raise AppError(
            400,
            "BACKUP_SQLITE_ONLY",
            "在线整包备份/恢复仅支持文件型 SQLite 数据库，PostgreSQL 请使用 pg_dump/pg_restore",
        )
    raw_path = url[len("sqlite:///") :].split("?", 1)[0]
    return Path(raw_path).resolve()


def get_backups_dir() -> Path:
    bdir = (get_settings().data_dir / "backups").resolve()
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def validate_backup_filename(filename: str) -> Path:
    clean = (filename or "").strip()
    if not _SAFE_BACKUP_FILENAME_RE.match(clean):
        raise AppError(400, "INVALID_BACKUP_FILENAME", "无效的备份文件名")
    bdir = get_backups_dir()
    target = (bdir / clean).resolve()
    if not target.is_relative_to(bdir) or not target.is_file():
        raise AppError(404, "BACKUP_NOT_FOUND", "指定的备份文件不存在")
    return target


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inspect_sqlite_snapshot(db_file: Path) -> tuple[str, dict[str, int]]:
    """Run PRAGMA integrity_check and return (alembic_version, table_counts)."""
    conn = sqlite3.connect(str(db_file))
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise AppError(400, "BACKUP_DB_CORRUPT", "备份数据库完整性校验失败 (PRAGMA integrity_check)")

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "users" not in tables or "projects" not in tables:
            raise AppError(
                400,
                "BACKUP_DB_INVALID",
                "备份数据库缺少核心表（users / projects），不是有效的 TaskDeck v2 备份",
            )

        alembic_ver = ""
        if "alembic_version" in tables:
            ver_row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
            alembic_ver = str(ver_row[0]) if ver_row and ver_row[0] else ""

        counts: dict[str, int] = {}
        for tbl in ("users", "projects", "service_endpoints", "cards", "orders", "points_transactions"):
            if tbl in tables:
                c_row = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()
                counts[tbl] = int(c_row[0]) if c_row else 0
            else:
                counts[tbl] = 0
        return alembic_ver, counts
    finally:
        conn.close()


def _prune_old_backups(bdir: Path, prefix: str = "taskdeck-backup-") -> None:
    files = sorted(
        [p for p in bdir.iterdir() if p.is_file() and p.name.startswith(prefix) and p.name.endswith(".tar.gz")],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in files[MAX_LOCAL_BACKUPS:]:
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass


def create_backup_archive(*, prefix: str = "taskdeck-backup") -> dict[str, Any]:
    """Create an online consistent SQLite + runtime_secret `.tar.gz` archive in data/backups/."""
    settings = get_settings()
    db_path = resolve_sqlite_db_path()
    if not db_path.exists():
        raise AppError(404, "DB_NOT_FOUND", "当前数据库文件不存在")

    bdir = get_backups_dir()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"{prefix}-{stamp}.tar.gz"
    archive_path = bdir / filename
    idx = 1
    while archive_path.exists():
        filename = f"{prefix}-{stamp}-{idx}.tar.gz"
        archive_path = bdir / filename
        idx += 1

    active_secret = settings.resolved_secret_key()
    secret_bytes = active_secret.encode("utf-8")
    secret_source = "env" if settings.secret_key.strip() else "runtime_secret_file"

    with tempfile.TemporaryDirectory(prefix="td_bak_") as tmp:
        tmp_dir = Path(tmp)
        snap_db = tmp_dir / "taskdeck.db"

        # Online consistent SQLite backup (safe under WAL mode & active traffic)
        src_conn = sqlite3.connect(str(db_path), timeout=30.0)
        dst_conn = sqlite3.connect(str(snap_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        alembic_ver, counts = _inspect_sqlite_snapshot(snap_db)
        db_sha = _sha256_file(snap_db)
        secret_sha = _sha256_bytes(secret_bytes)

        manifest = {
            "format_version": BACKUP_FORMAT_VERSION,
            "app_version": settings.version,
            "alembic_version": alembic_ver,
            "created_at": utc_iso(),
            "secret_source": secret_source,
            "sha256": {
                "taskdeck.db": db_sha,
                "runtime_secret": secret_sha,
            },
            "counts": counts,
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

        tmp_archive = tmp_dir / filename
        with tarfile.open(tmp_archive, "w:gz") as tf:
            m_info = tarfile.TarInfo(name="manifest.json")
            m_info.size = len(manifest_bytes)
            m_info.mode = 0o600
            tf.addfile(m_info, io.BytesIO(manifest_bytes))

            tf.add(snap_db, arcname="taskdeck.db")

            s_info = tarfile.TarInfo(name="runtime_secret")
            s_info.size = len(secret_bytes)
            s_info.mode = 0o600
            tf.addfile(s_info, io.BytesIO(secret_bytes))

        shutil.move(str(tmp_archive), str(archive_path))
        try:
            os.chmod(archive_path, 0o600)
        except OSError:
            pass

    if prefix == "taskdeck-backup":
        _prune_old_backups(bdir, prefix="taskdeck-backup-")

    return {
        "filename": filename,
        "path": str(archive_path),
        "size_bytes": archive_path.stat().st_size,
        "created_at": manifest["created_at"],
        "alembic_version": alembic_ver,
        "counts": counts,
    }


def list_backup_archives() -> list[dict[str, Any]]:
    bdir = get_backups_dir()
    items: list[dict[str, Any]] = []
    for p in sorted(bdir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file() or not _SAFE_BACKUP_FILENAME_RE.match(p.name):
            continue
        meta: dict[str, Any] = {
            "filename": p.name,
            "size_bytes": p.stat().st_size,
            "created_at": utc_iso(datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)),
            "alembic_version": "",
            "counts": {},
        }
        try:
            with tarfile.open(p, "r:gz") as tf:
                m_member = tf.getmember("manifest.json")
                if m_member.isfile() and m_member.size <= 1024 * 1024:
                    raw = tf.extractfile(m_member)
                    if raw is not None:
                        parsed = json.loads(raw.read().decode("utf-8"))
                        meta["created_at"] = str(parsed.get("created_at") or meta["created_at"])
                        meta["alembic_version"] = str(parsed.get("alembic_version") or "")
                        if isinstance(parsed.get("counts"), dict):
                            meta["counts"] = parsed["counts"]
        except Exception:
            pass
        items.append(meta)
    return items


def _reencrypt_db_secrets(old_secret: str, new_secret: str) -> tuple[int, bool]:
    """Re-encrypt ServiceEndpoint credentials & SMTP password from old_secret to new_secret."""
    ep_count = 0
    smtp_updated = False
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        endpoints = db.scalars(select(ServiceEndpoint)).all()
        for ep in endpoints:
            changed = False
            for col in (
                "client_id_enc",
                "client_secret_enc",
                "username_enc",
                "password_enc",
                "integration_token_enc",
            ):
                ct = getattr(ep, col, None)
                if not ct:
                    continue
                dec = decrypt_secret(ct, secret_key=old_secret)
                if not dec.degraded and dec.value is not None:
                    setattr(ep, col, encrypt_secret(dec.value, secret_key=new_secret))
                    changed = True
            if changed:
                ep_count += 1

        smtp_row = db.get(SystemSetting, "smtp_password_enc")
        if smtp_row and smtp_row.value:
            dec_smtp = decrypt_smtp_secret(smtp_row.value, secret_key=old_secret)
            if not dec_smtp.degraded and dec_smtp.value is not None:
                smtp_row.value = encrypt_smtp_secret(dec_smtp.value, secret_key=new_secret) or ""
                smtp_row.updated_at = utc_iso()
                smtp_updated = True

    return ep_count, smtp_updated


def _run_alembic_upgrade_head() -> None:
    ini_path = BACKEND_DIR / "alembic.ini"
    if not ini_path.exists():
        return
    cfg = AlembicConfig(str(ini_path))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", get_settings().database_url)
    alembic_command.upgrade(cfg, "head")


def restore_backup_archive(raw_bytes: bytes, *, actor_email: str) -> dict[str, Any]:
    """Validate and atomically restore a `.tar.gz` backup archive onto the current container."""
    if not raw_bytes or len(raw_bytes) < 64:
        raise AppError(400, "BACKUP_FILE_EMPTY", "上传的备份文件为空或格式无效")
    if len(raw_bytes) > MAX_BACKUP_UPLOAD_BYTES:
        raise AppError(413, "BACKUP_FILE_TOO_LARGE", "备份文件超过 200MB 限制")

    db_path = resolve_sqlite_db_path()
    settings = get_settings()

    with tempfile.TemporaryDirectory(prefix="td_restore_") as tmp:
        tmp_dir = Path(tmp)
        try:
            tf = tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:gz")
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise AppError(400, "BACKUP_ARCHIVE_INVALID", f"无法解析 .tar.gz 备份包：{type(exc).__name__}") from exc

        extracted: dict[str, Path] = {}
        with tf:
            members = tf.getmembers()
            for member in members:
                clean_name = member.name.lstrip("./")
                if (
                    not clean_name
                    or "/" in clean_name
                    or "\\" in clean_name
                    or ".." in clean_name
                    or clean_name not in _ALLOWED_ARCHIVE_MEMBERS
                ):
                    raise AppError(
                        400,
                        "BACKUP_ARCHIVE_UNSAFE",
                        f"备份包包含非法或不支持的文件项：{member.name}",
                    )
                if not member.isfile():
                    raise AppError(400, "BACKUP_ARCHIVE_UNSAFE", "备份包仅允许包含普通文件")
                if member.size > MAX_MEMBER_UNCOMPRESSED_BYTES:
                    raise AppError(400, "BACKUP_FILE_TOO_LARGE", "备份包内部文件体积超限")
                src_f = tf.extractfile(member)
                if src_f is None:
                    raise AppError(400, "BACKUP_ARCHIVE_INVALID", f"无法读取备份项：{clean_name}")
                dest = tmp_dir / clean_name
                with dest.open("wb") as out_f:
                    shutil.copyfileobj(src_f, out_f)
                extracted[clean_name] = dest

        for required in ("manifest.json", "taskdeck.db", "runtime_secret"):
            if required not in extracted:
                raise AppError(
                    400,
                    "BACKUP_MISSING_MEMBER",
                    f"备份包缺少必需文件：{required}",
                )

        try:
            manifest = json.loads(extracted["manifest.json"].read_text(encoding="utf-8"))
        except Exception as exc:
            raise AppError(400, "BACKUP_MANIFEST_INVALID", "manifest.json 解析失败") from exc

        if not isinstance(manifest, dict) or manifest.get("format_version") != BACKUP_FORMAT_VERSION:
            raise AppError(400, "BACKUP_FORMAT_UNSUPPORTED", "不支持的备份包格式版本")

        checksums = manifest.get("sha256")
        if not isinstance(checksums, dict):
            raise AppError(400, "BACKUP_CHECKSUM_MISSING", "manifest.json 缺少 sha256 校验信息")

        actual_db_sha = _sha256_file(extracted["taskdeck.db"])
        if checksums.get("taskdeck.db") != actual_db_sha:
            raise AppError(400, "BACKUP_CHECKSUM_MISMATCH", "taskdeck.db 校验和不匹配，文件可能已损坏或被篡改")

        backup_secret = extracted["runtime_secret"].read_text(encoding="utf-8").strip()
        if not backup_secret or len(backup_secret) < 16:
            raise AppError(400, "BACKUP_SECRET_INVALID", "备份包中的 runtime_secret 无效")
        actual_secret_sha = _sha256_bytes(backup_secret.encode("utf-8"))
        if checksums.get("runtime_secret") != actual_secret_sha:
            raise AppError(400, "BACKUP_CHECKSUM_MISMATCH", "runtime_secret 校验和不匹配，文件可能已损坏或被篡改")

        # Validate SQLite integrity before touching live DB
        alembic_ver, counts = _inspect_sqlite_snapshot(extracted["taskdeck.db"])

        with _RESTORE_LOCK:
            # 1) Create pre-restore safety snapshot of current container
            pre_backup_name = ""
            if db_path.exists():
                pre_info = create_backup_archive(prefix="pre-restore")
                pre_backup_name = pre_info["filename"]

            prev_secret = settings.resolved_secret_key()
            explicit_env_secret = settings.secret_key.strip()
            warnings: list[str] = []

            # 2) Dispose engine & replace DB + clean WAL/SHM
            core_db.engine.dispose()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(db_path) + suffix)
                try:
                    sidecar.unlink(missing_ok=True)
                except OSError:
                    pass

            staged_db = db_path.parent / f".restore_{os.getpid()}.db"
            shutil.copy2(str(extracted["taskdeck.db"]), str(staged_db))
            try:
                os.replace(str(staged_db), str(db_path))
            except PermissionError:
                # Fallback for OSes where an open file handle blocks rename: stream via sqlite3.backup
                src_conn = sqlite3.connect(str(staged_db))
                dst_conn = sqlite3.connect(str(db_path), timeout=30.0)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
                    src_conn.close()
                staged_db.unlink(missing_ok=True)

            # 3) Restore .runtime_secret
            key_file = settings.data_dir / ".runtime_secret"
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            key_file.write_text(backup_secret, encoding="utf-8")
            try:
                os.chmod(key_file, 0o600)
            except OSError:
                pass

            # 4) Refresh settings & engine
            get_settings.cache_clear()
            core_db.configure_engine(get_settings().database_url)

            # Upgrade schema automatically if backup came from an older Alembic-tracked release
            if alembic_ver:
                try:
                    _run_alembic_upgrade_head()
                except Exception as exc:
                    warnings.append(f"自动执行 Alembic 迁移提示：{type(exc).__name__}")

            # 5) Reconcile encryption key if Container B explicitly pins a different TASKDECK_SECRET_KEY
            if explicit_env_secret and explicit_env_secret != backup_secret:
                ep_reenc, smtp_reenc = _reencrypt_db_secrets(backup_secret, explicit_env_secret)
                secret_mode = "reencrypted_for_env_secret"
                relogin_recommended = False
                warnings.append(
                    f"检测到当前容器固定了不同的 TASKDECK_SECRET_KEY，已自动将 {ep_reenc} 个服务节点凭据"
                    f"{'及 SMTP 密码' if smtp_reenc else ''}重加密为当前密钥；"
                    "若需兼容旧容器未兑换卡密，请将本容器 TASKDECK_SECRET_KEY 设为与原容器一致。"
                )
            elif explicit_env_secret:
                secret_mode = "matched_env_secret"
                relogin_recommended = False
            else:
                secret_mode = "adopted_runtime_secret"
                relogin_recommended = prev_secret != backup_secret

            # 6) Flush in-memory upstream token caches
            qinglong_async._openapi_tokens.clear()
            qinglong_async._web_tokens.clear()
            daidai_async._openapi_tokens.clear()
            daidai_async._web_tokens.clear()
            yyb_async._sessions.clear()

            # 7) Record audit log in restored DB (never log any secret!)
            with core_db.SessionLocal() as db, atomic_write_tx(db):
                db.add(
                    AuditLog(
                        operator_id=None,
                        operator_label=actor_email,
                        action="admin.backup.restore",
                        target_type="system",
                        target_id="database",
                        before_summary=json.dumps({"pre_restore_backup": pre_backup_name}, ensure_ascii=False),
                        after_summary=json.dumps(
                            {
                                "alembic_version": alembic_ver,
                                "counts": counts,
                                "secret_mode": secret_mode,
                            },
                            ensure_ascii=False,
                        ),
                        request_id="",
                        created_at=utc_iso(),
                    )
                )

    return {
        "ok": True,
        "message": "备份已成功恢复至当前容器" + ("（签名密钥已切换为原容器密钥，请重新登录）" if relogin_recommended else ""),
        "alembic_version": alembic_ver,
        "counts": counts,
        "pre_restore_backup": pre_backup_name,
        "secret_mode": secret_mode,
        "relogin_recommended": relogin_recommended,
        "warnings": warnings,
    }
