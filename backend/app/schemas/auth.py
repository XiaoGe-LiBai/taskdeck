"""Authentication and user profile schemas (no global QR login)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import NormalizedEmail


class LoginRequest(BaseModel):
    email: NormalizedEmail
    password: str = Field(..., min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    email: NormalizedEmail
    password: str = Field(..., min_length=8, max_length=128)
    verification_code: str = Field(..., min_length=6, max_length=6)
    nickname: str = Field(default="", max_length=60)
    invite_code: str | None = Field(default=None, max_length=64)


class SendEmailOtpRequest(BaseModel):
    email: NormalizedEmail
    purpose: Literal["register", "reset_password"] = "register"
    invite_code: str | None = Field(default=None, max_length=64)


class ResetPasswordRequest(BaseModel):
    email: NormalizedEmail
    verification_code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8, max_length=128)


class SendEmailOtpResponse(BaseModel):
    ok: bool = True
    message: str
    cooldown_seconds: int = 60
    expires_in_seconds: int = 300
    delivery_mode: Literal["smtp", "dev_fallback"] = "smtp"
    dev_code: str | None = None


class PublicAuthConfigResponse(BaseModel):
    invite_code_required: bool = False
    email_domain_mode: Literal["all", "whitelist", "blacklist"] = "all"
    smtp_configured: bool = False
    email_otp_enabled: bool = True
    password_min_length: int = 8
    site_name: str = "托管鸭"
    register_bonus_enabled: bool = False
    register_bonus_points: int = 0


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=2048)


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    nickname: str
    role: Literal["user", "admin"]
    status: Literal["normal", "banned"]
    points_balance: int
    points_spent: int
    slot_total: int
    slot_used: int
    slot_effective: int
    over_limit: bool
    vip_level: int
    vip_level_name: str
    vip_code: str
    vip_expire: str | None = None
    signin_mult: float
    pay_bps: int
    invite_code: str | None = None
    member_no: str
    last_login_at: str | None = None
    must_change_password: bool = False
    created_at: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserProfile


class SseTicketResponse(BaseModel):
    ticket: str
    expires_in: int = 30
