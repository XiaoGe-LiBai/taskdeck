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
    synced_to_upstream: bool = False
    message: str = "备注已保存并同步至应用宝容器"
    account: BoundAccountOut


class CreateRebindLinkResponse(BaseModel):
    ok: bool = True
    link_id: int
    token: str
    path: str
    expires_at: str
    expires_in_seconds: int = 1800


class PublicRebindInfoResponse(BaseModel):
    ok: bool = True
    status: Literal["active", "used", "expired", "revoked"]
    nickname: str = ""
    masked_ref: str = ""
    login_channel: str = "pcmgr"
    expires_at: str = ""
    site_name: str = "托管鸭 · TaskDeck"


class PublicRebindStartRequest(BaseModel):
    scan_channel: Literal["pcmgr", "yyb", "gameassist"] = "pcmgr"


class PublicRebindStartResponse(BaseModel):
    ok: bool = True
    session_id: str
    status: str = "waiting"
    scan_channel: str = "pcmgr"
    effective_channel: str = ""
    channel_forwarded: bool = False
    channel_message: str = ""
    qr_image_url: str
    expires_at: str
    expires_in_seconds: int = 180


class PublicRebindStatusResponse(BaseModel):
    ok: bool = True
    session_id: str
    status: Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]
    nickname: str | None = None
    masked_ref: str | None = None
    error_message: str = ""
    expires_at: str = ""
    link_used: bool = False


# ---------------------------------------------------------------------------
# Per-Account YYB-Go Independent Push & Hosted Jobs / Runs
# ---------------------------------------------------------------------------

YybPushChannel = Literal["none", "serverchan", "pushplus", "qywx", "webhook"]


class AccountPushConfigOut(BaseModel):
    channel: YybPushChannel = "none"
    token_configured: bool = False
    topic_configured: bool = False


class UpdateAccountPushRequest(BaseModel):
    channel: YybPushChannel
    token: str = Field(default="", max_length=512)
    topic: str | None = Field(default=None, max_length=128)


class AccountHostedJobOut(BaseModel):
    script_key: str
    name: str
    schedule: str = ""
    provisioned: bool = False
    enabled: bool = False
    running: bool = False
    ql_cron_id: int | None = None
    last_execution_at: int = 0
    last_running_time: int = 0
    global_task_active: bool = False


class AccountHostedJobsResponse(BaseModel):
    items: list[AccountHostedJobOut] = Field(default_factory=list)
    count: int = 0


class ToggleAccountJobRequest(BaseModel):
    script_key: str = Field(min_length=1, max_length=200)
    enabled: bool


class ToggleAccountJobResponse(BaseModel):
    ok: bool = True
    enabled: bool
    provisioned: bool = False
    ql_cron_id: int | None = None


class RunAccountJobRequest(BaseModel):
    script_key: str = Field(min_length=1, max_length=200)


class RunAccountJobResponse(BaseModel):
    ok: bool = True
    started: bool = True
    script_key: str
    name: str = ""
    ql_cron_id: int | None = None
    submitted_at: int = 0


class AccountHostedRunOut(BaseModel):
    script_key: str
    name: str = ""
    ql_cron_id: int | None = None
    log_key: str
    started_at: int = 0
    size: int = 0
    running: bool = False
    status: str = ""


class AccountHostedRunsResponse(BaseModel):
    items: list[AccountHostedRunOut] = Field(default_factory=list)
    count: int = 0


class AccountRunLogRequest(BaseModel):
    log_key: str = Field(min_length=1, max_length=300)
    script_key: str = Field(default="", max_length=200)


class AccountLogResponse(BaseModel):
    script_key: str = ""
    log_key: str = ""
    log: str = ""
    truncated: bool = False
