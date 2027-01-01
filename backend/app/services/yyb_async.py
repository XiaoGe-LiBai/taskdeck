"""Async YYB-Go-Enhanced client with dual Bearer/cookie auth, HKDF degradation, SSRF guard, and per-endpoint lock."""
from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from sqlalchemy import select

from app.core.crypto import decrypt_endpoint_fields
from app.core.db import atomic_write_tx, run_in_db, utc_iso
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.models import ServiceEndpoint

_TIMEOUT_DEFAULT = httpx.Timeout(connect=3.0, read=15.0, write=10.0, pool=5.0)
_TIMEOUT_PROXY = httpx.Timeout(connect=3.0, read=90.0, write=10.0, pool=5.0)
_SESSION_TTL = 1800

_ep_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_scan_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_sessions: dict[int, _YybSession] = {}

SCAN_CHANNEL_MAP_DEFAULT: dict[str, str] = {
    "yyb": "appstore",
    "pcmgr": "pcmgr",
    "gameassist": "gameassist",
}


class YybError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "YYB_ERROR",
        status_code: int = 502,
        mark_degraded: bool = True,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.mark_degraded = mark_degraded


YybClientError = YybError


@dataclass
class _YybSession:
    auth_mode: Literal["bearer", "cookie"]
    bearer_token: str | None
    cookies: dict[str, str]
    acquired_at: float


@dataclass(frozen=True)
class _YybCreds:
    id: int
    name: str
    base_url: str
    enabled: bool
    status: str
    integration_token: str | None
    username: str | None
    password: str | None


@dataclass(frozen=True)
class YybCheckOutcome:
    ok: bool
    status: Literal["active", "degraded", "standby", "disabled"]
    latency_ms: int | None
    message: str
    accounts_count: int | None = None
    qinglong: dict[str, Any] | None = None
    version: dict[str, Any] | None = None
    scan_settings_supported: bool | None = None
    active_scan_channel: str | None = None


def get_endpoint_lock(endpoint_id: int) -> asyncio.Lock:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, int(endpoint_id))
    lock = _ep_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _ep_locks[key] = lock
    return lock


def get_scan_lock(endpoint_id: int) -> asyncio.Lock:
    """Separate lock for global /api/scan-settings switches to avoid colliding with _ep_locks."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, int(endpoint_id))
    lock = _scan_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _scan_locks[key] = lock
    return lock


def invalidate_endpoint_cache(endpoint_id: int) -> None:
    _sessions.pop(endpoint_id, None)


@asynccontextmanager
async def _use_client(
    client: httpx.AsyncClient | None,
    *,
    timeout: httpx.Timeout = _TIMEOUT_DEFAULT,
) -> AsyncIterator[httpx.AsyncClient]:
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as temp_client:
        yield temp_client


async def _record_endpoint_state(
    endpoint_id: int,
    status: Literal["active", "degraded", "standby", "disabled"],
    message: str,
) -> None:
    def _write(db) -> None:
        with atomic_write_tx(db):
            ep = db.get(ServiceEndpoint, endpoint_id)
            if not ep:
                return
            now_ts = utc_iso()
            ep.status = status
            ep.last_check = now_ts
            ep.last_message = message[:500]
            ep.updated_at = now_ts

    await run_in_db(_write)


async def _load_creds(endpoint_id: int | None = None) -> _YybCreds:
    def _read(db) -> tuple[_YybCreds | None, str | None, str | None]:
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is not None and ep.kind != "yyb":
                ep = None
        else:
            ep = db.scalar(
                select(ServiceEndpoint)
                .where(ServiceEndpoint.kind == "yyb")
                .order_by(ServiceEndpoint.enabled.desc(), ServiceEndpoint.id.asc())
            )

        if ep is None:
            return None, "ENDPOINT_STANDBY", "未配置应用宝端点"
        if not ep.enabled or ep.status == "disabled":
            return None, "ENDPOINT_DISABLED", "应用宝端点已停用"
        raw_url = (ep.base_url or "").strip()
        if not raw_url:
            now_ts = utc_iso()
            with atomic_write_tx(db):
                ep.status = "standby"
                ep.last_message = "应用宝端点未配置地址"
                ep.updated_at = now_ts
            return None, "ENDPOINT_STANDBY", "应用宝端点未配置地址"

        try:
            ssrf_res = validate_endpoint_url(raw_url, resolve_dns=False)
        except AppError as exc:
            now_ts = utc_iso()
            with atomic_write_tx(db):
                ep.status = "degraded"
                ep.last_check = now_ts
                ep.last_message = exc.message
                ep.updated_at = now_ts
            return None, exc.code, exc.message

        decrypted, any_degraded = decrypt_endpoint_fields(
            {
                "integration_token": ep.integration_token_enc,
                "username": ep.username_enc,
                "password": ep.password_enc,
            }
        )
        if any_degraded:
            now_ts = utc_iso()
            with atomic_write_tx(db):
                ep.status = "degraded"
                ep.last_check = now_ts
                ep.last_message = "密钥变更，请重新录入凭据"
                ep.updated_at = now_ts
            return None, "ENDPOINT_DEGRADED", "密钥变更，请重新录入凭据"

        has_bearer = bool((decrypted["integration_token"] or "").strip())
        has_login = bool((decrypted["username"] or "").strip() and (decrypted["password"] or "").strip())
        if not has_bearer and not has_login:
            now_ts = utc_iso()
            with atomic_write_tx(db):
                ep.status = "standby"
                ep.last_message = "YYB 端点未配置鉴权凭据"
                ep.updated_at = now_ts
            return None, "ENDPOINT_STANDBY", "YYB 端点未配置鉴权凭据"

        creds = _YybCreds(
            id=ep.id,
            name=ep.name,
            base_url=ssrf_res.normalized_url.rstrip("/"),
            enabled=bool(ep.enabled),
            status=ep.status,
            integration_token=(decrypted["integration_token"] or "").strip() or None,
            username=(decrypted["username"] or "").strip() or None,
            password=(decrypted["password"] or "").strip() or None,
        )
        return creds, None, None

    creds, err_code, err_msg = await run_in_db(_read)
    if creds is None:
        status_code = 503 if err_code in ("ENDPOINT_STANDBY", "ENDPOINT_DISABLED", "ENDPOINT_DEGRADED") else 400
        raise YybError(
            err_msg or "应用宝端点不可用",
            code=err_code or "YYB_ERROR",
            status_code=status_code,
            mark_degraded=False,
        )
    return creds


async def _ensure_session(
    creds: _YybCreds,
    client: httpx.AsyncClient,
    *,
    force_cookie: bool = False,
    force_refresh: bool = False,
) -> _YybSession:
    lock = get_endpoint_lock(creds.id)
    async with lock:
        cached = _sessions.get(creds.id)
        if (
            cached is not None
            and not force_refresh
            and (not force_cookie or cached.auth_mode == "cookie")
            and (time.monotonic() - cached.acquired_at) < _SESSION_TTL
        ):
            return cached

        if creds.integration_token and not force_cookie:
            session = _YybSession(
                auth_mode="bearer",
                bearer_token=creds.integration_token,
                cookies={},
                acquired_at=time.monotonic(),
            )
            _sessions[creds.id] = session
            return session

        if not creds.username or not creds.password:
            raise YybError(
                "YYB 未配置登录账号密码且集成 Token 不可用",
                code="YYB_AUTH_FAILED",
                status_code=503,
                mark_degraded=True,
            )

        try:
            resp = await client.request(
                "POST",
                f"{creds.base_url}/login",
                json={"username": creds.username, "password": creds.password},
                timeout=_TIMEOUT_DEFAULT,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise YybError(
                f"连接应用宝登录失败: {type(exc).__name__}",
                code="YYB_CONNECT_ERROR",
                status_code=502,
                mark_degraded=True,
            ) from exc

        if 300 <= resp.status_code < 400:
            raise YybError(
                f"应用宝登录触发重定向被拦截（HTTP {resp.status_code}）",
                code="YYB_REDIRECT_BLOCKED",
                status_code=502,
                mark_degraded=True,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise YybError(
                f"应用宝登录响应异常（HTTP {resp.status_code}）",
                code="YYB_INVALID_JSON",
                status_code=502,
                mark_degraded=True,
            ) from exc

        if not isinstance(payload, dict) or payload.get("code") != 0:
            msg = (
                (payload.get("msg") or payload.get("message")) if isinstance(payload, dict) else None
            ) or "应用宝登录失败"
            raise YybError(
                str(msg),
                code="YYB_AUTH_FAILED",
                status_code=502,
                mark_degraded=True,
            )

        jar = {k: v for k, v in resp.cookies.items()}
        session = _YybSession(
            auth_mode="cookie",
            bearer_token=None,
            cookies=jar,
            acquired_at=time.monotonic(),
        )
        _sessions[creds.id] = session
        return session


def _should_fallback_to_cookie(resp: httpx.Response, parsed_json: dict[str, Any] | None) -> bool:
    if resp.status_code in (503, 401):
        return True
    if parsed_json and parsed_json.get("code") == 503:
        return True
    if "integration api is disabled" in (resp.text or "").lower():
        return True
    return False


async def _request(
    creds: _YybCreds,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    timeout: httpx.Timeout | None = None,
    client: httpx.AsyncClient | None = None,
    raw_bytes: bool = False,
    force_cookie: bool = False,
) -> Any:
    req_timeout = timeout or _TIMEOUT_DEFAULT
    async with _use_client(client, timeout=req_timeout) as active_client:
        use_cookie_only = force_cookie
        force_refresh = False
        fell_back_to_cookie = False
        retried_cookie = False
        last_error = ""

        for _ in range(3):
            session = await _ensure_session(
                creds,
                active_client,
                force_cookie=use_cookie_only,
                force_refresh=force_refresh,
            )
            headers: dict[str, str] = {}
            if session.auth_mode == "bearer" and session.bearer_token:
                headers["Authorization"] = f"Bearer {session.bearer_token}"
            elif session.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in session.cookies.items())

            try:
                resp = await active_client.request(
                    method,
                    f"{creds.base_url}{path}",
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=req_timeout,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                raise YybError(
                    f"请求应用宝失败: {type(exc).__name__}",
                    code="YYB_CONNECT_ERROR",
                    status_code=502,
                    mark_degraded=True,
                ) from exc

            if 300 <= resp.status_code < 400:
                raise YybError(
                    f"应用宝响应触发重定向被拦截（HTTP {resp.status_code}）",
                    code="YYB_REDIRECT_BLOCKED",
                    status_code=502,
                    mark_degraded=True,
                )

            if session.auth_mode == "cookie" and resp.cookies:
                for ck_name, ck_val in resp.cookies.items():
                    session.cookies[ck_name] = ck_val

            parsed_json: dict[str, Any] | None = None
            if not raw_bytes or resp.status_code >= 400:
                try:
                    maybe_json = resp.json()
                    if isinstance(maybe_json, dict):
                        parsed_json = maybe_json
                except ValueError:
                    parsed_json = None

            if session.auth_mode == "bearer" and _should_fallback_to_cookie(resp, parsed_json):
                if not fell_back_to_cookie and creds.username and creds.password:
                    _sessions.pop(creds.id, None)
                    fell_back_to_cookie = True
                    use_cookie_only = True
                    force_refresh = True
                    last_error = "集成鉴权不可用，尝试账号密码回退失败"
                    continue
                raise YybError(
                    "YYB 集成鉴权不可用且未配置账号密码回退",
                    code="YYB_AUTH_FAILED",
                    status_code=502,
                    mark_degraded=True,
                )

            if session.auth_mode == "cookie" and (
                resp.status_code in (401, 403)
                or (parsed_json is not None and parsed_json.get("code") in (401, 403))
            ):
                if not retried_cookie:
                    _sessions.pop(creds.id, None)
                    retried_cookie = True
                    use_cookie_only = True
                    force_refresh = True
                    last_error = f"鉴权失效（HTTP {resp.status_code}）"
                    continue
                raise YybError(
                    f"应用宝鉴权失效（HTTP {resp.status_code}）",
                    code="YYB_AUTH_FAILED",
                    status_code=502,
                    mark_degraded=True,
                )

            if raw_bytes:
                if resp.status_code >= 400:
                    err_msg = (
                        (parsed_json.get("msg") or parsed_json.get("message"))
                        if parsed_json
                        else None
                    ) or f"获取应用宝资源失败（HTTP {resp.status_code}）"
                    raise YybError(str(err_msg), code="YYB_HTTP_ERROR", status_code=502, mark_degraded=False)
                return resp.content, resp.headers.get("content-type", "image/png")

            if parsed_json is None:
                raise YybError(
                    f"应用宝响应非 JSON（HTTP {resp.status_code}）",
                    code="YYB_INVALID_JSON",
                    status_code=502,
                    mark_degraded=True,
                )

            code = parsed_json.get("code")
            if code == 0:
                return parsed_json.get("data")

            msg = str(parsed_json.get("msg") or parsed_json.get("message") or f"YYB 返回错误 code={code}")
            if code == 503:
                raise YybError(
                    "应用宝服务鉴权异常，请稍后重试或联系管理员",
                    code="YYB_AUTH_FAILED",
                    status_code=503,
                    mark_degraded=True,
                )
            raise YybError(msg, code="YYB_API_ERROR", status_code=502, mark_degraded=False)

        raise YybError(last_error or "应用宝请求失败", code="YYB_AUTH_FAILED", status_code=502, mark_degraded=True)


# ---------------------------------------------------------------------------
# Account Ref Helper
# ---------------------------------------------------------------------------


def extract_account_ref(account: dict[str, Any]) -> str:
    """Extract canonical YYB account ref (`openid` > `uin` > `id` — NEVER `wxid`)."""
    for key in ("openid", "uin", "id"):
        val = account.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    raise YybError(
        "应用宝账号缺少有效标识（openid/uin/id）",
        code="YYB_INVALID_ACCOUNT",
        status_code=502,
        mark_degraded=False,
    )


def normalize_avatar_url(raw: Any) -> tuple[str, str]:
    """Return (safe_external_url, relative_path); upgrades http qlogo URLs to https."""
    text = str(raw or "").strip()
    if not text:
        return "", ""
    lower = text.lower()
    if lower.startswith("https://"):
        return text, ""
    if lower.startswith("http://"):
        if "qlogo.cn/" in lower:
            return "https://" + text[len("http://") :], ""
        return text, ""
    return "", text


def pick_account_nickname(account: dict[str, Any], fallback_ref: str) -> str:
    """Extract readable nickname, stripping fullwidth/NBSP-only WeChat whitespace."""
    for key in ("remark", "alias", "nickname"):
        raw = account.get(key)
        if raw is None:
            continue
        cleaned = str(raw).strip().replace("\u3000", "").replace("\xa0", "").strip()
        if cleaned:
            return str(raw).strip()[:120]
    return fallback_ref[:120]


_YYB_META_FIELDS = (
    "id",
    "uin",
    "openid",
    "nickname",
    "remark",
    "alias",
    "scan_product",
    "product",
    "credential_expires_at",
    "next_refresh_at",
    "rescan_recommended",
    "renewal_health",
    "proxy_mode",
    "proxy_type",
    "proxy_label",
)


def extract_account_metadata(account: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized YYB-Go-Enhanced metadata dict from an upstream account payload."""
    meta: dict[str, Any] = {}
    for k in _YYB_META_FIELDS:
        if account.get(k) is not None:
            meta[k] = account.get(k)
    raw_avatar = account.get("avatar") or account.get("headimgurl")
    safe_url, rel_path = normalize_avatar_url(raw_avatar)
    if safe_url:
        meta["avatar"] = safe_url
    elif rel_path:
        meta["avatar_path"] = rel_path
    return meta


# ---------------------------------------------------------------------------
# Public Account, QR, Proxy & Hosted Job Methods
# ---------------------------------------------------------------------------


async def list_accounts(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/accounts", client=client)
    return [dict(item) for item in data if isinstance(item, dict)] if isinstance(data, list) else []


async def refresh_account(
    endpoint_id: int | None,
    ref: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "POST",
        "/accounts/refresh",
        json_body={"ref": str(ref)},
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def set_remark(
    endpoint_id: int | None,
    ref: str,
    remark: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "PUT",
        "/accounts/remark",
        json_body={"ref": str(ref), "remark": remark},
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def get_code(
    endpoint_id: int | None,
    ref: str,
    app_id: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    cached = _sessions.get(creds.id)
    use_integration = bool(
        creds.integration_token and (cached is None or cached.auth_mode == "bearer")
    )
    if use_integration:
        try:
            data = await _request(
                creds,
                "POST",
                "/integration/actions/get-code",
                json_body={"ref": str(ref), "app_id": app_id},
                client=client,
            )
            return dict(data) if isinstance(data, dict) else {}
        except YybError as exc:
            if not (
                creds.username
                and creds.password
                and exc.code in ("YYB_AUTH_FAILED", "YYB_API_ERROR", "YYB_INVALID_JSON")
            ):
                raise
    data = await _request(
        creds,
        "POST",
        "/wxapp/getCode",
        json_body={"ref": str(ref), "app_id": app_id},
        client=client,
        force_cookie=True,
    )
    return dict(data) if isinstance(data, dict) else {}


async def get_scan_settings(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Read YYB Web scan settings (GET /api/scan-settings) when supported by endpoint."""
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/scan-settings", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def update_scan_settings(
    endpoint_id: int | None,
    payload: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Update YYB Web scan settings (PUT /api/scan-settings) when supported by endpoint."""
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "PUT",
        "/api/scan-settings",
        json_body=dict(payload),
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def create_qr(
    endpoint_id: int | None = None,
    proxy: dict[str, Any] | None = None,
    *,
    product: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    body = dict(proxy or {})
    if product is not None and str(product).strip():
        body["product"] = str(product).strip()
    data = await _request(
        creds,
        "POST",
        "/qr",
        json_body=body,
        timeout=_TIMEOUT_PROXY,
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def fetch_qr_image(
    endpoint_id: int | None,
    upstream_sid: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str]:
    creds = await _load_creds(endpoint_id)
    raw, content_type = await _request(
        creds,
        "GET",
        f"/qr/{upstream_sid}/image",
        client=client,
        raw_bytes=True,
    )
    return bytes(raw), str(content_type or "image/png")


async def poll_qr(
    endpoint_id: int | None,
    upstream_sid: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", f"/qr/{upstream_sid}/poll", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def confirm_qr(
    endpoint_id: int | None,
    upstream_sid: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "POST", f"/qr/{upstream_sid}/confirm", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def proxy_profiles(
    endpoint_id: int | None = None,
    *,
    is_admin: bool = False,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/proxy-profiles", client=client)
    rows = [dict(item) for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    if is_admin:
        return rows
    safe_rows: list[dict[str, Any]] = []
    for row in rows:
        safe_rows.append(
            {
                "id": row.get("id"),
                "name": row.get("name"),
                "provider": row.get("provider"),
                "proxy_type": row.get("proxy_type"),
            }
        )
    return safe_rows


async def proxy_provinces(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "GET",
        "/api/proxy-profiles/areas/provinces",
        timeout=_TIMEOUT_PROXY,
        client=client,
    )
    return [dict(item) for item in data if isinstance(item, dict)] if isinstance(data, list) else []


async def proxy_cities(
    endpoint_id: int | None,
    province: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "GET",
        "/api/proxy-profiles/areas/cities",
        params={"province": province},
        timeout=_TIMEOUT_PROXY,
        client=client,
    )
    return [dict(item) for item in data if isinstance(item, dict)] if isinstance(data, list) else []


async def proxy_test(
    endpoint_id: int | None,
    proxy_body: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "POST",
        "/accounts/proxy/test",
        json_body=proxy_body,
        timeout=_TIMEOUT_PROXY,
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def qinglong_status(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/qinglong/status", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def qinglong_config(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/qinglong/config", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def push_config(
    endpoint_id: int | None = None,
    ref: str | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    params = {"ref": str(ref)} if ref is not None and str(ref).strip() else None
    data = await _request(creds, "GET", "/api/qinglong/push", params=params, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def update_push_config(
    endpoint_id: int | None,
    ref: str,
    *,
    channel: str,
    token: str = "",
    topic: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    body: dict[str, Any] = {
        "ref": str(ref),
        "channel": str(channel).strip().lower(),
        "token": token,
    }
    if topic is not None:
        body["topic"] = topic
    data = await _request(creds, "PUT", "/api/qinglong/push", json_body=body, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def sync_all(
    endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "POST", "/api/qinglong/sync-all", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def hosted_jobs(
    endpoint_id: int | None,
    ref: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/qinglong/jobs", params={"ref": str(ref)}, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def run_hosted_job(
    endpoint_id: int | None,
    ref: str,
    script_key: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "POST",
        "/api/qinglong/jobs/run",
        json_body={"ref": str(ref), "script_key": script_key},
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def enable_hosted_job(
    endpoint_id: int | None,
    ref: str,
    script_key: str,
    enabled: bool,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "PUT",
        "/api/qinglong/jobs/enable",
        json_body={"ref": str(ref), "script_key": script_key, "enabled": bool(enabled)},
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


async def hosted_runs(
    endpoint_id: int | None,
    ref: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(creds, "GET", "/api/qinglong/runs", params={"ref": str(ref)}, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def hosted_run_log(
    endpoint_id: int | None,
    ref: str,
    log_key: str,
    script_key: str = "",
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    body: dict[str, Any] = {"ref": str(ref), "log_key": log_key}
    if script_key:
        body["script_key"] = script_key
    data = await _request(creds, "POST", "/api/qinglong/runs/log", json_body=body, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def hosted_job_log(
    endpoint_id: int | None,
    ref: str,
    script_key: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _request(
        creds,
        "GET",
        "/api/qinglong/jobs/log",
        params={"ref": str(ref), "script_key": script_key},
        client=client,
    )
    return dict(data) if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Connectivity Check
# ---------------------------------------------------------------------------


async def check_endpoint(
    endpoint_id: int,
    *,
    client: httpx.AsyncClient | None = None,
    persist_state: bool = True,
) -> YybCheckOutcome:
    t0 = time.perf_counter()
    try:
        creds = await _load_creds(endpoint_id)
    except YybError as exc:
        status: Literal["active", "degraded", "standby", "disabled"] = "degraded"
        if exc.code == "ENDPOINT_DISABLED":
            status = "disabled"
        elif exc.code == "ENDPOINT_STANDBY":
            status = "standby"
        return YybCheckOutcome(ok=False, status=status, latency_ms=None, message=exc.message)

    try:
        accts_raw = await _request(creds, "GET", "/accounts", client=client)
        accounts_count = len(accts_raw) if isinstance(accts_raw, list) else 0
        ql_info: dict[str, Any] | None = None
        ver_info: dict[str, Any] | None = None
        try:
            ql_raw = await _request(creds, "GET", "/api/qinglong/status", client=client)
            if isinstance(ql_raw, dict):
                ql_info = ql_raw
        except YybError:
            ql_info = None
        try:
            ver_raw = await _request(creds, "GET", "/api/version", client=client)
            if isinstance(ver_raw, dict):
                ver_info = ver_raw
        except YybError:
            ver_info = None

        scan_supported = False
        active_scan_channel: str | None = None
        try:
            scan_raw = await _request(creds, "GET", "/api/scan-settings", client=client)
            if isinstance(scan_raw, dict):
                scan_supported = True
                raw_ch = (
                    scan_raw.get("product")
                    or scan_raw.get("channel")
                    or scan_raw.get("scan_channel")
                )
                if raw_ch is not None and str(raw_ch).strip():
                    active_scan_channel = str(raw_ch).strip()
        except YybError:
            scan_supported = False

        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        channel_note = ""
        if scan_supported and active_scan_channel:
            channel_note = f" · 系统级渠道 {active_scan_channel}"
        elif not scan_supported:
            channel_note = " · 透传容器默认渠道"
        msg = f"连接成功（YYB · {accounts_count} 账号 · {latency_ms}ms{channel_note}）"
        if persist_state:
            await _record_endpoint_state(creds.id, "active", msg)
        return YybCheckOutcome(
            ok=True,
            status="active",
            latency_ms=latency_ms,
            message=msg,
            accounts_count=accounts_count,
            qinglong=ql_info,
            version=ver_info,
            scan_settings_supported=scan_supported,
            active_scan_channel=active_scan_channel,
        )
    except YybError as exc:
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        target_status: Literal["active", "degraded", "standby", "disabled"] = (
            "standby" if exc.code == "ENDPOINT_STANDBY" else "degraded"
        )
        if persist_state:
            await _record_endpoint_state(creds.id, target_status, exc.message)
        return YybCheckOutcome(
            ok=False,
            status=target_status,
            latency_ms=latency_ms,
            message=exc.message,
        )


check_connection = check_endpoint
