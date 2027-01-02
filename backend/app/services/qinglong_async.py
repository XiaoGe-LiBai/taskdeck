"""Async QingLong OpenAPI & Web API client with HKDF credential degradation, SSRF guard, and per-endpoint lock."""
from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx
from sqlalchemy import select

from app.core.crypto import decrypt_endpoint_fields
from app.core.db import atomic_write_tx, run_in_db, utc_iso
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.models import ServiceEndpoint

_TIMEOUT_DEFAULT = httpx.Timeout(connect=3.0, read=15.0, write=10.0, pool=5.0)
_TIMEOUT_LONG = httpx.Timeout(connect=3.0, read=60.0, write=10.0, pool=5.0)
_AUTH_ERR_KEYWORDS = ("token", "jwt", "unauthorized", "expired", "鉴权", "未登录")
_DEFAULT_TOKEN_TTL = 7200
_TOKEN_REFRESH_MARGIN = 120
_WEB_TOKEN_TTL = 1500

_ep_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_config_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_openapi_tokens: dict[int, tuple[str, float]] = {}
_web_tokens: dict[int, tuple[str, float]] = {}


class QingLongError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "QL_ERROR",
        status_code: int = 502,
        mark_degraded: bool = True,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.mark_degraded = mark_degraded


QingLongClientError = QingLongError


@dataclass(frozen=True)
class _QingLongCreds:
    id: int
    name: str
    base_url: str
    enabled: bool
    status: str
    client_id: str | None
    client_secret: str | None
    username: str | None
    password: str | None


@dataclass(frozen=True)
class EndpointCheckOutcome:
    ok: bool
    status: Literal["active", "degraded", "standby", "disabled"]
    latency_ms: int | None
    message: str
    envs_count: int | None = None
    crons_count: int | None = None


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


def invalidate_endpoint_cache(endpoint_id: int) -> None:
    _openapi_tokens.pop(endpoint_id, None)
    _web_tokens.pop(endpoint_id, None)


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


async def _load_creds(endpoint_id: int | None = None) -> _QingLongCreds:
    def _read(db) -> tuple[_QingLongCreds | None, str | None, str | None]:
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is not None and ep.kind != "qinglong":
                ep = None
        else:
            ep = db.scalar(
                select(ServiceEndpoint)
                .where(ServiceEndpoint.kind == "qinglong")
                .order_by(ServiceEndpoint.enabled.desc(), ServiceEndpoint.id.asc())
            )

        if ep is None:
            return None, "ENDPOINT_STANDBY", "未配置青龙端点"
        if not ep.enabled or ep.status == "disabled":
            return None, "ENDPOINT_DISABLED", "青龙端点已停用"
        raw_url = (ep.base_url or "").strip()
        if not raw_url:
            now_ts = utc_iso()
            with atomic_write_tx(db):
                ep.status = "standby"
                ep.last_message = "青龙端点未配置地址"
                ep.updated_at = now_ts
            return None, "ENDPOINT_STANDBY", "青龙端点未配置地址"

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
                "client_id": ep.client_id_enc,
                "client_secret": ep.client_secret_enc,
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

        creds = _QingLongCreds(
            id=ep.id,
            name=ep.name,
            base_url=ssrf_res.normalized_url.rstrip("/"),
            enabled=bool(ep.enabled),
            status=ep.status,
            client_id=decrypted["client_id"],
            client_secret=decrypted["client_secret"],
            username=decrypted["username"],
            password=decrypted["password"],
        )
        return creds, None, None

    creds, err_code, err_msg = await run_in_db(_read)
    if creds is None:
        if err_code in ("ENDPOINT_STANDBY", "ENDPOINT_DISABLED", "ENDPOINT_DEGRADED"):
            status_code = 503
        else:
            status_code = 400
        raise QingLongError(
            err_msg or "青龙端点不可用",
            code=err_code or "QL_ERROR",
            status_code=status_code,
            mark_degraded=False,
        )
    return creds


def _is_auth_error(status_code: int, code: Any, message: str) -> bool:
    if status_code in (401, 403) or code in (401, 403):
        return True
    lowered = message.lower()
    return any(kw in lowered for kw in _AUTH_ERR_KEYWORDS)


async def _get_openapi_token(
    creds: _QingLongCreds,
    client: httpx.AsyncClient,
    *,
    force: bool = False,
) -> str:
    if not creds.client_id or not creds.client_secret:
        await _record_endpoint_state(
            creds.id, "standby", "缺少 OpenAPI Client ID / Client Secret"
        )
        raise QingLongError(
            "缺少 OpenAPI Client ID / Client Secret",
            code="ENDPOINT_STANDBY",
            status_code=503,
            mark_degraded=False,
        )

    lock = get_endpoint_lock(creds.id)
    async with lock:
        cached = _openapi_tokens.get(creds.id)
        if cached and not force and (cached[1] - time.monotonic()) > _TOKEN_REFRESH_MARGIN:
            return cached[0]

        try:
            resp = await client.request(
                "GET",
                f"{creds.base_url}/open/auth/token",
                params={
                    "client_id": creds.client_id,
                    "client_secret": creds.client_secret,
                },
                timeout=_TIMEOUT_DEFAULT,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise QingLongError(
                f"连接青龙失败: {type(exc).__name__}",
                code="QL_CONNECT_ERROR",
                mark_degraded=True,
            ) from exc

        if 300 <= resp.status_code < 400:
            raise QingLongError(
                f"青龙鉴权返回非法重定向（HTTP {resp.status_code}）",
                code="QL_REDIRECT_BLOCKED",
                mark_degraded=True,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise QingLongError(
                f"青龙鉴权响应非 JSON（HTTP {resp.status_code}）",
                code="QL_INVALID_JSON",
                mark_degraded=True,
            ) from exc

        if not isinstance(payload, dict):
            raise QingLongError("青龙鉴权响应格式异常", code="QL_INVALID_JSON", mark_degraded=True)

        data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        token = str(data_obj.get("token") or "").strip()
        if not token:
            msg = str(
                payload.get("message")
                or payload.get("msg")
                or "青龙鉴权失败（请检查 Client ID / Client Secret）"
            )
            raise QingLongError(msg, code="QL_AUTH_FAILED", mark_degraded=True)

        exp_raw = data_obj.get("expiration")
        ttl = _DEFAULT_TOKEN_TTL
        if isinstance(exp_raw, (int, float)):
            now_unix = time.time()
            if exp_raw > now_unix + 60:
                ttl = max(180, int(exp_raw - now_unix))
        _openapi_tokens[creds.id] = (token, time.monotonic() + ttl)
        return token


async def _open_request(
    creds: _QingLongCreds,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    timeout: httpx.Timeout | None = None,
    client: httpx.AsyncClient | None = None,
) -> Any:
    req_timeout = timeout or _TIMEOUT_DEFAULT
    async with _use_client(client, timeout=req_timeout) as active_client:
        last_error: str = ""
        for attempt in (0, 1):
            token = await _get_openapi_token(creds, active_client, force=(attempt > 0))
            try:
                resp = await active_client.request(
                    method,
                    f"{creds.base_url}{path}",
                    params=params,
                    json=json_body,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=req_timeout,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                raise QingLongError(
                    f"连接青龙失败: {type(exc).__name__}",
                    code="QL_CONNECT_ERROR",
                    mark_degraded=True,
                ) from exc

            if 300 <= resp.status_code < 400:
                raise QingLongError(
                    f"青龙请求触发重定向被拦截（HTTP {resp.status_code}）",
                    code="QL_REDIRECT_BLOCKED",
                    mark_degraded=True,
                )

            try:
                data = resp.json()
            except ValueError as exc:
                raise QingLongError(
                    f"青龙返回非 JSON（HTTP {resp.status_code}）",
                    code="QL_INVALID_JSON",
                    mark_degraded=True,
                ) from exc

            if not isinstance(data, dict):
                return data

            code = data.get("code")
            msg = str(data.get("message") or data.get("msg") or "")
            is_auth = _is_auth_error(resp.status_code, code, msg)
            if is_auth and attempt == 0:
                _openapi_tokens.pop(creds.id, None)
                last_error = msg or f"HTTP {resp.status_code}"
                continue

            if code in (200, 0) or (code is None and resp.is_success):
                return data.get("data")

            raise QingLongError(
                msg or f"青龙返回错误 code={code}",
                code="QL_AUTH_FAILED" if is_auth else "QL_API_ERROR",
                mark_degraded=True,
            )

        raise QingLongError(
            last_error or "青龙鉴权失败",
            code="QL_AUTH_FAILED",
            mark_degraded=True,
        )


async def _get_web_token(
    creds: _QingLongCreds,
    client: httpx.AsyncClient,
    *,
    force: bool = False,
) -> str:
    if not creds.username or not creds.password:
        raise QingLongError(
            "未配置青龙 Web 登录用户名或密码，无法读取网页日志",
            code="QL_WEB_CREDS_MISSING",
            status_code=400,
            mark_degraded=False,
        )

    lock = get_endpoint_lock(creds.id)
    async with lock:
        cached = _web_tokens.get(creds.id)
        if cached and not force and (cached[1] - time.monotonic()) > _TOKEN_REFRESH_MARGIN:
            return cached[0]

        try:
            resp = await client.request(
                "POST",
                f"{creds.base_url}/api/user/login",
                json={"username": creds.username, "password": creds.password},
                timeout=_TIMEOUT_DEFAULT,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise QingLongError(
                f"连接青龙 Web 登录失败: {type(exc).__name__}",
                code="QL_CONNECT_ERROR",
                mark_degraded=True,
            ) from exc

        if 300 <= resp.status_code < 400:
            raise QingLongError(
                f"青龙 Web 登录触发重定向被拦截（HTTP {resp.status_code}）",
                code="QL_REDIRECT_BLOCKED",
                mark_degraded=True,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise QingLongError(
                f"青龙 Web 登录响应非 JSON（HTTP {resp.status_code}）",
                code="QL_INVALID_JSON",
                mark_degraded=True,
            ) from exc

        data_obj = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
        token = str(data_obj.get("token") or "").strip()
        code = payload.get("code") if isinstance(payload, dict) else None
        if code not in (200, 0, None) or not token:
            msg = str(
                (payload.get("message") or payload.get("msg")) if isinstance(payload, dict) else ""
            ) or "青龙 Web 登录失败"
            raise QingLongError(msg, code="QL_WEB_AUTH_FAILED", mark_degraded=False)

        _web_tokens[creds.id] = (token, time.monotonic() + _WEB_TOKEN_TTL)
        return token


async def _web_request(
    creds: _QingLongCreds,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> Any:
    async with _use_client(client, timeout=_TIMEOUT_DEFAULT) as active_client:
        last_error = ""
        for attempt in (0, 1):
            token = await _get_web_token(creds, active_client, force=(attempt > 0))
            try:
                resp = await active_client.request(
                    method,
                    f"{creds.base_url}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=_TIMEOUT_DEFAULT,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                raise QingLongError(
                    f"青龙 Web API 请求失败: {type(exc).__name__}",
                    code="QL_CONNECT_ERROR",
                    mark_degraded=False,
                ) from exc

            if 300 <= resp.status_code < 400:
                raise QingLongError(
                    f"青龙 Web API 触发重定向被拦截（HTTP {resp.status_code}）",
                    code="QL_REDIRECT_BLOCKED",
                    mark_degraded=False,
                )

            try:
                data = resp.json()
            except ValueError:
                if resp.is_success:
                    return resp.text
                raise QingLongError(
                    f"青龙 Web API 响应异常（HTTP {resp.status_code}）",
                    code="QL_WEB_ERROR",
                    mark_degraded=False,
                )

            if not isinstance(data, dict):
                return data

            code = data.get("code")
            msg = str(data.get("message") or data.get("msg") or "")
            is_auth = _is_auth_error(resp.status_code, code, msg)
            if is_auth and attempt == 0:
                _web_tokens.pop(creds.id, None)
                last_error = msg or f"HTTP {resp.status_code}"
                continue

            if code in (200, 0) or (code is None and resp.is_success):
                return data.get("data")

            raise QingLongError(
                msg or f"青龙 Web API 返回 code={code}",
                code="QL_WEB_ERROR",
                mark_degraded=False,
            )

        raise QingLongError(last_error or "青龙 Web 鉴权失败", code="QL_WEB_AUTH_FAILED", mark_degraded=False)


# ---------------------------------------------------------------------------
# Public OpenAPI Methods
# ---------------------------------------------------------------------------


async def list_envs(
    endpoint_id: int | None = None,
    env_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    if env_id is not None:
        data = await _open_request(creds, "GET", f"/open/envs/{int(env_id)}", client=client)
        return [dict(data)] if isinstance(data, dict) and data else []
    data = await _open_request(creds, "GET", "/open/envs", client=client)
    if isinstance(data, dict):
        data = data.get("data") or []
    return [dict(item) for item in (data or []) if isinstance(item, dict)]


async def env_by_name(
    endpoint_id: int | None,
    name: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    rows = await list_envs(endpoint_id, client=client)
    return [row for row in rows if str(row.get("name") or "") == name]


async def save_env(
    endpoint_id: int | None,
    name: str,
    value: str,
    remarks: str = "",
    env_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    creds = await _load_creds(endpoint_id)
    clean_val = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if env_id is not None:
        row_obj = {"id": int(env_id), "name": name, "value": clean_val, "remarks": remarks}
        try:
            return (
                await _open_request(
                    creds,
                    "PUT",
                    "/open/envs",
                    json_body=[row_obj],
                    client=client,
                )
                or {}
            )
        except QingLongError as exc:
            if exc.code in ("QL_CONNECT_ERROR", "QL_AUTH_FAILED", "QL_REDIRECT_BLOCKED"):
                raise
            return (
                await _open_request(
                    creds,
                    "PUT",
                    "/open/envs",
                    json_body=row_obj,
                    client=client,
                )
                or {}
            )
    return (
        await _open_request(
            creds,
            "POST",
            "/open/envs",
            json_body=[{"name": name, "value": clean_val, "remarks": remarks}],
            client=client,
        )
        or {}
    )


async def delete_env(
    endpoint_id: int | None,
    env_ids: int | Iterable[int],
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    creds = await _load_creds(endpoint_id)
    if isinstance(env_ids, int):
        ids = [int(env_ids)]
    else:
        ids = [int(i) for i in env_ids]
    if not ids:
        return {}
    return await _open_request(creds, "DELETE", "/open/envs", json_body=ids, client=client) or {}


async def list_crons(
    endpoint_id: int | None = None,
    page_size: int = 200,
    max_items: int = 5000,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    out: list[dict[str, Any]] = []
    page = 1
    size = max(1, min(int(page_size), 500))
    while len(out) < max_items:
        data = await _open_request(
            creds,
            "GET",
            "/open/crons",
            params={"page": page, "size": size},
            timeout=_TIMEOUT_LONG,
            client=client,
        )
        if isinstance(data, list):
            out.extend(dict(c) for c in data if isinstance(c, dict))
            break
        items = (data or {}).get("data") or [] if isinstance(data, dict) else []
        total = int((data or {}).get("total") or 0) if isinstance(data, dict) else 0
        out.extend(dict(c) for c in items if isinstance(c, dict))
        if not items or (total > 0 and len(out) >= total) or len(items) < size and total == 0:
            break
        page += 1
    return out[:max_items]


async def get_cron(
    endpoint_id: int | None,
    cron_id: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _open_request(creds, "GET", f"/open/crons/{int(cron_id)}", client=client)
    return dict(data) if isinstance(data, dict) else {}


async def update_cron(
    endpoint_id: int | None,
    cron_row: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    data = await _open_request(creds, "PUT", "/open/crons", json_body=cron_row, client=client)
    return dict(data) if isinstance(data, dict) else {}


async def run_crons(
    endpoint_id: int | None,
    cron_ids: int | Iterable[int],
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    creds = await _load_creds(endpoint_id)
    ids = [int(cron_ids)] if isinstance(cron_ids, int) else [int(i) for i in cron_ids]
    if not ids:
        return {}
    return await _open_request(creds, "PUT", "/open/crons/run", json_body=ids, client=client) or {}


async def stop_crons(
    endpoint_id: int | None,
    cron_ids: int | Iterable[int],
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    creds = await _load_creds(endpoint_id)
    ids = [int(cron_ids)] if isinstance(cron_ids, int) else [int(i) for i in cron_ids]
    if not ids:
        return {}
    return await _open_request(creds, "PUT", "/open/crons/stop", json_body=ids, client=client) or {}


# ---------------------------------------------------------------------------
# Public Web API Log Helpers
# ---------------------------------------------------------------------------


def _validate_safe_log_path(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned or "\\" in cleaned or cleaned.startswith("/"):
        raise QingLongError("非法的青龙日志路径", code="QL_INVALID_LOG_PATH", status_code=400, mark_degraded=False)
    lowered = cleaned.lower()
    if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered:
        raise QingLongError("非法的青龙日志路径", code="QL_INVALID_LOG_PATH", status_code=400, mark_degraded=False)
    parts = [p for p in cleaned.split("/") if p != ""]
    if not parts or any(part in (".", "..") for part in parts):
        raise QingLongError("非法的青龙日志路径", code="QL_INVALID_LOG_PATH", status_code=400, mark_degraded=False)
    return "/".join(quote(part, safe="-_.~") for part in parts)


async def list_logs(
    endpoint_id: int | None = None,
    path: str = "",
    search: str = "",
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    creds = await _load_creds(endpoint_id)
    ts_ms = int(time.time() * 1000)
    return await _web_request(
        creds,
        "GET",
        "/api/logs",
        params={"t": ts_ms, "path": path, "searchValue": search},
        client=client,
    )


async def get_log_content(
    endpoint_id: int | None,
    file_path: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> str:
    safe_path = _validate_safe_log_path(file_path)
    creds = await _load_creds(endpoint_id)
    ts_ms = int(time.time() * 1000)
    data = await _web_request(
        creds,
        "GET",
        f"/api/logs/{safe_path}",
        params={"t": ts_ms},
        client=client,
    )
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        return str(data.get("content") or data.get("data") or "")
    return "" if data is None else str(data)


# ---------------------------------------------------------------------------
# Connectivity Check
# ---------------------------------------------------------------------------


async def check_endpoint(
    endpoint_id: int,
    *,
    client: httpx.AsyncClient | None = None,
    persist_state: bool = True,
) -> EndpointCheckOutcome:
    t0 = time.perf_counter()
    try:
        creds = await _load_creds(endpoint_id)
    except QingLongError as exc:
        status: Literal["active", "degraded", "standby", "disabled"] = "degraded"
        if exc.code == "ENDPOINT_DISABLED":
            status = "disabled"
        elif exc.code == "ENDPOINT_STANDBY":
            status = "standby"
        return EndpointCheckOutcome(
            ok=False,
            status=status,
            latency_ms=None,
            message=exc.message,
        )

    try:
        crons_data = await _open_request(
            creds,
            "GET",
            "/open/crons",
            params={"page": 1, "size": 1},
            client=client,
        )
        envs_data = await _open_request(creds, "GET", "/open/envs", client=client)
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))

        if isinstance(crons_data, list):
            crons_count = len(crons_data)
        elif isinstance(crons_data, dict):
            crons_count = int(crons_data.get("total") or len(crons_data.get("data") or []))
        else:
            crons_count = 0

        if isinstance(envs_data, dict):
            envs_list = envs_data.get("data") or []
        elif isinstance(envs_data, list):
            envs_list = envs_data
        else:
            envs_list = []
        envs_count = len(envs_list)

        msg = f"连接成功（OpenAPI · {envs_count} 变量 / {crons_count} 任务 · {latency_ms}ms）"
        if persist_state:
            await _record_endpoint_state(creds.id, "active", msg)
        return EndpointCheckOutcome(
            ok=True,
            status="active",
            latency_ms=latency_ms,
            message=msg,
            envs_count=envs_count,
            crons_count=crons_count,
        )
    except QingLongError as exc:
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        target_status: Literal["active", "degraded", "standby", "disabled"] = (
            "standby" if exc.code == "ENDPOINT_STANDBY" else "degraded"
        )
        if persist_state:
            await _record_endpoint_state(creds.id, target_status, exc.message)
        return EndpointCheckOutcome(
            ok=False,
            status=target_status,
            latency_ms=latency_ms,
            message=exc.message,
        )


def get_config_lock(endpoint_id: int) -> asyncio.Lock:
    """Dedicated lock for config.sh read-modify-write so it never deadlocks with token refresh."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, int(endpoint_id))
    lock = _config_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _config_locks[key] = lock
    return lock


def update_config_sh_export(
    content: str,
    env_name: str,
    ref: str,
    *,
    action: Literal["add", "remove"] = "add",
    comment: str = "",
) -> tuple[str, bool]:
    """Update an `export ENV_NAME="..."` line in QingLong config.sh using `@` delimiter.

    Returns (new_content, changed). Does NOT touch `/open/envs`.
    """
    import re

    clean_env = env_name.strip()
    clean_ref = ref.strip()
    if not clean_env or not clean_ref:
        return content, False

    pattern = re.compile(
        rf'^(?P<indent>[ \t]*)export[ \t]+{re.escape(clean_env)}=(?P<quote>["\']?)(?P<val>.*?)(?P=quote)[ \t]*$'
    )
    eol = "\r\n" if "\r\n" in content else "\n"
    lines = content.splitlines()
    found_idx: int | None = None
    for idx, line in enumerate(lines):
        if pattern.match(line):
            found_idx = idx
            break

    if found_idx is not None:
        m = pattern.match(lines[found_idx])
        assert m is not None
        indent = m.group("indent")
        raw_val = m.group("val").strip()
        items = [part.strip() for part in raw_val.split("@") if part.strip()]
        if action == "add":
            if clean_ref in items:
                return content, False
            items.append(clean_ref)
        else:
            new_items = [part for part in items if part != clean_ref]
            if len(new_items) == len(items):
                return content, False
            items = new_items
        new_val = "@".join(items)
        lines[found_idx] = f'{indent}export {clean_env}="{new_val}"'
        trailing = eol if content.endswith(("\n", "\r\n")) else ""
        return eol.join(lines) + trailing, True

    if action == "remove":
        return content, False

    new_block: list[str] = []
    if lines and lines[-1].strip() != "":
        new_block.append("")
    if comment.strip():
        new_block.append(f"# {comment.strip()}")
    new_block.append(f'export {clean_env}="{clean_ref}"')
    joined = eol.join(lines + new_block) + eol
    return joined, True


async def read_config_sh(
    endpoint_id: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> str:
    creds = await _load_creds(endpoint_id)
    data = await _open_request(
        creds,
        "GET",
        "/open/configs/config.sh",
        client=client,
    )
    if isinstance(data, str):
        return data
    if isinstance(data, dict) and isinstance(data.get("content"), str):
        return data["content"]
    return str(data or "")


async def save_config_sh(
    endpoint_id: int,
    content: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> None:
    creds = await _load_creds(endpoint_id)
    await _open_request(
        creds,
        "POST",
        "/open/configs/save",
        json_body={"name": "config.sh", "content": content},
        client=client,
    )


async def sync_env_ref(
    endpoint_id: int | None,
    env_name: str,
    ref: str,
    *,
    action: Literal["add", "remove"] = "add",
    comment: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Safely add or remove a ref inside a QingLong OpenAPI /open/envs variable (joined with '@')."""
    clean_name = (env_name or "").strip()
    clean_ref = (ref or "").strip()
    if not clean_name or not clean_ref:
        return False, "缺少环境变量名或账号标识"

    # Use get_config_lock (separate from get_endpoint_lock used by _get_openapi_token) to avoid self-deadlock
    lock = get_config_lock(endpoint_id)
    async with lock:
        try:
            matches = await env_by_name(endpoint_id, clean_name, client=client)
            existing = matches[0] if matches else None
            cur_val = str(existing.get("value") or "").strip() if existing else ""
            existing_id = int(existing["id"]) if existing and existing.get("id") is not None else None
            parts = [p.strip() for p in cur_val.split("@") if p.strip()]
            if action == "add":
                if clean_ref not in parts:
                    parts.append(clean_ref)
                new_val = "@".join(parts)
                await save_env(
                    endpoint_id,
                    clean_name,
                    new_val,
                    remarks=comment or (str(existing.get("remarks") or "") if existing else ""),
                    env_id=existing_id,
                    client=client,
                )
                return True, f"已同步至青龙环境变量 {clean_name}"
            else:
                new_parts = [p for p in parts if p != clean_ref]
                if not existing:
                    return True, f"青龙环境变量 {clean_name} 不存在，无需移除"
                if not new_parts:
                    for row in matches:
                        if row.get("id") is not None:
                            await delete_env(endpoint_id, int(row["id"]), client=client)
                    return True, f"已从青龙环境变量移除并清理 {clean_name}"
                await save_env(
                    endpoint_id,
                    clean_name,
                    "@".join(new_parts),
                    remarks=comment or str(existing.get("remarks") or ""),
                    env_id=existing_id,
                    client=client,
                )
                return True, f"已从青龙环境变量 {clean_name} 移除该账号"
        except QingLongError as exc:
            return False, f"青龙环境变量同步失败：{exc.message}"


async def sync_config_sh_ref(
    endpoint_id: int,
    env_name: str,
    ref: str,
    *,
    action: Literal["add", "remove"] = "add",
    comment: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Atomically read-modify-write `config.sh` under per-endpoint lock.

    Returns (ok, human_message). Never raises on upstream errors.
    """
    lock = get_config_lock(endpoint_id)
    async with lock:
        try:
            current = await read_config_sh(endpoint_id, client=client)
            updated, changed = update_config_sh_export(
                current,
                env_name,
                ref,
                action=action,
                comment=comment,
            )
            if not changed:
                verb = "已存在" if action == "add" else "不存在"
                return True, f"config.sh 中 {env_name} {verb} {ref}，无需修改"
            await save_config_sh(endpoint_id, updated, client=client)
            verb = "已追加至" if action == "add" else "已移除自"
            return True, f"{verb} config.sh：{env_name} ({ref})"
        except QingLongError as exc:
            return False, f"同步 config.sh 失败：{exc.message}"
        except Exception as exc:
            return False, f"同步 config.sh 异常：{type(exc).__name__}"


def write_config_sh_export_exact(
    content: str,
    env_name: str,
    exact_value: str,
    *,
    comment: str = "",
) -> tuple[str, bool]:
    """Replace or insert `export ENV_NAME=...` with the exact aggregated value.

    Removes the export line when `exact_value` is empty. Uses ANSI-C `$'...'` quoting
    when `exact_value` contains newlines (e.g., YYB_SERVER).
    """
    import re

    clean_env = env_name.strip()
    if not clean_env:
        return content, False

    pattern = re.compile(
        rf'^(?P<indent>[ \t]*)export[ \t]+{re.escape(clean_env)}=\$?(?P<quote>["\']?)(?P<val>.*?)(?P=quote)[ \t]*$'
    )
    eol = "\r\n" if "\r\n" in content else "\n"
    lines = content.splitlines()
    found_idx: int | None = None
    for idx, line in enumerate(lines):
        if pattern.match(line):
            found_idx = idx
            break

    if not exact_value:
        if found_idx is None:
            return content, False
        lines.pop(found_idx)
        trailing = eol if content.endswith(("\n", "\r\n")) else ""
        return eol.join(lines) + trailing, True

    export_line = build_inject_export_line(clean_env, exact_value)
    if found_idx is not None:
        if lines[found_idx].strip() == export_line.strip():
            return content, False
        m = pattern.match(lines[found_idx])
        indent = m.group("indent") if m else ""
        lines[found_idx] = f"{indent}{export_line}"
        trailing = eol if content.endswith(("\n", "\r\n")) else ""
        return eol.join(lines) + trailing, True

    new_block: list[str] = []
    if lines and lines[-1].strip() != "":
        new_block.append("")
    if comment.strip():
        new_block.append(f"# {comment.strip()}")
    new_block.append(export_line)
    return eol.join(lines + new_block) + eol, True


async def sync_config_sh_exact(
    endpoint_id: int,
    env_name: str,
    exact_value: str,
    *,
    comment: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Atomically write exact aggregated value to QingLong config.sh under per-endpoint lock."""
    lock = get_config_lock(endpoint_id)
    async with lock:
        try:
            current = await read_config_sh(endpoint_id, client=client)
            updated, changed = write_config_sh_export_exact(
                current, env_name, exact_value, comment=comment
            )
            if not changed:
                return True, f"config.sh 中 {env_name} 已是最新状态"
            await save_config_sh(endpoint_id, updated, client=client)
            return True, (
                f"已更新 config.sh：{env_name}"
                if exact_value
                else f"已清理 config.sh：{env_name}"
            )
        except QingLongError as exc:
            return False, f"同步 config.sh 失败：{exc.message}"
        except Exception as exc:
            return False, f"同步 config.sh 异常：{type(exc).__name__}"


def build_yyb_account_names_value(pairs: Iterable[tuple[str, str]]) -> str:
    """Build sanitized `ref=name;ref2=name2` string for YYB_ACCOUNT_NAMES in config.sh."""
    seen: set[str] = set()
    parts: list[str] = []
    for raw_ref, raw_name in pairs:
        ref = (raw_ref or "").strip()
        name = (raw_name or "").strip()
        if not ref or not name or ref in seen:
            continue
        # Strip characters that could break `;`-delimited `k=v` parsing or shell quoting
        for bad in (";", "=", "\r", "\n", '"', "'", "$", "`"):
            name = name.replace(bad, " ")
        name = " ".join(name.split())[:40]
        if not name:
            continue
        seen.add(ref)
        parts.append(f"{ref}={name}")
    return ";".join(parts)


def _load_yyb_account_names_sync(ql_endpoint_id: int | None) -> tuple[list[int], str]:
    import json
    from app.models import UserBoundAccount

    with core_db.SessionLocal() as db:
        if ql_endpoint_id is not None:
            ep = db.get(ServiceEndpoint, ql_endpoint_id)
            ep_ids = [ep.id] if (ep is not None and ep.kind == "qinglong" and ep.enabled) else []
        else:
            ep_ids = list(
                db.scalars(
                    select(ServiceEndpoint.id).where(
                        ServiceEndpoint.kind == "qinglong",
                        ServiceEndpoint.enabled.is_(True),
                    )
                ).all()
            )
        if not ep_ids:
            return [], ""

        rows = db.scalars(
            select(UserBoundAccount)
            .where(UserBoundAccount.channel == "yyb")
            .order_by(UserBoundAccount.id.asc())
        ).all()
        pairs: list[tuple[str, str]] = []
        for acct in rows:
            display = (acct.remark or "").strip() or (acct.nickname or "").strip()
            if not display:
                continue
            ref = (acct.external_ref or "").strip()
            if ref:
                pairs.append((ref, display))
            if acct.meta_json:
                try:
                    meta = json.loads(acct.meta_json)
                    if isinstance(meta, dict) and meta.get("yyb_id") is not None:
                        yyb_id_str = str(meta["yyb_id"]).strip()
                        if yyb_id_str and yyb_id_str != ref:
                            pairs.append((yyb_id_str, display))
                except ValueError:
                    pass
        return ep_ids, build_yyb_account_names_value(pairs)


async def sync_yyb_account_names_to_ql(
    ql_endpoint_id: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Best-effort sync of `export YYB_ACCOUNT_NAMES="ref=name;..."` to QingLong config.sh.

    Keeps activity variables (`antakidscny_wxid`, `nfsqsxs_wxid`, etc.) untouched and pure so
    legacy multi-account separators (`@`, newline, `&`) never break.
    """
    try:
        ep_ids, exact_value = await run_in_db(lambda _db: _load_yyb_account_names_sync(ql_endpoint_id))
        if not ep_ids:
            return
        for ep_id in ep_ids:
            try:
                await sync_config_sh_exact(
                    ep_id,
                    "YYB_ACCOUNT_NAMES",
                    exact_value,
                    comment="TaskDeck 账号备注/昵称映射（供脚本日志显示，勿手动修改）",
                    client=client,
                )
            except Exception:
                pass
    except Exception:
        pass


async def sync_env_exact(
    endpoint_id: int | None,
    env_name: str,
    exact_value: str,
    *,
    comment: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Atomically write exact aggregated value to QingLong /open/envs under per-endpoint lock."""
    clean_name = (env_name or "").strip()
    if not clean_name:
        return False, "缺少环境变量名"
    # Use get_config_lock (separate from get_endpoint_lock used by _get_openapi_token) to avoid self-deadlock
    lock = get_config_lock(endpoint_id)
    async with lock:
        try:
            matches = await env_by_name(endpoint_id, clean_name, client=client)
            existing = matches[0] if matches else None
            existing_id = int(existing["id"]) if existing and existing.get("id") is not None else None
            if not exact_value:
                deleted_any = False
                for row in matches:
                    if row.get("id") is not None:
                        await delete_env(endpoint_id, int(row["id"]), client=client)
                        deleted_any = True
                if deleted_any:
                    return True, f"已清理青龙环境变量 {clean_name}"
                return True, f"青龙环境变量 {clean_name} 无需清理"
            await save_env(
                endpoint_id,
                clean_name,
                exact_value,
                remarks=comment or (str(existing.get("remarks") or "") if existing else ""),
                env_id=existing_id,
                client=client,
            )
            return True, f"已更新青龙环境变量 {clean_name}"
        except QingLongError as exc:
            return False, f"青龙环境变量同步失败：{exc.message}"


check_connection = check_endpoint

# ---------------------------------------------------------------------------
# Per-activity command isolation (pre_run_command / post_run_command)
# ---------------------------------------------------------------------------

_ISO_START = "# taskdeck:isolated:start"
_ISO_MAIN_START = "# taskdeck:main:start"
_ISO_MAIN_END = "# taskdeck:main:end"
_ISO_END = "# taskdeck:isolated:end"


def derive_server_prefix(base_url: str | None) -> str:
    """Derive host:port prefix from an endpoint base_url without hardcoding."""
    raw = (base_url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    return raw.split("/", 1)[0].strip()


def build_yyb_server_lines(refs: Iterable[str], server_prefix: str) -> str:
    """Build deduplicated newline-separated `prefix@external_ref` lines for YYB_SERVER."""
    prefix = derive_server_prefix(server_prefix)
    seen: set[str] = set()
    lines: list[str] = []
    for raw_ref in refs:
        ref = (raw_ref or "").strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        lines.append(f"{prefix}@{ref}" if prefix else ref)
    return "\n".join(lines)


def format_account_refs_value(
    refs: Iterable[str],
    *,
    fmt: str = "at",
    server_prefix: str = "",
) -> str:
    """Aggregate deduplicated bound account refs according to `inject_format`.

    Supported formats:
      - 'server_lines': newline-separated `{server_prefix}@{external_ref}`
      - 'at': `@`-joined `{external_ref}`
      - 'lines': newline-separated `{external_ref}`
      - 'comma': `,`-joined `{external_ref}`
    """
    seen: set[str] = set()
    deduped: list[str] = []
    for raw in refs:
        val = (raw or "").strip()
        if not val or val in seen:
            continue
        seen.add(val)
        deduped.append(val)
    if not deduped:
        return ""
    if fmt == "server_lines":
        return build_yyb_server_lines(deduped, server_prefix)
    if fmt == "lines":
        return "\n".join(deduped)
    if fmt == "comma":
        return ",".join(deduped)
    return "@".join(deduped)


def build_inject_export_line(var_name: str, value: str) -> str:
    """Emit a safe same-shell export line.

    Uses ANSI-C `$'...'` quoting for multiline values and always double-quotes
    single-line values (`export VAR="value"`) with shell-special characters escaped,
    matching QingLong `config.sh` conventions.
    """
    clean_var = (var_name or "").strip()
    if not clean_var:
        return ""
    if "\n" in value:
        escaped = value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
        return f"export {clean_var}=$'{escaped}'"
    escaped_dq = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return f'export {clean_var}="{escaped_dq}"'


def render_command_placeholders(
    template: str,
    *,
    project_key: str = "",
    env_name: str = "",
    yyb_account_ref: str = "",
    yyb_server_lines: str = "",
    endpoint_url: str = "",
    ql_endpoint_id: int | str = "",
) -> str:
    """Safely substitute supported TaskDeck placeholders without breaking shell braces."""
    replacements = {
        "{project_key}": str(project_key or ""),
        "{env_name}": str(env_name or ""),
        "{yyb_account_ref}": str(yyb_account_ref or ""),
        "{yyb_server_lines}": str(yyb_server_lines or ""),
        "{endpoint_url}": str(endpoint_url or ""),
        "{ql_endpoint_id}": str(ql_endpoint_id if ql_endpoint_id is not None else ""),
    }
    out = template
    for token, value in replacements.items():
        if token in out:
            out = out.replace(token, value)
    return out


def strip_wrapped_cron_command(command: str) -> str:
    """Extract the original main command if previously wrapped by TaskDeck."""
    if _ISO_MAIN_START in command and _ISO_MAIN_END in command:
        start = command.index(_ISO_MAIN_START) + len(_ISO_MAIN_START)
        end = command.index(_ISO_MAIN_END, start)
        return command[start:end].strip()
    return command.strip()


PROTECTED_TASK_VAR_NAMES: frozenset[str] = frozenset(
    {
        "YYB_API_KEY",
        "YYB_PROTOCOL_TOKEN",
        "TTOCR_APPKEY",
        "MI_COMMUNITY_NOTIFY",
    }
)


def is_protected_task_var(name: str | None) -> bool:
    """Return True if variable name is a protected global secret or Daidai reserved var."""
    upper = (name or "").strip().upper()
    if not upper:
        return False
    return upper in PROTECTED_TASK_VAR_NAMES or upper.startswith("DAIDAI_")


def find_protected_task_env_vars(raw: str | None) -> list[str]:
    """Return any protected variable names found in multiline KEY=VALUE task_env_overrides."""
    found: list[str] = []
    for key, _ in parse_task_env_overrides(raw, skip_protected=False):
        if is_protected_task_var(key) and key not in found:
            found.append(key)
    return found


def parse_task_env_overrides(
    raw: str | None,
    *,
    skip_protected: bool = True,
) -> list[tuple[str, str]]:
    """Parse multiline KEY=VALUE pairs safely for per-task environment overrides."""
    import re

    if not raw:
        return []
    key_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    pairs: list[tuple[str, str]] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if (len(val) >= 2) and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key_re.match(key):
            if skip_protected and is_protected_task_var(key):
                continue
            pairs.append((key, val))
    return pairs


def mask_env_overrides_for_log(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Return a log-safe mapping masking secrets/tokens/keys."""
    sensitive = ("KEY", "TOKEN", "SECRET", "PASSWORD", "COOKIE")
    masked: dict[str, str] = {}
    for k, v in pairs:
        upper = k.upper()
        if any(tok in upper for tok in sensitive):
            masked[k] = f"{v[:3]}***{v[-2:]}" if len(v) > 6 else "***"
        else:
            masked[k] = v
    return masked


def build_wrapped_cron_command(
    main_command: str,
    *,
    task_env_overrides: str | None = None,
    pre_run_command: str | None = None,
    post_run_command: str | None = None,
    pre_run_fail_abort: bool = True,
) -> str:
    """Wrap a QingLong cron command with same-shell env exports and idempotent pre/post hooks.

    NOTE: Uses `{ ...; }` instead of subshell `( ... )` so `export` statements in
    `pre_run_command` and `task_env_overrides` persist directly into `main_command`.
    """
    import shlex

    clean_main = strip_wrapped_cron_command(main_command)
    env_pairs = parse_task_env_overrides(task_env_overrides)
    pre = (pre_run_command or "").strip()
    post = (post_run_command or "").strip()
    if not env_pairs and not pre and not post:
        return clean_main

    lines: list[str] = [_ISO_START, "__td_rc=0"]
    if env_pairs:
        lines.append("# task_env_overrides (same-shell)")
        for key, val in env_pairs:
            lines.append(f"export {key}={shlex.quote(val)}")

    if pre:
        lines.append("# pre_run_command (same-shell)")
        if pre_run_fail_abort:
            lines.extend(
                [
                    "if ! {",
                    pre,
                    "; }; then",
                    "  __td_rc=$?",
                    '  echo "[taskdeck] pre_run_command failed (rc=$__td_rc), aborting main task"',
                    "else",
                    _ISO_MAIN_START,
                    clean_main,
                    _ISO_MAIN_END,
                    "  __td_rc=$?",
                    "fi",
                ]
            )
        else:
            lines.extend(
                [
                    "{",
                    pre,
                    '; } || echo "[taskdeck] pre_run_command failed (rc=$?), continuing"',
                    _ISO_MAIN_START,
                    clean_main,
                    _ISO_MAIN_END,
                    "__td_rc=$?",
                ]
            )
    else:
        lines.extend(
            [
                _ISO_MAIN_START,
                clean_main,
                _ISO_MAIN_END,
                "__td_rc=$?",
            ]
        )

    if post:
        lines.extend(
            [
                "# post_run_command (same-shell)",
                "{",
                post,
                '; } || echo "[taskdeck] post_run_command failed (rc=$?)"',
            ]
        )

    lines.append('exit "$__td_rc"')
    lines.append(_ISO_END)
    return "\n".join(lines)


_WRITABLE_CRON_FIELDS = (
    "id",
    "name",
    "command",
    "schedule",
    "labels",
    "sub_id",
    "extra_schedules",
    "task_before",
    "task_after",
    "pre_command",
    "post_command",
    "allow_multiple_instances",
    "work_dir",
)


def _pick_writable_cron_payload(cron_row: dict[str, Any]) -> dict[str, Any]:
    """Filter a GET /open/crons row down to fields accepted by PUT /open/crons."""
    out: dict[str, Any] = {}
    for key in _WRITABLE_CRON_FIELDS:
        if key in cron_row:
            out[key] = cron_row[key]
    return out


async def apply_cron_command_isolation(
    endpoint_id: int | None,
    cron_row: dict[str, Any],
    *,
    task_env_overrides: str | None = None,
    pre_run_command: str | None = None,
    post_run_command: str | None = None,
    pre_run_fail_abort: bool = True,
    context: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Apply same-shell env overrides and pre/post isolation commands to a QingLong cron task.

    Prefers native `task_before`/`task_after` (QingLong >= 2.17) or `pre_command`/`post_command`
    so the task's `command` stays clean; falls back to an idempotent same-shell wrapper otherwise.
    """
    import shlex

    ctx = context or {}
    env_rendered = (
        render_command_placeholders(task_env_overrides, **ctx).strip()
        if task_env_overrides and task_env_overrides.strip()
        else ""
    )
    pre_rendered = (
        render_command_placeholders(pre_run_command, **ctx).strip()
        if pre_run_command and pre_run_command.strip()
        else ""
    )
    post_rendered = (
        render_command_placeholders(post_run_command, **ctx).strip()
        if post_run_command and post_run_command.strip()
        else ""
    )

    updated_row = _pick_writable_cron_payload(cron_row)
    has_task_before_after = "task_before" in cron_row or "task_after" in cron_row
    has_pre_post = "pre_command" in cron_row or "post_command" in cron_row

    if has_task_before_after:
        before_parts: list[str] = []
        if env_rendered:
            for key, val in parse_task_env_overrides(env_rendered):
                before_parts.append(f"export {key}={shlex.quote(val)}")
        if pre_rendered:
            before_parts.append(pre_rendered)
        updated_row["task_before"] = "\n".join(before_parts) or None
        updated_row["task_after"] = post_rendered or None
    elif not env_rendered and has_pre_post:
        updated_row["pre_command"] = pre_rendered
        updated_row["post_command"] = post_rendered
    else:
        orig_cmd = str(updated_row.get("command") or "")
        updated_row["command"] = build_wrapped_cron_command(
            orig_cmd,
            task_env_overrides=env_rendered or None,
            pre_run_command=pre_rendered or None,
            post_run_command=post_rendered or None,
            pre_run_fail_abort=pre_run_fail_abort,
        )

    lock = get_config_lock(int(endpoint_id or 0))
    async with lock:
        return await update_cron(endpoint_id, updated_row, client=client)
