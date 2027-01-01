"""YYB in-activity QR binding lifecycle, atomic slot/account persistence, and QR PNG helpers."""
from __future__ import annotations

import asyncio
import json
import secrets
import weakref
from datetime import timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import and_, case, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.core.db import atomic_write_tx, run_in_db, utc_iso, utc_now
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.models import (
    Project,
    ProjectEnrollment,
    QrSession,
    ServiceEndpoint,
    SystemSetting,
    User,
    UserBoundAccount,
)
from app.schemas.activities import (
    YybProxyConfig,
    YybQrStartResponse,
    YybQrStatusResponse,
    YybScanChannel,
)
from app.schemas.sse import SseQrStatusEvent
from app.services import yyb_async
from app.services.events import event_bus
from app.services.ledger import allocate_slot_atomic
from app.services.vip import effective_slots, parse_utc_iso
from app.services.yyb_async import YybError

QrStatus = Literal["waiting", "scanned", "confirmed", "expired", "cancelled", "failed"]

_qr_poll_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_qr_channel_meta: dict[str, tuple[str, str]] = {}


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
    body: dict[str, Any] = {}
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


def _load_scan_product_map(db) -> dict[str, str]:
    row = db.get(SystemSetting, "yyb_scan_product_map")
    mapping = dict(yyb_async.SCAN_CHANNEL_MAP_DEFAULT)
    if row is not None and (row.value or "").strip():
        try:
            parsed = json.loads(row.value)
            if isinstance(parsed, dict):
                for k in ("yyb", "pcmgr", "gameassist"):
                    v = parsed.get(k)
                    if isinstance(v, str) and v.strip():
                        mapping[k] = v.strip()
        except ValueError:
            pass
    return mapping


def _detect_scan_channel_key(settings_data: dict[str, Any]) -> str | None:
    for key in ("channel", "product", "default_product", "login_channel"):
        if key in settings_data:
            return key
    return None


def _get_session_channel(session_id: str) -> tuple[str, str]:
    return _qr_channel_meta.get(session_id, ("pcmgr", "pcmgr"))


async def _create_qr_with_channel(
    endpoint_id: int,
    proxy_body: dict[str, Any],
    *,
    scan_channel: YybScanChannel,
    product_map: dict[str, str],
    http_client: httpx.AsyncClient | None = None,
) -> tuple[dict[str, Any], str, str, bool, str]:
    """Adapt QR creation to endpoint capability and report HONEST forwarding status.

    Returns:
      (upstream_payload, effective_channel, channel_mode, channel_forwarded, channel_message)
    where channel_mode is 'settings' | 'param' | 'container_default'.
    """
    mapped_product = (product_map.get(scan_channel) or "").strip()
    scan_lock = yyb_async.get_scan_lock(endpoint_id)

    async with scan_lock:
        settings_key: str | None = None
        settings_applied = False
        settings_channel = ""
        prev_value: Any = None
        is_global = True
        try:
            settings_data = await yyb_async.get_scan_settings(endpoint_id, client=http_client)
            if settings_data:
                settings_key = _detect_scan_channel_key(settings_data)
                if settings_key is not None:
                    prev_value = settings_data.get(settings_key)
                    scope = str(settings_data.get("scope") or "global").strip().lower()
                    is_global = scope != "user"
                    if mapped_product and str(prev_value or "").strip().lower() != mapped_product.lower():
                        await yyb_async.update_scan_settings(
                            endpoint_id,
                            {settings_key: mapped_product},
                            client=http_client,
                        )
                        settings_applied = True
                        settings_channel = mapped_product
                    elif prev_value:
                        settings_applied = True
                        settings_channel = str(prev_value).strip()
        except YybError:
            # Endpoint may not implement /api/scan-settings; do NOT claim settings-level forwarding.
            settings_key = None
            settings_applied = False

        try:
            upstream = await yyb_async.create_qr(
                endpoint_id,
                proxy_body,
                product=mapped_product or None,
                client=http_client,
            )
            upstream_channel = ""
            if isinstance(upstream, dict):
                raw_ch = (
                    upstream.get("product")
                    or upstream.get("channel")
                    or upstream.get("login_channel")
                )
                if raw_ch and str(raw_ch).strip():
                    upstream_channel = str(raw_ch).strip()

            if settings_applied:
                eff = upstream_channel or settings_channel
                return (
                    upstream,
                    eff,
                    "settings",
                    True,
                    f"已通过 /api/scan-settings 切换并生效：{eff}",
                )
            if upstream_channel:
                return (
                    upstream,
                    upstream_channel,
                    "param",
                    True,
                    f"已通过建码参数透传并确认生效：{upstream_channel}",
                )
            return (
                upstream,
                "",
                "container_default",
                False,
                "该端点不支持动态切换渠道，已使用容器默认渠道",
            )
        finally:
            if (
                settings_applied
                and settings_key is not None
                and is_global
                and prev_value is not None
                and mapped_product
                and str(prev_value).strip().lower() != mapped_product.lower()
            ):
                try:
                    await yyb_async.update_scan_settings(
                        endpoint_id,
                        {settings_key: prev_value},
                        client=http_client,
                    )
                except YybError:
                    pass


async def start_qr_session(
    user: User,
    *,
    endpoint_id: int | None = None,
    project_id: int | None = None,
    scan_channel: YybScanChannel | None = None,
    rebind_account_id: int | None = None,
    proxy: YybProxyConfig | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> YybQrStartResponse:
    proxy_body = await run_in_threadpool(
        _sanitize_proxy,
        proxy,
        is_admin=(user.role == "admin"),
    )

    def _preflight(db) -> tuple[int, dict[str, str], str]:
        db_user = db.get(User, user.id)
        if db_user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")

        is_rebind = False
        rebind_ep_id: int | None = None
        if rebind_account_id is not None:
            acct = db.get(UserBoundAccount, rebind_account_id)
            if acct is None or acct.user_id != user.id:
                raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "要重登的托管账号不存在")
            is_rebind = True
            rebind_ep_id = acct.endpoint_id

        eff_slots = effective_slots(db_user, db=db)
        slot_used = max(0, int(db_user.slot_used or 0))
        if not is_rebind and slot_used >= eff_slots:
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
        target_ep_id = endpoint_id if endpoint_id is not None else rebind_ep_id
        if target_ep_id is not None:
            ep = db.get(ServiceEndpoint, target_ep_id)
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
        ep_default_ch = str(getattr(ep, "default_scan_channel", "") or "pcmgr").strip().lower()
        if ep_default_ch not in ("yyb", "pcmgr", "gameassist"):
            ep_default_ch = "pcmgr"
        return ep.id, _load_scan_product_map(db), ep_default_ch

    resolved_ep_id, product_map, ep_default_ch = await run_in_db(_preflight)
    requested_channel: YybScanChannel = scan_channel if scan_channel is not None else ep_default_ch  # type: ignore[assignment]

    try:
        (
            upstream,
            effective_channel,
            channel_mode,
            channel_forwarded,
            channel_message,
        ) = await _create_qr_with_channel(
            resolved_ep_id,
            proxy_body,
            scan_channel=requested_channel,
            product_map=product_map,
            http_client=http_client,
        )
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
    _qr_channel_meta[sid] = (requested_channel, effective_channel)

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
                    scan_channel=requested_channel,
                    effective_channel=effective_channel,
                    channel_mode=channel_mode,
                    channel_forwarded=channel_forwarded,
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
        scan_channel=requested_channel,
        effective_channel=effective_channel,
        channel_mode=channel_mode,
        channel_forwarded=channel_forwarded,
        channel_message=channel_message,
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
            scan_channel=str(sess.scan_channel or ""),
            effective_channel=str(sess.effective_channel or ""),
            channel_mode=str(sess.channel_mode or "container_default"),
            channel_forwarded=bool(sess.channel_forwarded),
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

            nickname = yyb_async.pick_account_nickname(acc, f"YYB-{external_ref}")
            def _load_meta_from_sess(db) -> tuple[str, str, str, bool]:
                s = db.get(QrSession, session_id)
                if s is not None:
                    return (
                        str(s.scan_channel or "pcmgr"),
                        str(s.effective_channel or ""),
                        str(s.channel_mode or "container_default"),
                        bool(s.channel_forwarded),
                    )
                sc, ec = _get_session_channel(session_id)
                return sc, ec, "container_default", False

            scan_ch, eff_ch, ch_mode, ch_forwarded = await run_in_db(_load_meta_from_sess)
            meta_dict = yyb_async.extract_account_metadata(acc)
            upstream_ch = str(acc.get("scan_product") or acc.get("product") or acc.get("channel") or "").strip().lower()
            meta_dict["login_channel"] = upstream_ch or (eff_ch if ch_forwarded and eff_ch else scan_ch)
            meta_dict["effective_channel"] = upstream_ch or eff_ch
            meta_dict["channel_mode"] = ch_mode
            meta_dict["channel_forwarded"] = ch_forwarded
            meta_dict["last_refresh_at"] = utc_iso()
            meta_dict["last_keepalive_ok"] = True
            meta_dict["last_keepalive_message"] = "扫码登录成功"
            meta_json = json.dumps(meta_dict, ensure_ascii=False)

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
                            UserBoundAccount.external_ref == external_ref,
                        )
                    )
                    # Reconcile legacy numeric row-ID external_ref (e.g. "2") in-place to canonical OpenID
                    if existing_acct is None and acc.get("id") is not None:
                        legacy_ref = str(acc.get("id")).strip()
                        if legacy_ref and legacy_ref != external_ref:
                            legacy_acct = db.scalar(
                                select(UserBoundAccount).where(
                                    UserBoundAccount.user_id == user_id,
                                    UserBoundAccount.endpoint_id == ep_id,
                                    UserBoundAccount.channel == "yyb",
                                    UserBoundAccount.external_ref == legacy_ref,
                                )
                            )
                            if legacy_acct is not None:
                                legacy_acct.external_ref = external_ref
                                existing_acct = legacy_acct
                    if existing_acct is not None:
                        if existing_acct.user_id != user_id:
                            err_msg = "该应用宝账号已被其他用户绑定，禁止覆盖"
                            sess.status = "failed"
                            sess.error_message = err_msg
                            sess.updated_at = now_ts
                            return "conflict", None, False, err_msg
                        existing_acct.endpoint_id = ep_id
                        existing_acct.nickname = nickname
                        existing_acct.status = "active"
                        try:
                            prev_meta = json.loads(existing_acct.meta_json or "{}")
                            if not isinstance(prev_meta, dict):
                                prev_meta = {}
                        except ValueError:
                            prev_meta = {}
                        prev_meta.update(meta_dict)
                        existing_acct.meta_json = json.dumps(prev_meta, ensure_ascii=False)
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
                        try:
                            with db.begin_nested():
                                db.add(acct)
                                db.flush()
                        except IntegrityError:
                            err_msg = "该应用宝账号已被其他用户绑定，禁止覆盖"
                            sess.status = "failed"
                            sess.error_message = err_msg
                            sess.updated_at = now_ts
                            return "conflict", None, False, err_msg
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
