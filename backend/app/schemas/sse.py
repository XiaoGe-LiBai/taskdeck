"""SSE event payload Pydantic v2 schemas (exported into OpenAPI for frontend sseTypes sync)."""
from __future__ import annotations

from typing import Literal, Union

from pydantic import BaseModel


class SseLogEvent(BaseModel):
    id: int
    job_id: int | None = None
    job_key: str
    level: str
    channel: str
    message: str
    created_at: str


class SseTaskRunEvent(BaseModel):
    run_id: int | None = None
    job_id: int
    job_key: str
    status: Literal["running", "success", "failed", "skipped", "active", "standby"]
    trigger_type: str
    started_at: str
    finished_at: str | None = None
    duration_ms: int | None = None
    summary: str | None = None
    error_summary: str | None = None


class SseQrStatusEvent(BaseModel):
    session_id: str
    status: Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]
    external_ref: str | None = None
    nickname: str | None = None
    error_message: str | None = None
    expires_at: str


class SseNotificationEvent(BaseModel):
    level: Literal["info", "success", "warning", "error"]
    title: str
    message: str
    created_at: str


SseEventPayload = Union[
    SseLogEvent,
    SseTaskRunEvent,
    SseQrStatusEvent,
    SseNotificationEvent,
]
