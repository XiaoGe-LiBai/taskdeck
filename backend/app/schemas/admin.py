"""Admin console Pydantic v2 schemas (users, access, cards, products, activities, settings, endpoints, audit)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import NormalizedEmail
from app.schemas.payments import OrderOut

ENDPOINT_SECRET_FIELDS: frozenset[str] = frozenset(
    {"client_id", "client_secret", "username", "password", "integration_token"}
)
EndpointSecretField = Literal[
    "client_id", "client_secret", "username", "password", "integration_token"
]


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


class AdminUserItem(BaseModel):
    id: int
    email: str
    nickname: str
    role: Literal["user", "admin"]
    status: Literal["normal", "banned"]
    points_balance: int
    points_spent: int
    vip_level: int
    vip_expire: str | None = None
    slot_total: int
    slot_used: int
    slot_effective: int
    over_limit: bool
    invite_code: str | None = None
    remark: str
    last_login_ip: str | None = None
    last_login_at: str | None = None
    created_at: str


class AdminUserListResponse(BaseModel):
    items: list[AdminUserItem]
    total: int
    page: int
    size: int


class AdminUserUpdateRequest(BaseModel):
    nickname: str | None = Field(default=None, max_length=120)
    status: Literal["normal", "banned"] | None = None
    role: Literal["user", "admin"] | None = None
    vip_level: int | None = Field(default=None, ge=0, le=2)
    vip_expire: str | None = None
    slot_total: int | None = Field(default=None, ge=0, le=1000)
    remark: str | None = Field(default=None, max_length=500)


class AdminResetPasswordResponse(BaseModel):
    ok: bool = True
    user_id: int
    temporary_password: str
    message: str


class AdminAdjustPointsRequest(BaseModel):
    delta: int
    note: str = Field(..., min_length=1, max_length=255)

    @field_validator("delta")
    @classmethod
    def validate_nonzero_delta(cls, v: int) -> int:
        if v == 0:
            raise ValueError("调整积分不能为 0")
        return v


class AdminAdjustPointsResponse(BaseModel):
    ok: bool = True
    user_id: int
    delta: int
    balance_after: int
    transaction_id: int


# ---------------------------------------------------------------------------
# Access (Invites & Email Whitelist)
# ---------------------------------------------------------------------------


class InviteCodeCreateRequest(BaseModel):
    code: str | None = Field(default=None, max_length=64)
    kind: Literal["single", "limited", "permanent"] = "single"
    max_uses: int = Field(default=1, ge=0, le=100000)
    expires_at: str | None = None
    note: str = Field(default="", max_length=255)


class InviteCodeItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    kind: Literal["single", "limited", "permanent"]
    max_uses: int
    used_count: int
    expires_at: str | None = None
    status: Literal["active", "disabled", "exhausted"]
    note: str
    created_by: int | None = None
    created_at: str


class InviteCodeListResponse(BaseModel):
    items: list[InviteCodeItem]
    total: int


class WhitelistCreateRequest(BaseModel):
    email: NormalizedEmail
    note: str = Field(default="", max_length=255)


class WhitelistItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    used: bool
    note: str
    used_at: str | None = None
    created_by: int | None = None
    created_at: str


class WhitelistListResponse(BaseModel):
    items: list[WhitelistItem]
    total: int


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------


class CardBatchCreateRequest(BaseModel):
    count: int = Field(..., ge=1, le=500)
    points_value: int = Field(..., ge=1, le=10000000)
    channel_tag: str = Field(default="", max_length=64)
    prefix: str = Field(default="XG", max_length=12)


class CardItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code_mask: str
    points_value: int
    channel_tag: str
    batch_id: str
    status: Literal["unused", "used", "void"]
    user_id: int | None = None
    used_at: str | None = None
    used_user_email: str = ""
    used_user_nickname: str = ""
    used_balance_after: int | None = None
    created_by: int | None = None
    creator_label: str = ""
    archived_at: str | None = None
    created_at: str


class CardBatchCreateResponse(BaseModel):
    ok: bool = True
    batch_id: str
    count: int
    points_value: int
    channel_tag: str
    creator_label: str = ""
    created_at: str = ""
    codes: list[str]
    items: list[CardItem]


class CardBatchSummaryItem(BaseModel):
    batch_id: str
    points_value: int
    channel_tag: str
    total_count: int
    unused_count: int
    used_count: int
    void_count: int
    archived_count: int
    creator_label: str = ""
    created_at: str


class CardBatchSummaryResponse(BaseModel):
    items: list[CardBatchSummaryItem]
    total: int


class CardBulkActionRequest(BaseModel):
    action: Literal["void", "archive", "unarchive", "delete"]
    card_ids: list[int] | None = None
    batch_id: str | None = None


class CardBulkActionResponse(BaseModel):
    ok: bool = True
    affected: int = 0
    skipped: int = 0
    message: str


class CardListResponse(BaseModel):
    items: list[CardItem]
    total: int
    page: int
    size: int


# ---------------------------------------------------------------------------
# Products & Orders
# ---------------------------------------------------------------------------


class AdminProductCreateRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    product_type: Literal["vip", "slot", "membership", "pack"]
    target_vip_level: int = Field(default=0, ge=0, le=2)
    grant_value: int = Field(..., ge=1)
    points_price: int = Field(..., ge=0)
    badge: str = Field(default="", max_length=32)
    sort_order: int = 0
    status: Literal["enabled", "disabled"] = "enabled"


class AdminProductUpdateRequest(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    product_type: Literal["vip", "slot", "membership", "pack"] | None = None
    target_vip_level: int | None = Field(default=None, ge=0, le=2)
    grant_value: int | None = Field(default=None, ge=1)
    points_price: int | None = Field(default=None, ge=0)
    badge: str | None = Field(default=None, max_length=32)
    sort_order: int | None = None
    status: Literal["enabled", "disabled"] | None = None


class AdminProductItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str
    product_type: Literal["vip", "slot", "membership", "pack"]
    target_vip_level: int = 0
    grant_value: int
    points_price: int
    badge: str
    sort_order: int
    status: Literal["enabled", "disabled"]
    created_at: str


class AdminProductListResponse(BaseModel):
    items: list[AdminProductItem]
    total: int


class AdminOrderListResponse(BaseModel):
    items: list[OrderOut]
    total: int
    page: int
    size: int


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------


class AdminActivityCreateRequest(BaseModel):
    project_key: str = Field(..., min_length=1, max_length=128)
    channel: Literal["yyb", "qinglong"] = "yyb"
    category: str = Field(default="daily", min_length=1, max_length=32)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    bind_type: Literal["yyb_qr", "env", "config"] = "yyb_qr"
    env_name: str = Field(default="", max_length=128)
    endpoint_id: int | None = None
    ql_endpoint_id: int | None = None
    ql_sync_mode: Literal["config", "env", "task"] = "config"
    inject_var_name: str = Field(default="", max_length=128)
    inject_format: Literal["server_lines", "at", "lines", "comma"] = "at"
    inject_server_prefix: str = Field(default="", max_length=128)
    task_env_overrides: str | None = Field(default=None, max_length=2000)
    pre_run_command: str | None = Field(default=None, max_length=2000)
    post_run_command: str | None = Field(default=None, max_length=2000)
    pre_run_fail_abort: bool = True
    points_cost: int = Field(default=0, ge=0)
    priority_cost: int = Field(default=0, ge=0)
    reward_hint: str = Field(default="", max_length=64)
    schedule_hint: str = Field(default="", max_length=64)
    mini_program_link: str | None = Field(default=None, max_length=1000)
    min_vip_level: int = Field(default=0, ge=0, le=2)
    deadline_at: str | None = None
    status: Literal["enabled", "disabled"] = "enabled"
    featured: bool = False
    sort_order: int = 0


class AdminActivityUpdateRequest(BaseModel):
    project_key: str | None = Field(default=None, min_length=1, max_length=128)
    channel: Literal["yyb", "qinglong"] | None = None
    category: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    bind_type: Literal["yyb_qr", "env", "config"] | None = None
    env_name: str | None = Field(default=None, max_length=128)
    endpoint_id: int | None = None
    ql_endpoint_id: int | None = None
    ql_sync_mode: Literal["config", "env", "task"] | None = None
    inject_var_name: str | None = Field(default=None, max_length=128)
    inject_format: Literal["server_lines", "at", "lines", "comma"] | None = None
    inject_server_prefix: str | None = Field(default=None, max_length=128)
    task_env_overrides: str | None = Field(default=None, max_length=2000)
    pre_run_command: str | None = Field(default=None, max_length=2000)
    post_run_command: str | None = Field(default=None, max_length=2000)
    pre_run_fail_abort: bool | None = None
    points_cost: int | None = Field(default=None, ge=0)
    priority_cost: int | None = Field(default=None, ge=0)
    reward_hint: str | None = Field(default=None, max_length=64)
    schedule_hint: str | None = Field(default=None, max_length=64)
    mini_program_link: str | None = Field(default=None, max_length=1000)
    min_vip_level: int | None = Field(default=None, ge=0, le=2)
    deadline_at: str | None = None
    status: Literal["enabled", "disabled"] | None = None
    featured: bool | None = None
    sort_order: int | None = None


class AdminActivityItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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
    inject_var_name: str = ""
    inject_format: Literal["server_lines", "at", "lines", "comma"] = "at"
    inject_server_prefix: str = ""
    task_env_overrides: str | None = None
    pre_run_command: str | None = None
    post_run_command: str | None = None
    pre_run_fail_abort: bool = True
    points_cost: int
    priority_cost: int
    reward_hint: str
    schedule_hint: str
    mini_program_link: str | None = None
    min_vip_level: int
    deadline_at: str | None = None
    status: str
    featured: bool
    sort_order: int
    enrolled_count: int
    created_at: str


class AdminActivityListResponse(BaseModel):
    items: list[AdminActivityItem]
    total: int


class AdminActivityBulkStatusRequest(BaseModel):
    activity_ids: list[int] = Field(..., min_length=1, max_length=200)
    status: Literal["enabled", "disabled"]


class AdminActivityEnrollmentItem(BaseModel):
    id: int
    user_id: int
    user_email: str
    user_nickname: str
    bound_account_id: int | None = None
    bound_account_label: str = ""
    bound_account_labels: list[str] = Field(default_factory=list)
    status: str
    points_cost: int
    priority_cost: int
    priority_weight: int
    created_at: str
    updated_at: str


class AdminActivityEnrollmentsResponse(BaseModel):
    activity_id: int
    activity_name: str
    enrolled_count: int
    items: list[AdminActivityEnrollmentItem]


# ---------------------------------------------------------------------------
# System Settings
# ---------------------------------------------------------------------------


class SystemSettingItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    value: str
    description: str
    updated_at: str


class SystemSettingsResponse(BaseModel):
    items: list[SystemSettingItem]
    economy: dict[str, Any]


class SystemSettingsUpdateRequest(BaseModel):
    settings: dict[str, str | int | float | list[int]]

    @field_validator("settings", mode="before")
    @classmethod
    def reject_bool_values(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        for k, v in raw.items():
            if isinstance(v, bool):
                raise ValueError(f"{k} 不允许传入布尔值")
            if isinstance(v, list) and any(isinstance(item, bool) for item in v):
                raise ValueError(f"{k} 数组中不允许包含布尔值")
        return raw


class SmtpConfigResponse(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = 465
    security: Literal["ssl", "starttls", "none"] = "ssl"
    username: str = ""
    has_password: bool = False
    password_mask: str = ""
    password_degraded: bool = False
    from_email: str = ""
    from_name: str = ""
    source: Literal["db", "env", "none"] = "none"
    effective_configured: bool = False


class SmtpConfigUpdateRequest(BaseModel):
    enabled: bool = False
    host: str = Field(default="", max_length=255)
    port: int = Field(default=465, ge=1, le=65535)
    security: Literal["ssl", "starttls", "none"] = "ssl"
    username: str = Field(default="", max_length=255)
    password: str | None = Field(default=None, max_length=512)
    from_email: str = Field(default="", max_length=255)
    from_name: str = Field(default="", max_length=120)
    clear_fields: list[Literal["password"]] = Field(default_factory=list)


class SmtpTestRequest(BaseModel):
    to_email: NormalizedEmail


class SmtpTestResponse(BaseModel):
    ok: bool = True
    message: str
    source: Literal["db", "env", "none"] = "none"


# ---------------------------------------------------------------------------
# Service Endpoints (masked only — never expose plaintext or *_enc)
# ---------------------------------------------------------------------------


class EndpointCreate(BaseModel):
    kind: Literal["qinglong", "yyb", "daidai"]
    name: str = Field(..., min_length=1, max_length=120)
    base_url: str = Field(..., min_length=1, max_length=512)
    enabled: bool = True
    default_scan_channel: Literal["yyb", "pcmgr", "gameassist"] = "pcmgr"
    note: str = Field(default="", max_length=255)
    sort_order: int = 0
    is_default: bool = False
    client_id: str | None = None
    client_secret: str | None = None
    username: str | None = None
    password: str | None = None
    integration_token: str | None = None


class EndpointUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    enabled: bool | None = None
    default_scan_channel: Literal["yyb", "pcmgr", "gameassist"] | None = None
    note: str | None = Field(default=None, max_length=255)
    sort_order: int | None = None
    is_default: bool | None = None
    client_id: str | None = None
    client_secret: str | None = None
    username: str | None = None
    password: str | None = None
    integration_token: str | None = None
    clear_fields: list[str] = Field(default_factory=list)

    @field_validator("clear_fields")
    @classmethod
    def validate_clear_fields(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in values:
            item = raw.strip()
            if item.endswith("_enc"):
                item = item[:-4]
            if item not in ENDPOINT_SECRET_FIELDS:
                raise ValueError(f"不支持清理字段: {raw}")
            if item not in seen:
                seen.add(item)
                normalized.append(item)
        return normalized


class EndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: Literal["qinglong", "yyb", "daidai"]
    name: str
    base_url: str
    lan_warning: bool
    enabled: bool
    status: Literal["active", "degraded", "standby", "disabled"]
    default_scan_channel: str = "pcmgr"
    note: str = ""
    sort_order: int = 0
    is_default: bool = False
    project_ref_count: int = 0
    bound_account_count: int = 0
    runtime_job_count: int = 0
    scan_settings_supported: bool | None = None
    active_scan_channel: str | None = None
    has_client_id: bool
    client_id_mask: str
    has_client_secret: bool
    client_secret_mask: str
    has_username: bool
    username_mask: str
    has_password: bool
    password_mask: str
    has_integration_token: bool
    integration_token_mask: str
    last_check: str | None = None
    last_message: str
    created_at: str
    updated_at: str


class EndpointListResponse(BaseModel):
    items: list[EndpointOut]
    total: int


class EndpointCheckResponse(BaseModel):
    ok: bool
    endpoint: EndpointOut
    latency_ms: int | None = None
    message: str
    scan_settings_supported: bool | None = None
    active_scan_channel: str | None = None


# ---------------------------------------------------------------------------
# Audit Logs
# ---------------------------------------------------------------------------


class AuditLogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    operator_id: int | None = None
    operator_label: str
    action: str
    target_type: str
    target_id: str
    before_summary: str
    after_summary: str
    request_id: str
    created_at: str


class AuditLogListResponse(BaseModel):
    items: list[AuditLogItem]
    total: int
    page: int
    size: int


# ---------------------------------------------------------------------------
# Admin YYB Bound Account Pool (assign / transfer / unbind / rebind-link)
# ---------------------------------------------------------------------------


class AdminYybAccountItem(BaseModel):
    state: Literal["unbound", "bound", "missing"]
    account_id: int | None = None
    endpoint_id: int
    endpoint_name: str = ""
    endpoint_status: str = "standby"
    external_ref: str
    yyb_id: int | None = None
    nickname: str = ""
    remark: str = ""
    avatar: str = ""
    login_channel: str = "pcmgr"
    upstream_status: str = ""
    owner_user_id: int | None = None
    owner_email: str = ""
    owner_nickname: str = ""
    enrolled_projects_count: int = 0
    local_status: str = ""
    updated_at: str = ""


class AdminYybAccountListResponse(BaseModel):
    items: list[AdminYybAccountItem] = Field(default_factory=list)
    total: int = 0
    counts: dict[str, int] = Field(default_factory=dict)
    upstream_errors: list[str] = Field(default_factory=list)


class AdminAssignYybAccountRequest(BaseModel):
    endpoint_id: int
    external_ref: str = Field(..., min_length=1, max_length=128)
    target_user_id: int
    nickname: str = Field(default="", max_length=120)
    remark: str = Field(default="", max_length=100)
    login_channel: str = Field(default="pcmgr", max_length=32)
    yyb_id: int | None = None
    avatar: str = Field(default="", max_length=500)
    force_slot: bool = False


class AdminTransferYybAccountRequest(BaseModel):
    target_user_id: int
    force_slot: bool = False


class AdminYybAccountActionResponse(BaseModel):
    ok: bool = True
    message: str
    account_id: int | None = None
    cancelled_enrollments: int = 0
    ql_sync_summary: str = ""
