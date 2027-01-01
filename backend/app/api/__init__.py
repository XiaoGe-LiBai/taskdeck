"""FastAPI router aggregator for TaskDeck v2."""
from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    activities,
    admin,
    auth,
    checkin,
    dashboard,
    health,
    me,
    notifications,
    payments,
    points,
    public_rebind,
    sse,
)
from app.api.admin import runtime as admin_runtime

api_router = APIRouter()

api_router.include_router(health.router)
api_router.include_router(sse.router)
api_router.include_router(auth.router)
api_router.include_router(dashboard.router)
api_router.include_router(checkin.router)
api_router.include_router(checkin.calendar_alias_router)
api_router.include_router(points.router)
api_router.include_router(points.products_alias_router)
api_router.include_router(activities.router)
api_router.include_router(me.router)
api_router.include_router(public_rebind.router)
api_router.include_router(notifications.router)
api_router.include_router(payments.router)
api_router.include_router(admin_runtime.events_router)
api_router.include_router(admin.router)
