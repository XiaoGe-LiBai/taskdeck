"""YYB in-activity QR binding lifecycle, atomic slot/account persistence, and QR PNG helpers."""
from __future__ import annotations

import asyncio
import io
import json
import secrets
import weakref
from datetime import timedelta
from typing import Any, Literal

import httpx
import qrcode
from qrcode.image.pil import PilImage
from sqlalchemy import and_, case, select
from starlette.concurrency import run_in_threadpool

from app.core.db import atomic_write_tx, run_in_db, utc_iso, utc_now
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.models import (
    Project,
    ProjectEnrollment,
    QrSession,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.schemas.activities import YybProxyConfig, YybQrStartResponse, YybQrStatusResponse
from app.schemas.sse import SseQrStatusEvent
from app.services import yyb_async
from app.services.events import event_bus
from app.services.ledger import allocate_slot_atomic
from app.services.vip import effective_slots, parse_utc_iso
from app.services.yyb_async import YybError

QrStatus = Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]

_qr_poll_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def qr_topic(session_id: str) -> str:
    """Single source of truth for YYB QR SSE topic names."""
    return f"yyb_qr:{session_id}"


def _get_qr_lock(session_id: str) -> asyncio.Lock:
    lock = _qr_poll_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _qr_poll_locks[session_id] = lock
    return lock


def new_session_id() -> str:
    return f"qr_{secrets.token_urlsafe(18)}"


def expiry_iso(ttl_seconds: int = 180) -> str:
    return utc_iso(utc_now() + timedelta(seconds=ttl_seconds))


def is_expired(expires_at: str) -> bool:
    dt = parse_utc_iso(expires_at)
    return bool(dt is not None and dt <= utc_now())


def render_qr_png(content: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(content)
    qr.make(fit=True)
    img: PilImage = qr.make_image(fill_color="#18181B", back_color="#FFFFFF")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _emit_qr_event(
    *,
    session_id: str,
    status: QrStatus,
    expires_at: str,
    external_ref: str | None = None,
    nickname: str | None = None,
    error_message: str | None = None,
) -> None:
    payload = SseQrStatusEvent(
        session_id=session_id,
        status=status,
        external_ref=external_ref,
        nickname=nickname,
        error_message=error_message or None,
        expires_at=expires_at,
    )
    event_bus.publish_nowait(qr_topic(session_id), "qr_status", payload.model_dump())


def _map_yyb_error(exc: YybError) -> AppError:
    if exc.code == "ENDPOINT_STANDBY":
        return AppError(503, "YYB_ENDPOINT_STANDBY", exc.message)
    if exc.code == "ENDPOINT_DISABLED":
        return AppError(503, "YYB_ENDPOINT_DISABLED", exc.message)
    if exc.code == "ENDPOINT_DEGRADED":
        return AppError(503, "YYB_ENDPOINT_DEGRADED", exc.message)
    if exc.code == "YYB_CONNECT_ERROR":
        return AppError(503, "YYB_UPSTREAM_ERROR", exc.message)
    return AppError(exc.status_code or 502, "YYB_UPSTREAM_ERROR", exc.message)


def _sanitize_proxy(proxy: YybProxyConfig | None, *, is_admin: bool) -> dict[str, Any]:
    body: dict[str, Any] = {"product": "appstore"}
    if proxy is None:
        return body
    body["mode"] = proxy.mode
    if proxy.proxy_type.strip():
        body["proxy_type"] = proxy.proxy_type.strip()
    if proxy.static_proxy.strip():
        body["static_proxy"] = proxy.static_proxy.strip()
    if proxy.provider_profile_id is not None:
        body["provider_profile_id"] = proxy.provider_profile_id
    if proxy.region_code.strip():
        body["region_code"] = proxy.region_code.strip()
    if proxy.region_province.strip():
        body["region_province"] = proxy.region_province.strip()
    if proxy.region_city.strip():
        body["region_city"] = proxy.region_city.strip()
    if proxy.refresh_ahead_minutes:
        body["refresh_ahead_minutes"] = int(proxy.refresh_ahead_minutes)
    # Non-admin users cannot supply arbitrary proxy api_url (prevents SSRF via upstream).
    if is_admin and proxy.api_url.strip():
        ssrf_res = validate_endpoint_url(proxy.api_url.strip(), resolve_dns=True)
        body["api_url"] = ssrf_res.normalized_url
    return body


def _normalize_upstream_status(raw_status: Any) -> QrStatus | Literal["authorized"]:
    val = str(raw_status or "").strip().lower()
    if val in ("waiting", "pending", "init", "created"):
        return "waiting"
    if val in ("scanned", "scanning"):
        return "scanned"
    if val == "authorized":
        return "authorized"
    if val in ("confirmed", "success", "done"):
        return "confirmed"
    if val in ("expired", "timeout"):
        return "expired"
    if val in ("cancelled", "canceled"):
        return "cancelled"
    return "failed"


async def start_qr_session(
    user: User,
    *,
    endpoint_id: int | None = None,
    project_id: int | None = None,
    proxy: YybProxyConfig | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> YybQrStartResponse:
    proxy_body = await run_in_threadpool(
        _sanitize_proxy,
        proxy,
        is_admin=(user.role == "admin"),
    )

    def _preflight(db) -> int:
        db_user = db.get(User, user.id)
        if db_user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")

        eff_slots = effective_slots(db_user, db=db)
        slot_used = max(0, int(db_user.slot_used or 0))
        if slot_used >= eff_slots:
            raise AppError(
                403,
                "SLOT_LIMIT_EXCEEDED",
                "可用托管车位不足，请解绑多余账号或扩容车位",
            )

        proj: Project | None = None
        if project_id is not None:
            proj = db.get(Project, project_id)
            if proj is None or proj.status != "enabled":
                raise AppError(404, "ACTIVITY_NOT_FOUND", "活动不存在或已下线")

        ep: ServiceEndpoint | None = None
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None or ep.kind != "yyb":
                raise AppError(404, "ENDPOINT_NOT_FOUND", "指定的应用宝端点不存在")
        elif proj is not None and proj.endpoint_id is not None:
            ep = db.get(ServiceEndpoint, proj.endpoint_id)
            if ep is not None and ep.kind != "yyb":
                ep = None
        else:
            ep = db.scalar(
                select(ServiceEndpoint)
                .where(ServiceEndpoint.kind == "yyb")
                .order_by(
                    case(
                        (
                            and_(
                                ServiceEndpoint.enabled.is_(True),
                                ServiceEndpoint.status == "active",
                            ),
                            0,
                        ),
                        (ServiceEndpoint.enabled.is_(True), 1),
                        else_=2,
                    ),
                    ServiceEndpoint.id.asc(),
                )
            )

        if ep is None or not (ep.base_url or "").strip():
            raise AppError(
                503,
                "YYB_ENDPOINT_STANDBY",
                "应用宝服务当前处于待命状态（STANDBY），请管理员配置端点后重试",
            )
        if not ep.enabled or ep.status == "disabled":
            raise AppError(503, "YYB_ENDPOINT_DISABLED", "应用宝服务端点已停用")
        if ep.status == "degraded":
            raise AppError(
                503,
                "YYB_ENDPOINT_DEGRADED",
                ep.last_message or "应用宝服务端点状态异常（DEGRADED），请联系管理员检查连接",
            )
        return ep.id

    resolved_ep_id = await run_in_db(_preflight)

    try:
        upstream = await yyb_async.create_qr(resolved_ep_id, proxy_body, client=http_client)
    except YybError as exc:
        raise _map_yyb_error(exc) from exc

    upstream_sid = str(upstream.get("session_id") or upstream.get("id") or "").strip()
    if not upstream_sid:
        raise AppError(502, "YYB_QR_CREATE_FAILED", "应用宝未返回有效扫码会话 ID")

    try:
        ttl = max(30, min(600, int(upstream.get("expires_in") or 180)))
    except (TypeError, ValueError):
        ttl = 180
    exp_iso = expiry_iso(ttl)
    sid = new_session_id()

    def _save_session(db) -> None:
        now_ts = utc_iso()
        with atomic_write_tx(db):
            db.add(
                QrSession(
                    id=sid,
                    user_id=user.id,
                    endpoint_id=resolved_ep_id,
                    project_id=project_id,
                    upstream_session_id=upstream_sid,
                    status="waiting",
                    expires_at=exp_iso,
                    created_at=now_ts,
                    updated_at=now_ts,
                )
            )

    await run_in_db(_save_session)
    _emit_qr_event(session_id=sid, status="waiting", expires_at=exp_iso)

    return YybQrStartResponse(
        session_id=sid,
        endpoint_id=resolved_ep_id,
        project_id=project_id,
        status="waiting",
        qr_image_url=f"/api/activities/yyb-qr/{sid}/image",
        events_url=f"/api/activities/yyb-qr/{sid}/events",
        expires_at=exp_iso,
        expires_in_seconds=ttl,
    )


async def get_qr_image(
    session_id: str,
    user_id: int,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str]:
    def _load(db) -> tuple[int, str]:
        sess = db.get(QrSession, session_id)
        if sess is None:
            raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
        if sess.user_id != user_id:
            raise AppError(403, "QR_SESSION_FORBIDDEN", "无权访问该扫码会话")
        if sess.status in ("confirmed", "expired", "cancelled", "failed") or is_expired(
            sess.expires_at
        ):
            raise AppError(410, "QR_SESSION_CLOSED", "扫码会话已失效，请重新生成二维码")
        return sess.endpoint_id, sess.upstream_session_id

    ep_id, upstream_sid = await run_in_db(_load)
    try:
        return await yyb_async.fetch_qr_image(ep_id, upstream_sid, client=http_client)
    except YybError as exc:
        raise _map_yyb_error(exc) from exc


def _lookup_bound_account_id(
    db,
    *,
    user_id: int,
    endpoint_id: int,
    external_ref: str | None,
) -> int | None:
    if not external_ref:
        return None
    return db.scalar(
        select(UserBoundAccount.id).where(
            UserBoundAccount.user_id == user_id,
            UserBoundAccount.endpoint_id == endpoint_id,
            UserBoundAccount.channel == "yyb",
            UserBoundAccount.external_ref == external_ref,
        )
    )


async def get_qr_snapshot(session_id: str, user_id: int) -> YybQrStatusResponse:
    def _read(db) -> YybQrStatusResponse:
        sess = db.get(QrSession, session_id)
        if sess is None:
            raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
        if sess.user_id != user_id:
            raise AppError(403, "QR_SESSION_FORBIDDEN", "无权访问该扫码会话")
        bound_id = (
            _lookup_bound_account_id(
                db,
                user_id=user_id,
                endpoint_id=sess.endpoint_id,
                external_ref=sess.external_ref,
            )
            if sess.status == "confirmed"
            else None
        )
        return YybQrStatusResponse(
            session_id=sess.id,
            status=sess.status,  # type: ignore[arg-type]
            external_ref=sess.external_ref,
            nickname=sess.nickname,
            bound_account_id=bound_id,
            error_message=sess.error_message or "",
            expires_at=sess.expires_at,
        )

    return await run_in_db(_read)


async def poll_qr_status(
    session_id: str,
    user_id: int,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> YybQrStatusResponse:
    lock = _get_qr_lock(session_id)
    async with lock:
        def _load_state(db) -> tuple[YybQrStatusResponse | None, int, str, str, str, bool]:
            sess = db.get(QrSession, session_id)
            if sess is None:
                raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
            if sess.user_id != user_id:
                raise AppError(403, "QR_SESSION_FORBIDDEN", "无权访问该扫码会话")

            if sess.status in ("confirmed", "expired", "cancelled", "failed"):
                bound_id = (
                    _lookup_bound_account_id(
                        db,
                        user_id=user_id,
                        endpoint_id=sess.endpoint_id,
                        external_ref=sess.external_ref,
                    )
                    if sess.status == "confirmed"
                    else None
                )
                return (
                    YybQrStatusResponse(
                        session_id=sess.id,
                        status=sess.status,  # type: ignore[arg-type]
                        external_ref=sess.external_ref,
                        nickname=sess.nickname,
                        bound_account_id=bound_id,
                        error_message=sess.error_message or "",
                        expires_at=sess.expires_at,
                    ),
                    sess.endpoint_id,
                    sess.upstream_session_id,
                    sess.status,
                    sess.expires_at,
                    False,
                )

            if is_expired(sess.expires_at):
                with atomic_write_tx(db):
                    sess.status = "expired"
                    sess.updated_at = utc_iso()
                return (
                    YybQrStatusResponse(
                        session_id=sess.id,
                        status="expired",
                        external_ref=sess.external_ref,
                        nickname=sess.nickname,
                        bound_account_id=None,
                        error_message=sess.error_message or "",
                        expires_at=sess.expires_at,
                    ),
                    sess.endpoint_id,
                    sess.upstream_session_id,
                    "expired",
                    sess.expires_at,
                    True,
                )

            return (
                None,
                sess.endpoint_id,
                sess.upstream_session_id,
                sess.status,
                sess.expires_at,
                False,
            )

        ready, ep_id, upstream_sid, prev_status, exp_iso, newly_expired = await run_in_db(
            _load_state
        )
        if newly_expired:
            _emit_qr_event(session_id=session_id, status="expired", expires_at=exp_iso)
        if ready is not None:
            return ready

        try:
            poll_res = await yyb_async.poll_qr(ep_id, upstream_sid, client=http_client)
        except YybError as exc:
            raise _map_yyb_error(exc) from exc

        mapped = _normalize_upstream_status(poll_res.get("status"))
        if mapped in ("authorized", "confirmed"):
            if mapped == "authorized":
                try:
                    acc = await yyb_async.confirm_qr(ep_id, upstream_sid, client=http_client)
                except YybError as exc:
                    raise _map_yyb_error(exc) from exc
            else:
                raw_acc = poll_res.get("account")
                acc = dict(raw_acc) if isinstance(raw_acc, dict) else dict(poll_res)

            try:
                external_ref = yyb_async.extract_account_ref(acc)
            except YybError as exc:
                err_msg = exc.message

                def _mark_invalid_acc(db) -> None:
                    with atomic_write_tx(db):
                        s = db.get(QrSession, session_id)
                        if s is not None and s.status not in (
                            "confirmed",
                            "cancelled",
                            "expired",
                            "failed",
                        ):
                            s.status = "failed"
                            s.error_message = err_msg
                            s.updated_at = utc_iso()

                await run_in_db(_mark_invalid_acc)
                _emit_qr_event(
                    session_id=session_id,
                    status="failed",
                    expires_at=exp_iso,
                    error_message=err_msg,
                )
                raise _map_yyb_error(exc) from exc

            nickname = str(
                acc.get("remark")
                or acc.get("alias")
                or acc.get("nickname")
                or f"YYB-{external_ref}"
            ).strip()[:120]
            meta_json = json.dumps(
                {
                    k: acc.get(k)
                    for k in ("id", "uin", "openid", "nickname", "remark", "alias")
                    if acc.get(k) is not None
                },
                ensure_ascii=False,
            )

            def _commit_confirm(db) -> tuple[str, YybQrStatusResponse | None, bool, str]:
                with atomic_write_tx(db):
                    sess = db.get(QrSession, session_id)
                    if sess is None:
                        raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
                    if sess.status == "confirmed":
                        existing_id = _lookup_bound_account_id(
                            db,
                            user_id=user_id,
                            endpoint_id=sess.endpoint_id,
                            external_ref=sess.external_ref,
                        )
                        return (
                            "ok",
                            YybQrStatusResponse(
                                session_id=sess.id,
                                status="confirmed",
                                external_ref=sess.external_ref,
                                nickname=sess.nickname,
                                bound_account_id=existing_id,
                                error_message="",
                                expires_at=sess.expires_at,
                            ),
                            False,
                            "",
                        )
                    if sess.status in ("cancelled", "expired", "failed"):
                        return (
                            "terminal",
                            YybQrStatusResponse(
                                session_id=sess.id,
                                status=sess.status,  # type: ignore[arg-type]
                                external_ref=sess.external_ref,
                                nickname=sess.nickname,
                                bound_account_id=None,
                                error_message=sess.error_message or "",
                                expires_at=sess.expires_at,
                            ),
                            False,
                            "",
                        )
                    if is_expired(sess.expires_at):
                        sess.status = "expired"
                        sess.updated_at = utc_iso()
                        return (
                            "terminal",
                            YybQrStatusResponse(
                                session_id=sess.id,
                                status="expired",
                                external_ref=sess.external_ref,
                                nickname=sess.nickname,
                                bound_account_id=None,
                                error_message=sess.error_message or "",
                                expires_at=sess.expires_at,
                            ),
                            True,
                            "",
                        )

                    now_ts = utc_iso()
                    existing_acct = db.scalar(
                        select(UserBoundAccount).where(
                            UserBoundAccount.channel == "yyb",
                            UserBoundAccount.endpoint_id == ep_id,
                            UserBoundAccount.external_ref == external_ref,
                        )
                    )
                    if existing_acct is not None:
                        if existing_acct.user_id != user_id:
                            err_msg = "该应用宝账号已被其他用户绑定"
                            sess.status = "failed"
                            sess.error_message = err_msg
                            sess.updated_at = now_ts
                            return "conflict", None, False, err_msg
                        existing_acct.nickname = nickname
                        existing_acct.status = "active"
                        existing_acct.meta_json = meta_json
                        existing_acct.updated_at = now_ts
                        bound_id = existing_acct.id
                    else:
                        db_user = db.get(User, user_id)
                        if db_user is None:
                            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
                        eff_slots = effective_slots(db_user, db=db)
                        try:
                            allocate_slot_atomic(db, user_id, eff_slots)
                        except AppError as slot_exc:
                            sess.status = "failed"
                            sess.error_message = slot_exc.message
                            sess.updated_at = now_ts
                            return "slot_limit", None, False, slot_exc.message

                        acct = UserBoundAccount(
                            user_id=user_id,
                            endpoint_id=ep_id,
                            channel="yyb",
                            external_ref=external_ref,
                            nickname=nickname,
                            status="active",
                            meta_json=meta_json,
                            created_at=now_ts,
                            updated_at=now_ts,
                        )
                        db.add(acct)
                        db.flush()
                        bound_id = acct.id

                    if sess.project_id is not None:
                        enrollment = db.scalar(
                            select(ProjectEnrollment).where(
                                ProjectEnrollment.user_id == user_id,
                                ProjectEnrollment.project_id == sess.project_id,
                                ProjectEnrollment.status == "enrolled",
                                ProjectEnrollment.bound_account_id.is_(None),
                            )
                        )
                        if enrollment is not None:
                            enrollment.bound_account_id = bound_id
                            enrollment.updated_at = now_ts

                    sess.status = "confirmed"
                    sess.external_ref = external_ref
                    sess.nickname = nickname
                    sess.error_message = ""
                    sess.updated_at = now_ts
                    return (
                        "ok",
                        YybQrStatusResponse(
                            session_id=sess.id,
                            status="confirmed",
                            external_ref=external_ref,
                            nickname=nickname,
                            bound_account_id=bound_id,
                            error_message="",
                            expires_at=sess.expires_at,
                        ),
                        True,
                        "",
                    )

            outcome, commit_resp, state_changed, err_msg = await run_in_db(_commit_confirm)
            if outcome == "conflict":
                _emit_qr_event(
                    session_id=session_id,
                    status="failed",
                    expires_at=exp_iso,
                    error_message=err_msg,
                )
                raise AppError(409, "ACCOUNT_ALREADY_BOUND", err_msg)
            if outcome == "slot_limit":
                _emit_qr_event(
                    session_id=session_id,
                    status="failed",
                    expires_at=exp_iso,
                    error_message=err_msg,
                )
                raise AppError(403, "SLOT_LIMIT_EXCEEDED", err_msg)
            if outcome == "terminal":
                assert commit_resp is not None
                if state_changed:
                    _emit_qr_event(
                        session_id=session_id,
                        status="expired",
                        external_ref=commit_resp.external_ref,
                        nickname=commit_resp.nickname,
                        expires_at=commit_resp.expires_at,
                    )
                return commit_resp

            assert commit_resp is not None
            if state_changed:
                _emit_qr_event(
                    session_id=session_id,
                    status="confirmed",
                    external_ref=commit_resp.external_ref,
                    nickname=commit_resp.nickname,
                    expires_at=commit_resp.expires_at,
                )
            return commit_resp

        next_status: QrStatus = mapped
        err_msg = str(poll_res.get("error") or poll_res.get("msg") or poll_res.get("message") or "")
        if next_status != "failed":
            err_msg = ""

        def _update_non_confirm(db) -> tuple[YybQrStatusResponse, bool]:
            with atomic_write_tx(db):
                sess = db.get(QrSession, session_id)
                if sess is None:
                    raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
                changed = False
                if sess.status not in ("confirmed", "expired", "cancelled", "failed") and (
                    sess.status != next_status or (err_msg and sess.error_message != err_msg)
                ):
                    sess.status = next_status
                    if err_msg:
                        sess.error_message = err_msg[:500]
                    sess.updated_at = utc_iso()
                    changed = True
                return (
                    YybQrStatusResponse(
                        session_id=sess.id,
                        status=sess.status,  # type: ignore[arg-type]
                        external_ref=sess.external_ref,
                        nickname=sess.nickname,
                        bound_account_id=None,
                        error_message=sess.error_message or "",
                        expires_at=sess.expires_at,
                    ),
                    changed,
                )

        resp, changed = await run_in_db(_update_non_confirm)
        if changed or resp.status != prev_status:
            _emit_qr_event(
                session_id=session_id,
                status=resp.status,
                external_ref=resp.external_ref,
                nickname=resp.nickname,
                error_message=resp.error_message or None,
                expires_at=resp.expires_at,
            )
        return resp


async def cancel_qr_session(session_id: str, user_id: int) -> YybQrStatusResponse:
    def _cancel(db) -> tuple[YybQrStatusResponse, bool]:
        with atomic_write_tx(db):
            sess = db.get(QrSession, session_id)
            if sess is None:
                raise AppError(404, "QR_SESSION_NOT_FOUND", "扫码会话不存在")
            if sess.user_id != user_id:
                raise AppError(403, "QR_SESSION_FORBIDDEN", "无权操作该扫码会话")
            changed = False
            if sess.status in ("waiting", "scanned"):
                sess.status = "cancelled"
                sess.updated_at = utc_iso()
                changed = True
            bound_id = (
                _lookup_bound_account_id(
                    db,
                    user_id=user_id,
                    endpoint_id=sess.endpoint_id,
                    external_ref=sess.external_ref,
                )
                if sess.status == "confirmed"
                else None
            )
            return (
                YybQrStatusResponse(
                    session_id=sess.id,
                    status=sess.status,  # type: ignore[arg-type]
                    external_ref=sess.external_ref,
                    nickname=sess.nickname,
                    bound_account_id=bound_id,
                    error_message=sess.error_message or "",
                    expires_at=sess.expires_at,
                ),
                changed,
            )

    resp, changed = await run_in_db(_cancel)
    if changed:
        _emit_qr_event(
            session_id=session_id,
            status="cancelled",
            external_ref=resp.external_ref,
            nickname=resp.nickname,
            expires_at=resp.expires_at,
        )
    return resp
