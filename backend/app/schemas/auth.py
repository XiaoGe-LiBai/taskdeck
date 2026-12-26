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
    password: str = Field(..., min_length=6, max_length=128)
    nickname: str = Field(default="", max_length=60)
    invite_code: str | None = Field(default=None, max_length=64)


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
    created_at: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserProfile


class SseTicketResponse(BaseModel):
    ticket: str
    expires_in: int = 30
