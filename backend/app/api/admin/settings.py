"""Admin system settings hot-update endpoints."""
from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from pydantic import BaseModel, Field

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import Announcement, SystemSetting, User
from app.schemas.admin import (
    SystemSettingItem,
    SystemSettingsResponse,
    SystemSettingsUpdateRequest,
)
from app.schemas.common import AnnouncementItem
from app.services.email_otp import normalize_domain_list_input, parse_domain_list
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

    if key == "invite_code_required":
        if isinstance(raw, bool):
            raise AppError(400, "INVALID_SETTING", f"{key} 请传入字符串 'true' 或 'false'")
        val_s = str(raw).strip().lower()
        if val_s not in ("true", "false"):
            raise AppError(400, "INVALID_SETTING", f"{key} 必须是 'true' 或 'false'")
        return val_s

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
    rows = db.scalars(select(SystemSetting).order_by(SystemSetting.key)).all()
    return SystemSettingsResponse(
        items=[SystemSettingItem.model_validate(r) for r in rows],
        economy=get_economy_settings(db),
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

    rows = db.scalars(select(SystemSetting).order_by(SystemSetting.key)).all()
    return SystemSettingsResponse(
        items=[SystemSettingItem.model_validate(r) for r in rows],
        economy=get_economy_settings(db),
    )
