"""Dashboard overview and masked integration status schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.activities import ActivityItem
from app.schemas.auth import UserProfile
from app.schemas.common import AnnouncementItem
from app.schemas.runtime import LogEntry


class IntegrationStatus(BaseModel):
    key: str
    label: str
    status: Literal["active", "degraded", "standby", "disabled"]
    configured: bool
    latency_ms: int | None = None
    detail: str


class DashboardResponse(BaseModel):
    user: UserProfile
    checked_in_today: bool
    streak_days: int
    today_reward: int | None = None
    surprise_checked_in_today: bool = False
    surprise_today_reward: int | None = None
    surprise_pool: list[int] = Field(default_factory=list)
    daily_base_reward: int
    slot_used: int
    slot_effective: int
    over_limit: bool
    active_jobs: int
    total_jobs: int
    enrolled_activities: int
    runtime_state: str
    arch: str
    scheduler_status: str
    featured_activities: list[ActivityItem]
    integrations: list[IntegrationStatus]
    announcements: list[AnnouncementItem]
    announcement_title: str | None = None
    announcement_content: str | None = None
    recent_logs: list[LogEntry] = Field(default_factory=list)
