"""Admin API router aggregator (all routes enforce require_admin)."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.admin import (
    access,
    accounts,
    activities,
    audit,
    backups,
    cards,
    endpoints,
    products,
    runtime,
    settings,
    users,
)
from app.deps import require_admin_async

router = APIRouter(
    prefix="/admin",
    dependencies=[Depends(require_admin_async)],
)

router.include_router(users.router)
router.include_router(accounts.router)
router.include_router(access.router)
router.include_router(cards.router)
router.include_router(products.router)
router.include_router(activities.router)
router.include_router(settings.router)
router.include_router(endpoints.router)
router.include_router(runtime.router)
router.include_router(audit.router)
router.include_router(backups.router)
