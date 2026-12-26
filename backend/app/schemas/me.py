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
    channel: Literal["yyb", "qinglong"]
    external_ref: str
    nickname: str
    status: Literal["active", "expired", "disabled"]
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
