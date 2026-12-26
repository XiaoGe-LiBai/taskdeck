"""Runtime job, task run, and log schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class JobItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_key: str
    name: str
    channel: str
    endpoint_id: int | None = None
    cron_expr: str
    enabled: bool
    status: str
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_duration_ms: int
    last_summary: str
    success_count: int
    fail_count: int


class JobListResponse(BaseModel):
    items: list[JobItem]
    active_count: int
    scheduler_status: str


class TaskRunItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: int | None = None
    job_key: str
    endpoint_id: int | None = None
    trigger_type: Literal["schedule", "manual", "system"]
    triggered_by: str
    started_at: str
    finished_at: str | None = None
    duration_ms: int
    status: Literal["running", "success", "failed", "skipped"]
    error_summary: str
    output_excerpt: str


class TaskRunListResponse(BaseModel):
    items: list[TaskRunItem]
    total: int
    page: int
    size: int


class TaskTriggerResponse(BaseModel):
    ok: bool = True
    job: JobItem
    run: TaskRunItem | None = None
    message: str


class RuntimeJobToggleRequest(BaseModel):
    enabled: bool | None = None


class LogEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: int | None = None
    job_key: str
    level: str
    channel: str
    message: str
    created_at: str


class LogListResponse(BaseModel):
    items: list[LogEntry]
    total: int
