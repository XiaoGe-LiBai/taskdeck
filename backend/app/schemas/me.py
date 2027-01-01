"""User bound accounts and slot summary schemas."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class BoundAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    endpoint_id: int
    endpoint_name: str = ""
    endpoint_status: str = "standby"
    channel: Literal["yyb", "qinglong"]
    login_channel: str = ""
    external_ref: str
    yyb_id: int | None = None
    nickname: str
    remark: str = ""
    avatar: str = ""
    proxy_mode: str = ""
    proxy_label: str = ""
    next_refresh_at: str | None = None
    credential_expires_at: str | None = None
    rescan_recommended: bool = False
    renewal_health: str = ""
    status: Literal["active", "expired", "disabled"]
    last_refresh_at: str | None = None
    last_keepalive_message: str = ""
    last_keepalive_ok: bool | None = None
    enrolled_projects_count: int = 0
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class MyAccountsResponse(BaseModel):
    items: list[BoundAccountOut]
    slot_used: int
    slot_total: int
    slot_effective: int
    over_limit: bool
    can_bind_more: bool


class RefreshBoundAccountResponse(BaseModel):
    ok: bool = True
    message: str
    account: BoundAccountOut


class UnbindBoundAccountResponse(BaseModel):
    ok: bool = True
    message: str
    cancelled_enrollments: int = 0
    ql_sync_summary: str = ""


class SyncYybAccountsResponse(BaseModel):
    ok: bool = True
    message: str
    imported: int = 0
    updated: int = 0
    marked_offline: int = 0
    skipped: int = 0


class UpdateBoundAccountRemarkRequest(BaseModel):
    remark: str = Field(default="", max_length=100)


class UpdateBoundAccountRemarkResponse(BaseModel):
    ok: bool = True
    message: str = "备注已保存（仅本地备注）"
    account: BoundAccountOut
