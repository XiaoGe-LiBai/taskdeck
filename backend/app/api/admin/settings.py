"""Admin system settings hot-update endpoints."""
from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import SystemSetting, User
from app.schemas.admin import (
    SystemSettingItem,
    SystemSettingsResponse,
    SystemSettingsUpdateRequest,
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
        "slot_price",
    }
)
_POSITIVE_INT_KEYS = frozenset({"vip1_days", "vip2_days"})
_BPS_KEYS = frozenset({"vip1_pay_bps", "vip2_pay_bps"})
_MULT_KEYS = frozenset({"vip1_signin_mult", "vip2_signin_mult"})
_INT_LIST_KEYS = frozenset({"checkin_streak_bonuses", "checkin_surprise_pool"})


def _normalize_setting_value(key: str, raw: Any) -> str:
    if key in _INT_LIST_KEYS:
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
            if val < 0:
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
