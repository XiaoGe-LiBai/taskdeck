"""Shared Pydantic v2 schemas and email normalization helpers."""
from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, WithJsonSchema

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def validate_and_normalize_email(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("邮箱格式不正确")
    cleaned = raw.strip().lower()
    if not cleaned or len(cleaned) > 255:
        raise ValueError("邮箱格式不正确")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in cleaned):
        raise ValueError("邮箱格式不正确")
    if not _EMAIL_RE.fullmatch(cleaned):
        raise ValueError("邮箱格式不正确")
    return cleaned


NormalizedEmail = Annotated[
    str,
    AfterValidator(validate_and_normalize_email),
    WithJsonSchema({"type": "string", "format": "email"}),
]


class HealthResponse(BaseModel):
    status: str
    runtime: str
    version: str
    arch: str
    database: str
    scheduler: str
    server_time: str


class SiteInfoResponse(BaseModel):
    site_name: str
    tagline: str
    version: str
    arch: str
    integrations: dict[str, str]


class ActionMessageResponse(BaseModel):
    ok: bool = True
    message: str


class AnnouncementItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    content: str
    published_at: str
