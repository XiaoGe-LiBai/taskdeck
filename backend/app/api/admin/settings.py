"""Admin system settings hot-update endpoints."""
from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.crypto import encrypt_smtp_secret, mask_secret
from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.core.ratelimit import extract_client_ip, smtp_test_rate_limiter
from app.deps import require_admin
from app.models import Announcement, SystemSetting, User
from app.schemas.admin import (
    SmtpConfigResponse,
    SmtpConfigUpdateRequest,
    SmtpTestRequest,
    SmtpTestResponse,
    SystemSettingItem,
    SystemSettingsResponse,
    SystemSettingsUpdateRequest,
)
from app.schemas.common import AnnouncementItem
from app.services.email_otp import (
    REGISTER_BONUS_MAX_POINTS,
    SMTP_SETTING_KEYS,
    load_effective_smtp_config,
    normalize_domain_list_input,
    parse_domain_list,
    send_test_email_sync,
)
from app.services.ledger import get_economy_settings, write_audit_log

router = APIRouter(tags=["admin-settings"])

_NON_NEGATIVE_INT_KEYS = frozenset(
    {
        "checkin_base_reward",
        "lucky_flip_daily_limit",
        "lucky_flip_cooldown_seconds",
        "lucky_flip_max_single_reward",
        "lucky_flip_daily_cap",
        "vip1_price",
        "vip1_slots",
        "vip2_price",
        "vip2_slots",
        "vip1_flip_daily_limit",
        "vip2_flip_daily_limit",
        "slot_price",
        "default_user_slots",
    }
)
_POSITIVE_INT_KEYS = frozenset({"vip1_days", "vip2_days"})
_BPS_KEYS = frozenset({"vip1_pay_bps", "vip2_pay_bps"})
_MULT_KEYS = frozenset({"vip1_signin_mult", "vip2_signin_mult"})
_NON_NEGATIVE_INT_LIST_KEYS = frozenset({"checkin_streak_bonuses"})
_SIGNED_INT_LIST_KEYS = frozenset({"checkin_surprise_pool"})


def _normalize_setting_value(key: str, raw: Any) -> str:
    if key in _NON_NEGATIVE_INT_LIST_KEYS or key in _SIGNED_INT_LIST_KEYS:
        allow_negative = key in _SIGNED_INT_LIST_KEYS
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise AppError(400, "INVALID_SETTING", f"{key} 必须是整数数组") from exc
        else:
            parsed = raw
        if not isinstance(parsed, list) or not parsed:
            raise AppError(400, "INVALID_SETTING", f"{key} 不能为空数组")
        cleaned: list[int] = []
        for item in parsed:
            if isinstance(item, bool):
                raise AppError(400, "INVALID_SETTING", f"{key} 不允许包含布尔值")
            try:
                val = int(item)
            except (ValueError, TypeError) as exc:
                raise AppError(400, "INVALID_SETTING", f"{key} 包含非整数项") from exc
            if not allow_negative and val < 0:
                raise AppError(400, "INVALID_SETTING", f"{key} 不允许包含负数")
            cleaned.append(val)
        return json.dumps(cleaned)

    if key in _NON_NEGATIVE_INT_KEYS:
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 不允许为布尔值")
        try:
            val = int(raw)
        except (ValueError, TypeError) as exc:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须为整数") from exc
        if val < 0:
            raise AppError(400, "INVALID_SETTING", f"{key} 不能小于 0")
        return str(val)

    if key in _POSITIVE_INT_KEYS:
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 不允许为布尔值")
        try:
            val = int(raw)
        except (ValueError, TypeError) as exc:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须为正整数") from exc
        if val < 1:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须大于或等于 1")
        return str(val)

    if key in _BPS_KEYS:
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 不允许为布尔值")
        try:
            val = int(raw)
        except (ValueError, TypeError) as exc:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须为基点整数 (100-10000)") from exc
        if val < 100 or val > 10000:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须在 100 到 10000 之间")
        return str(val)

    if key in _MULT_KEYS:
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 不允许为布尔值")
        try:
            val_f = float(raw)
        except (ValueError, TypeError) as exc:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须为数字") from exc
        if not math.isfinite(val_f) or val_f < 1.0 or val_f > 10.0:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须在 1.0 到 10.0 之间")
        return str(val_f)

    if key in ("invite_code_required", "register_bonus_enabled"):
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 请传入字符串 'true' 或 'false'")
        val_s = str(raw).strip().lower()
        if val_s not in ("true", "false"):
            raise AppError(400, "INVALID_SETTING", f"{key} 必须是 'true' 或 'false'")
        return val_s

    if key == "register_bonus_points":
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 不允许为布尔值")
        try:
            val = int(raw)
        except (ValueError, TypeError) as exc:
            raise AppError(400, "INVALID_SETTING", f"{key} 必须为整数（单位：分，100=1.00 PTS）") from exc
        if val < 0 or val > REGISTER_BONUS_MAX_POINTS:
            raise AppError(
                400,
                "INVALID_SETTING",
                f"{key} 必须在 0 到 {REGISTER_BONUS_MAX_POINTS} 之间",
            )
        return str(val)

    if key == "email_domain_mode":
        val_s = str(raw).strip().lower()
        if val_s not in ("all", "whitelist", "blacklist"):
            raise AppError(
                400,
                "INVALID_SETTING",
                f"{key} 必须是 all、whitelist 或 blacklist",
            )
        return val_s

    if key in ("email_domain_whitelist", "email_domain_blacklist"):
        if isinstance(raw, list):
            return normalize_domain_list_input(",".join(str(x) for x in raw))
        return normalize_domain_list_input(str(raw))

    if isinstance(raw, list):
        return json.dumps(raw, ensure_ascii=False)
    return str(raw).strip()


@router.get("/settings", response_model=SystemSettingsResponse, operation_id="adminGetSettings")
def get_settings_view(db: Session = Depends(get_db)) -> SystemSettingsResponse:
    rows = db.scalars(
        select(SystemSetting)
        .where(SystemSetting.key != "smtp_password_enc")
        .order_by(SystemSetting.key)
    ).all()
    return SystemSettingsResponse(
        items=[SystemSettingItem.model_validate(r) for r in rows],
        economy=get_economy_settings(db),
    )


def _smtp_cfg_to_response(db: Session) -> SmtpConfigResponse:
    cfg = load_effective_smtp_config(db)
    pw_mask = mask_secret(cfg.password) if (cfg.password and not cfg.password_degraded) else ("****" if cfg.has_password else "")
    return SmtpConfigResponse(
        enabled=cfg.enabled,
        host=cfg.host,
        port=cfg.port,
        security=cfg.security,
        username=cfg.username,
        has_password=cfg.has_password,
        password_mask=pw_mask,
        password_degraded=cfg.password_degraded,
        from_email=cfg.from_email,
        from_name=cfg.from_name,
        source=cfg.source,
        effective_configured=cfg.is_configured,
    )


def _upsert_setting(db: Session, key: str, value: str, now_ts: str, description: str = "") -> None:
    row = db.get(SystemSetting, key)
    if row is None:
        db.add(SystemSetting(key=key, value=value, description=description, updated_at=now_ts))
    else:
        row.value = value
        row.updated_at = now_ts


@router.get("/settings/smtp", response_model=SmtpConfigResponse, operation_id="adminGetSmtpConfig")
def get_smtp_config_view(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SmtpConfigResponse:
    return _smtp_cfg_to_response(db)


@router.put("/settings/smtp", response_model=SmtpConfigResponse, operation_id="adminUpdateSmtpConfig")
def update_smtp_config_view(
    payload: SmtpConfigUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SmtpConfigResponse:
    host = payload.host.strip()
    username = payload.username.strip()
    from_email = payload.from_email.strip()
    from_name = payload.from_name.strip()

    if payload.enabled and not host:
        raise AppError(400, "INVALID_SMTP_CONFIG", "启用发件服务时必须填写 SMTP 服务器地址 (host)")
    if payload.enabled and not (from_email or username):
        raise AppError(400, "INVALID_SMTP_CONFIG", "启用发件服务时必须填写发件人邮箱或 SMTP 用户名")

    with atomic_write_tx(db):
        before = _smtp_cfg_to_response(db).model_dump()
        now_ts = utc_iso()

        _upsert_setting(db, "smtp_enabled", "true" if payload.enabled else "false", now_ts, "是否启用发件邮箱")
        _upsert_setting(db, "smtp_host", host, now_ts, "SMTP 服务器地址")
        _upsert_setting(db, "smtp_port", str(payload.port), now_ts, "SMTP 端口")
        _upsert_setting(db, "smtp_security", payload.security, now_ts, "SMTP 安全协议")
        _upsert_setting(db, "smtp_username", username, now_ts, "SMTP 用户名")
        _upsert_setting(db, "smtp_from_email", from_email, now_ts, "发件人邮箱")
        _upsert_setting(db, "smtp_from_name", from_name, now_ts, "发件人显示名称")

        existing_pw_row = db.get(SystemSetting, "smtp_password_enc")
        if "password" in set(payload.clear_fields):
            if existing_pw_row is not None:
                existing_pw_row.value = ""
                existing_pw_row.updated_at = now_ts
        elif payload.password is not None and payload.password.strip() != "":
            enc = encrypt_smtp_secret(payload.password.strip())
            _upsert_setting(db, "smtp_password_enc", enc or "", now_ts, "SMTP 授权码/密码（加密）")

        db.flush()
        after_resp = _smtp_cfg_to_response(db)
        write_audit_log(
            db,
            admin,
            action="admin.settings.smtp.update",
            target_type="system_settings",
            target_id="smtp",
            before_obj=before,
            after_obj=after_resp.model_dump(),
        )
        return after_resp


@router.post("/settings/smtp/test", response_model=SmtpTestResponse, operation_id="adminTestSmtpConfig")
async def test_smtp_config_view(
    payload: SmtpTestRequest,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SmtpTestResponse:
    ip = extract_client_ip(request)
    smtp_test_rate_limiter.ensure_and_record(ip, admin.email)

    cfg = load_effective_smtp_config(db)
    site_row = db.get(SystemSetting, "site_name")
    site_name = (site_row.value if site_row and site_row.value else get_settings().app_name).strip()

    try:
        await run_in_threadpool(send_test_email_sync, cfg, payload.to_email, site_name=site_name)
    except AppError as exc:
        with atomic_write_tx(db):
            write_audit_log(
                db,
                admin,
                action="admin.settings.smtp.test",
                target_type="system_settings",
                target_id="smtp",
                before_obj={"to_email": payload.to_email, "source": cfg.source},
                after_obj={"ok": False, "code": exc.code, "message": exc.message},
            )
        raise

    with atomic_write_tx(db):
        write_audit_log(
            db,
            admin,
            action="admin.settings.smtp.test",
            target_type="system_settings",
            target_id="smtp",
            before_obj={"to_email": payload.to_email, "source": cfg.source},
            after_obj={"ok": True, "host": cfg.host, "port": cfg.port, "security": cfg.security},
        )
    return SmtpTestResponse(
        ok=True,
        message=f"测试邮件已发送至 {payload.to_email}，请查收",
        source=cfg.source,
    )


@router.get("/overview/stats", operation_id="adminGetOverviewStats")
def get_overview_stats(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Read-only points economy snapshot + storage & secret backup status hint."""
    from datetime import timedelta
    from pathlib import Path
    from sqlalchemy import func

    from app.core.config import get_settings
    from app.core.db import utc_now
    from app.models import Card, Order, PointsTransaction

    cutoff_7d = utc_iso(utc_now() - timedelta(days=7))
    total_balance = int(db.scalar(select(func.coalesce(func.sum(User.points_balance), 0))) or 0)
    total_spent = int(db.scalar(select(func.coalesce(func.sum(User.points_spent), 0))) or 0)
    issued_7d = int(
        db.scalar(
            select(func.coalesce(func.sum(PointsTransaction.amount), 0)).where(
                PointsTransaction.created_at >= cutoff_7d,
                PointsTransaction.amount > 0,
            )
        )
        or 0
    )
    spent_7d = int(
        db.scalar(
            select(func.coalesce(func.sum(-PointsTransaction.amount), 0)).where(
                PointsTransaction.created_at >= cutoff_7d,
                PointsTransaction.amount < 0,
            )
        )
        or 0
    )
    unused_cards_count = int(
        db.scalar(select(func.count(Card.id)).where(Card.status == "unused")) or 0
    )
    unused_cards_points = int(
        db.scalar(
            select(func.coalesce(func.sum(Card.points_value), 0)).where(Card.status == "unused")
        )
        or 0
    )
    from app.models import Product

    vip_orders_count = int(
        db.scalar(
            select(func.count(Order.id))
            .join(Product, Order.product_id == Product.id)
            .where(
                Order.status == "paid",
                Product.product_type == "vip",
            )
        )
        or 0
    )

    settings = get_settings()
    db_size_mb: float | None = None
    last_backup_at: str | None = None
    if settings.database_url.startswith("sqlite:///"):
        db_path = Path(settings.database_url[len("sqlite:///") :])
        if db_path.exists():
            db_size_mb = round(db_path.stat().st_size / (1024 * 1024), 2)
        bak_root = db_path.parent / "backups"
        if bak_root.exists():
            dirs = sorted(
                [p for p in bak_root.iterdir() if p.is_dir() and p.name.startswith("td_")],
                reverse=True,
            )
            if dirs:
                last_backup_at = dirs[0].name

    secret_source = "env" if (settings.secret_key or "").strip() else "runtime_secret_file"
    return {
        "economy": {
            "total_balance": total_balance,
            "total_spent": total_spent,
            "issued_7d": issued_7d,
            "spent_7d": spent_7d,
            "net_7d": issued_7d - spent_7d,
            "unused_cards_count": unused_cards_count,
            "unused_cards_points": unused_cards_points,
            "vip_orders_count": vip_orders_count,
        },
        "storage": {
            "db_size_mb": db_size_mb,
            "secret_source": secret_source,
            "last_backup_at": last_backup_at,
            "backup_hint": "请确保 taskdeck.db 与密钥（.runtime_secret 或 TASKDECK_SECRET_KEY）成对备份，否则卡密与节点凭据将无法解密。",
        },
    }


class AnnouncementUpsertRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(default="", max_length=2000)


@router.get(
    "/announcements",
    response_model=list[AnnouncementItem],
    operation_id="adminListAnnouncements",
)
def admin_list_announcements(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[AnnouncementItem]:
    rows = db.scalars(select(Announcement).order_by(Announcement.id.desc())).all()
    return [AnnouncementItem.model_validate(r) for r in rows]


@router.post(
    "/announcements",
    response_model=AnnouncementItem,
    status_code=201,
    operation_id="adminCreateAnnouncement",
)
def admin_create_announcement(
    payload: AnnouncementUpsertRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AnnouncementItem:
    with atomic_write_tx(db):
        row = Announcement(
            title=payload.title.strip(),
            content=payload.content.strip(),
            published_at=utc_iso(),
        )
        db.add(row)
        db.flush()
        return AnnouncementItem.model_validate(row)


@router.put(
    "/announcements/{announcement_id}",
    response_model=AnnouncementItem,
    operation_id="adminUpdateAnnouncement",
)
def admin_update_announcement(
    announcement_id: int,
    payload: AnnouncementUpsertRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AnnouncementItem:
    with atomic_write_tx(db):
        row = db.get(Announcement, announcement_id)
        if row is None:
            raise AppError(404, "ANNOUNCEMENT_NOT_FOUND", "公告不存在")
        row.title = payload.title.strip()
        row.content = payload.content.strip()
        row.published_at = utc_iso()
        db.flush()
        return AnnouncementItem.model_validate(row)


@router.put("/settings", response_model=SystemSettingsResponse, operation_id="adminUpdateSettings")
def update_settings_view(
    payload: SystemSettingsUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SystemSettingsResponse:
    if not payload.settings:
        raise AppError(400, "EMPTY_SETTINGS", "未提交任何配置项")

    with atomic_write_tx(db):
        before: dict[str, str] = {}
        after: dict[str, str] = {}
        now_ts = utc_iso()

        for raw_key, raw_val in payload.settings.items():
            key = raw_key.strip()
            if not key or len(key) > 128:
                raise AppError(400, "INVALID_SETTING_KEY", f"非法配置键名: {raw_key}")
            if key in SMTP_SETTING_KEYS:
                raise AppError(400, "INVALID_SETTING", "SMTP 发件配置请使用专用邮件配置接口保存")
            normalized = _normalize_setting_value(key, raw_val)
            existing = db.get(SystemSetting, key)
            if existing is None:
                before[key] = ""
                db.add(
                    SystemSetting(
                        key=key,
                        value=normalized,
                        description="",
                        updated_at=now_ts,
                    )
                )
            else:
                before[key] = existing.value
                existing.value = normalized
                existing.updated_at = now_ts
            after[key] = normalized

        db.flush()
        mode_row = db.get(SystemSetting, "email_domain_mode")
        wl_row = db.get(SystemSetting, "email_domain_whitelist")
        eff_mode = (mode_row.value if mode_row else "all").strip().lower()
        eff_wl = parse_domain_list(wl_row.value if wl_row else "")
        if eff_mode == "whitelist" and not eff_wl:
            raise AppError(
                400,
                "INVALID_SETTING",
                "邮箱后缀白名单模式下，白名单列表不能为空",
            )
        write_audit_log(
            db,
            admin,
            action="admin.settings.update",
            target_type="system_settings",
            target_id="global",
            before_obj=before,
            after_obj=after,
        )

    rows = db.scalars(
        select(SystemSetting)
        .where(SystemSetting.key != "smtp_password_enc")
        .order_by(SystemSetting.key)
    ).all()
    return SystemSettingsResponse(
        items=[SystemSettingItem.model_validate(r) for r in rows],
        economy=get_economy_settings(db),
    )
