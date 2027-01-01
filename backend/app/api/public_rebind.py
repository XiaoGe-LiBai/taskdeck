"""Public login-free TaskDeck-proxied QR rebind endpoints (/api/public/rebind/{token})."""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Literal

from fastapi import APIRouter, Request, Response
from sqlalchemy import select, update
from starlette.concurrency import run_in_threadpool

from app.core import db as core_db
from app.core.crypto import hash_rebind_token
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.core.errors import AppError
from app.core.redact import mask_external_ref
from app.models import AccountRebindLink, SystemSetting, User, UserBoundAccount
from app.schemas.me import (
    PublicRebindInfoResponse,
    PublicRebindStartRequest,
    PublicRebindStartResponse,
    PublicRebindStatusResponse,
)
from app.services import qrcode_svc
from app.services.vip import parse_utc_iso

router = APIRouter(prefix="/public/rebind", tags=["public-rebind"])

_rl_lock = threading.Lock()
_rl_buckets: dict[str, deque[float]] = {}


def _check_rate_limit(key: str, *, limit: int, window_seconds: int = 60) -> None:
    now = time.monotonic()
    cutoff = now - window_seconds
    with _rl_lock:
        bucket = _rl_buckets.get(key)
        if bucket is None:
            bucket = deque()
            _rl_buckets[key] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            raise AppError(429, "RATE_LIMITED", "请求过于频繁，请稍后再试")
        bucket.append(now)


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if xff:
        return xff
    return request.client.host if request.client else "unknown"


def _compute_link_status(link: AccountRebindLink) -> Literal["active", "used", "expired", "revoked"]:
    if link.revoked_at:
        return "revoked"
    if link.used_at:
        return "used"
    exp = parse_utc_iso(link.expires_at)
    if exp is not None and exp <= utc_now():
        return "expired"
    return "active"


def _extract_login_channel(acct: UserBoundAccount) -> str:
    try:
        meta = json.loads(acct.meta_json or "{}")
        if isinstance(meta, dict):
            ch = str(meta.get("login_channel") or "").strip().lower()
            if ch in ("pcmgr", "yyb", "gameassist"):
                return ch
    except ValueError:
        pass
    return "pcmgr"


def _load_public_rebind_info_sync(token: str) -> PublicRebindInfoResponse:
    tok_hash = hash_rebind_token(token)
    with core_db.SessionLocal() as db:
        link = db.scalar(
            select(AccountRebindLink).where(AccountRebindLink.token_hash == tok_hash)
        )
        if link is None:
            raise AppError(404, "REBIND_LINK_NOT_FOUND", "更新链接无效或不存在")

        acct = db.get(UserBoundAccount, link.bound_account_id)
        if acct is None:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "关联的托管账号已解绑")

        site_row = db.get(SystemSetting, "site_name")
        site_name = (site_row.value or "").strip() if site_row else ""
        if not site_name:
            site_name = "托管鸭 · TaskDeck"

        return PublicRebindInfoResponse(
            ok=True,
            status=_compute_link_status(link),
            nickname=acct.nickname or "应用宝账号",
            masked_ref=mask_external_ref(acct.external_ref),
            login_channel=_extract_login_channel(acct),
            expires_at=link.expires_at,
            site_name=site_name,
        )


def _load_active_link_for_start_sync(token: str) -> tuple[int, User, int, int]:
    tok_hash = hash_rebind_token(token)
    with core_db.SessionLocal() as db:
        link = db.scalar(
            select(AccountRebindLink).where(AccountRebindLink.token_hash == tok_hash)
        )
        if link is None:
            raise AppError(404, "REBIND_LINK_NOT_FOUND", "更新链接无效或不存在")

        status = _compute_link_status(link)
        if status == "used":
            raise AppError(410, "REBIND_LINK_USED", "该更新链接已完成扫码更新，如需再次更新请重新生成")
        if status == "revoked":
            raise AppError(410, "REBIND_LINK_REVOKED", "该更新链接已被新链接替代，请使用最新链接")
        if status == "expired":
            raise AppError(410, "REBIND_LINK_EXPIRED", "该更新链接已过期，请联系账号持有人重新生成")

        acct = db.get(UserBoundAccount, link.bound_account_id)
        if acct is None:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "关联的托管账号已解绑")

        owner = db.get(User, link.user_id)
        if owner is None:
            raise AppError(404, "USER_NOT_FOUND", "账号持有人不存在")
        db.expunge(owner)
        return link.id, owner, acct.endpoint_id, acct.id


def _bind_qr_session_to_link_sync(link_id: int, session_id: str) -> None:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        db.execute(
            update(AccountRebindLink)
            .where(AccountRebindLink.id == link_id)
            .values(qr_session_id=session_id)
        )


def _verify_link_session_sync(
    token: str,
    session_id: str,
    *,
    allow_used: bool = False,
) -> tuple[int, int, Literal["active", "used", "expired", "revoked"], str, str]:
    tok_hash = hash_rebind_token(token)
    with core_db.SessionLocal() as db:
        link = db.scalar(
            select(AccountRebindLink).where(AccountRebindLink.token_hash == tok_hash)
        )
        if link is None:
            raise AppError(404, "REBIND_LINK_NOT_FOUND", "更新链接无效或不存在")
        if not link.qr_session_id or link.qr_session_id != session_id:
            raise AppError(403, "REBIND_SESSION_MISMATCH", "扫码会话与当前更新链接不匹配")

        status = _compute_link_status(link)
        acct = db.get(UserBoundAccount, link.bound_account_id)
        nickname = acct.nickname if acct else ""
        masked_ref = mask_external_ref(acct.external_ref) if acct else ""

        if status == "used" and not allow_used:
            raise AppError(410, "REBIND_LINK_USED", "该更新链接已使用")
        if status == "revoked":
            raise AppError(410, "REBIND_LINK_REVOKED", "该更新链接已失效")
        if status == "expired":
            raise AppError(410, "REBIND_LINK_EXPIRED", "该更新链接已过期")

        return link.id, link.user_id, status, nickname, masked_ref


def _mark_link_used_sync(link_id: int) -> None:
    now_ts = utc_iso()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        db.execute(
            update(AccountRebindLink)
            .where(
                AccountRebindLink.id == link_id,
                AccountRebindLink.used_at.is_(None),
            )
            .values(used_at=now_ts)
        )


@router.get(
    "/{token}",
    response_model=PublicRebindInfoResponse,
    operation_id="getPublicRebindInfo",
)
async def get_public_rebind_info(
    token: str,
    request: Request,
) -> PublicRebindInfoResponse:
    _check_rate_limit(f"rebind:info:{_client_ip(request)}", limit=60, window_seconds=60)
    return await run_in_threadpool(_load_public_rebind_info_sync, token)


@router.post(
    "/{token}/start",
    response_model=PublicRebindStartResponse,
    operation_id="startPublicRebindQr",
)
async def start_public_rebind_qr(
    token: str,
    payload: PublicRebindStartRequest,
    request: Request,
) -> PublicRebindStartResponse:
    _check_rate_limit(f"rebind:start:{_client_ip(request)}", limit=15, window_seconds=60)
    link_id, owner, ep_id, acct_id = await run_in_threadpool(
        _load_active_link_for_start_sync, token
    )
    http_client = getattr(request.app.state, "http_client", None)
    qr = await qrcode_svc.start_qr_session(
        owner,
        endpoint_id=ep_id,
        rebind_account_id=acct_id,
        scan_channel=payload.scan_channel,
        http_client=http_client,
    )
    await run_in_threadpool(_bind_qr_session_to_link_sync, link_id, qr.session_id)
    return PublicRebindStartResponse(
        ok=True,
        session_id=qr.session_id,
        status=qr.status,
        scan_channel=qr.scan_channel,
        effective_channel=qr.effective_channel,
        channel_forwarded=qr.channel_forwarded,
        channel_message=qr.channel_message,
        qr_image_url=f"/api/public/rebind/{token}/qr-image/{qr.session_id}",
        expires_at=qr.expires_at,
        expires_in_seconds=qr.expires_in_seconds,
    )


@router.get(
    "/{token}/qr-image/{session_id}",
    operation_id="getPublicRebindQrImage",
)
async def get_public_rebind_qr_image(
    token: str,
    session_id: str,
    request: Request,
) -> Response:
    _check_rate_limit(f"rebind:img:{_client_ip(request)}", limit=60, window_seconds=60)
    _, owner_id, _, _, _ = await run_in_threadpool(
        _verify_link_session_sync, token, session_id, allow_used=False
    )
    http_client = getattr(request.app.state, "http_client", None)
    img_bytes, content_type = await qrcode_svc.get_qr_image(
        session_id,
        owner_id,
        http_client=http_client,
    )
    return Response(
        content=img_bytes,
        media_type=content_type or "image/png",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@router.get(
    "/{token}/status/{session_id}",
    response_model=PublicRebindStatusResponse,
    operation_id="getPublicRebindQrStatus",
)
async def get_public_rebind_qr_status(
    token: str,
    session_id: str,
    request: Request,
) -> PublicRebindStatusResponse:
    _check_rate_limit(f"rebind:poll:{_client_ip(request)}", limit=90, window_seconds=60)
    link_id, owner_id, link_status, nickname, masked_ref = await run_in_threadpool(
        _verify_link_session_sync, token, session_id, allow_used=True
    )
    if link_status == "used":
        return PublicRebindStatusResponse(
            ok=True,
            session_id=session_id,
            status="confirmed",
            nickname=nickname,
            masked_ref=masked_ref,
            error_message="",
            expires_at="",
            link_used=True,
        )

    http_client = getattr(request.app.state, "http_client", None)
    qr = await qrcode_svc.poll_qr_status(
        session_id,
        owner_id,
        http_client=http_client,
    )
    link_used = False
    if qr.status == "confirmed":
        await run_in_threadpool(_mark_link_used_sync, link_id)
        link_used = True

    return PublicRebindStatusResponse(
        ok=True,
        session_id=qr.session_id,
        status=qr.status,
        nickname=qr.nickname or nickname,
        masked_ref=mask_external_ref(qr.external_ref) if qr.external_ref else masked_ref,
        error_message=qr.error_message,
        expires_at=qr.expires_at,
        link_used=link_used,
    )
