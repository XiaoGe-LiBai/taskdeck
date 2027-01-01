"""Activity center, enrollment preferences, and in-activity YYB QR binding schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ActivityPreferences(BaseModel):
    auto_retry: bool = True
    notify_on_hit: bool = True
    max_budget_yuan: int = Field(default=30, ge=0, le=500)
    preferred_window: Literal["09:00", "11:00", "12:00", "18:00", "20:00", "ANY"] = "ANY"
    remark: str = Field(default="", max_length=120)


class ActivityItem(BaseModel):
    id: int
    project_key: str
    channel: str
    category: str
    name: str
    description: str
    bind_type: Literal["yyb_qr", "env", "config"]
    env_name: str
    endpoint_id: int | None = None
    ql_endpoint_id: int | None = None
    ql_sync_mode: Literal["config", "env", "task"] = "config"
    points_cost: int
    pay_points_cost: int
    priority_cost: int
    reward_hint: str
    schedule_hint: str
    mini_program_link: str | None = None
    min_vip_level: int
    deadline_at: str | None = None
    status: str
    featured: bool
    enrolled_count: int
    enrolled: bool
    enrollment_status: str | None = None
    priority_weight: int = 0
    bound_account_id: int | None = None
    selected_bound_account_ids: list[int] = Field(default_factory=list)
    preferences: ActivityPreferences
    last_run_at: str | None = None


class ActivityListResponse(BaseModel):
    items: list[ActivityItem]
    total: int
    active_count: int
    yyb_standby: bool = False


class ActivityEnrollRequest(BaseModel):
    preferences: ActivityPreferences | None = None
    use_priority: bool = False
    bound_account_id: int | None = None
    bound_account_ids: list[int] | None = None


class ActivityAccountsUpdateRequest(BaseModel):
    bound_account_ids: list[int] = Field(default_factory=list)


class ActivityEnrollResponse(BaseModel):
    ok: bool = True
    activity_id: int
    enrolled: bool
    enrollment_status: str
    paid_points: int = 0
    paid_priority: int = 0
    refunded: int = 0
    balance: int
    message: str
    ql_sync_status: str = ""
    ql_sync_message: str = ""
    preferences: ActivityPreferences


class YybProxyConfig(BaseModel):
    mode: Literal["direct", "static", "api", "profile"] = "direct"
    proxy_type: str = ""
    static_proxy: str = ""
    api_url: str = ""
    provider_profile_id: int | None = None
    region_code: str = ""
    region_province: str = ""
    region_city: str = ""
    refresh_ahead_minutes: int = Field(default=0, ge=0, le=1440)


YybScanChannel = Literal["yyb", "pcmgr", "gameassist"]


class YybQrStartRequest(BaseModel):
    endpoint_id: int | None = None
    project_id: int | None = None
    scan_channel: YybScanChannel | None = None
    rebind_account_id: int | None = None
    proxy: YybProxyConfig | None = None


class YybQrStartResponse(BaseModel):
    session_id: str
    endpoint_id: int
    project_id: int | None = None
    scan_channel: YybScanChannel = "pcmgr"
    effective_channel: str = ""
    channel_mode: str = "container_default"
    channel_forwarded: bool = False
    channel_message: str = ""
    status: Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]
    qr_image_url: str
    events_url: str
    expires_at: str
    expires_in_seconds: int


class YybQrStatusResponse(BaseModel):
    session_id: str
    status: Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]
    scan_channel: str = ""
    effective_channel: str = ""
    channel_mode: str = "container_default"
    channel_forwarded: bool = False
    external_ref: str | None = None
    nickname: str | None = None
    bound_account_id: int | None = None
    error_message: str = ""
    expires_at: str
