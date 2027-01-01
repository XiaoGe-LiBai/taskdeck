"""Async Daidai Panel (呆呆面板) API client with HKDF credential degradation, SSRF guard, and per-endpoint lock.

API prefix: `<base_url>/api/...` (verified against live Daidai Panel v4.1.2).
Auth priority:
  1. Static Bearer token (`integration_token` — platform/personal token)
  2. Open API App credentials (`client_id` = app_key, `client_secret` = app_secret -> POST /api/open-api/token)
  3. Web Login fallback (`username`, `password` -> POST /api/auth/login)
"""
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
from app.core.ssrf import validate_endpoint_url
from app.models import ServiceEndpoint

_TIMEOUT_DEFAULT = httpx.Timeout(connect=3.0, read=15.0, write=10.0, pool=5.0)
_DEFAULT_TOKEN_TTL = 7200
_TOKEN_REFRESH_MARGIN = 120

_ep_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_token_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
_openapi_tokens: dict[int, tuple[str, float]] = {}
_web_tokens: dict[int, tuple[str, float]] = {}


def _get_token_lock(endpoint_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = (id(loop), endpoint_id)
    lock = _token_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _token_locks[key] = lock
    return lock


class DaidaiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "DAIDAI_ERROR",
        status_code: int = 502,
        mark_degraded: bool = True,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.mark_degraded = mark_degraded


@dataclass(frozen=True)
class _DaidaiCreds:
    id: int
    name: str
    base_url: str
    enabled: bool
    status: str
    client_id: str | None
    client_secret: str | None
    username: str | None
    password: str | None
    integration_token: str | None


@dataclass(frozen=True)
class EndpointCheckOutcome:
    ok: bool
    status: Literal["active", "degraded", "standby", "disabled"]
    latency_ms: int | None
    message: str
    envs_count: int | None = None
    crons_count: int | None = None


def _api_base(base_url: str) -> str:
    url = base_url.rstrip("/")
    return url if url.endswith("/api") else f"{url}/api"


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
            ep.status = status
            ep.last_check = utc_iso()
            ep.last_message = (message or "")[:255]

    await run_in_db(_write)


async def _load_creds(endpoint_id: int | None = None) -> _DaidaiCreds:
    def _read(db) -> tuple[_DaidaiCreds | None, str | None, str | None]:
        ep: ServiceEndpoint | None
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is not None and ep.kind != "daidai":
                return None, "DAIDAI_ENDPOINT_INVALID", "指定节点不是呆呆面板（daidai）"
        else:
            ep = db.scalar(
                select(ServiceEndpoint)
                .where(ServiceEndpoint.kind == "daidai", ServiceEndpoint.enabled.is_(True))
                .order_by(ServiceEndpoint.is_default.desc(), ServiceEndpoint.sort_order.asc(), ServiceEndpoint.id.asc())
                .limit(1)
            )
        if ep is None:
            return None, "DAIDAI_STANDBY", "呆呆面板节点尚未配置"
        if not ep.enabled or ep.status == "disabled":
            return None, "DAIDAI_DISABLED", f"呆呆面板节点「{ep.name}」已停用"
        clean_url = (ep.base_url or "").strip()
        if not clean_url:
            return None, "DAIDAI_STANDBY", f"呆呆面板节点「{ep.name}」未配置地址"
        try:
            validate_endpoint_url(clean_url)
        except ValueError as exc:
            return None, "DAIDAI_URL_INVALID", f"呆呆面板节点地址不合法：{exc}"
        fields, mismatched = decrypt_endpoint_fields(
            {
                "client_id": ep.client_id_enc,
                "client_secret": ep.client_secret_enc,
                "username": ep.username_enc,
                "password": ep.password_enc,
                "integration_token": ep.integration_token_enc,
            }
        )
        if mismatched:
            return None, "KEY_MISMATCH", "节点凭据密钥不匹配，请重新录入"
        return (
            _DaidaiCreds(
                id=ep.id,
                name=ep.name,
                base_url=ep.base_url.rstrip("/"),
                enabled=bool(ep.enabled),
                status=ep.status,
                client_id=fields.get("client_id"),
                client_secret=fields.get("client_secret"),
                username=fields.get("username"),
                password=fields.get("password"),
                integration_token=fields.get("integration_token"),
            ),
            None,
            None,
        )

    creds, err_code, err_msg = await run_in_db(_read)
    if creds is None:
        raise DaidaiError(
            err_msg or "呆呆面板节点不可用",
            code=err_code or "DAIDAI_UNAVAILABLE",
            status_code=503,
            mark_degraded=err_code == "KEY_MISMATCH",
        )
    return creds


def _safe_json(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}
    except Exception:
        return {}


async def _get_token(
    creds: _DaidaiCreds,
    client: httpx.AsyncClient,
    *,
    force_refresh: bool = False,
) -> str:
    # 1) Static Bearer token (platform / personal token)
    if creds.integration_token:
        return creds.integration_token.strip()

    now = time.monotonic()
    api = _api_base(creds.base_url)

    # 2) Open API app_key + app_secret
    if creds.client_id and creds.client_secret:
        if not force_refresh:
            cached = _openapi_tokens.get(creds.id)
            if cached and cached[1] > now:
                return cached[0]
        async with _get_token_lock(creds.id):
            now = time.monotonic()
            if not force_refresh:
                cached = _openapi_tokens.get(creds.id)
                if cached and cached[1] > now:
                    return cached[0]
            try:
                resp = await client.post(
                    f"{api}/open-api/token",
                    json={"app_key": creds.client_id, "app_secret": creds.client_secret},
                )
            except httpx.HTTPError as exc:
                raise DaidaiError(f"连接呆呆面板失败：{exc}", code="DAIDAI_CONNECT_ERROR") from exc
            body = _safe_json(resp)
            if resp.status_code >= 400:
                msg = str(body.get("error") or body.get("message") or f"HTTP {resp.status_code}")
                raise DaidaiError(f"呆呆面板 Open API 鉴权失败：{msg}", code="DAIDAI_AUTH_FAILED", status_code=401)
            data = body.get("data") if isinstance(body.get("data"), dict) else body
            token = str(data.get("access_token") or "").strip()
            if not token:
                raise DaidaiError("呆呆面板 Open API 未返回 access_token", code="DAIDAI_AUTH_FAILED", status_code=401)
            ttl = int(data.get("expires_in") or _DEFAULT_TOKEN_TTL)
            _openapi_tokens[creds.id] = (token, now + max(60, ttl - _TOKEN_REFRESH_MARGIN))
            return token

    # 3) Web login fallback
    if creds.username and creds.password:
        if not force_refresh:
            cached = _web_tokens.get(creds.id)
            if cached and cached[1] > now:
                return cached[0]
        try:
            resp = await client.post(
                f"{api}/auth/login",
                json={"username": creds.username, "password": creds.password},
            )
        except httpx.HTTPError as exc:
            raise DaidaiError(f"连接呆呆面板失败：{exc}", code="DAIDAI_CONNECT_ERROR") from exc
        body = _safe_json(resp)
        if resp.status_code >= 400:
            msg = str(body.get("error") or body.get("message") or f"HTTP {resp.status_code}")
            raise DaidaiError(f"呆呆面板登录失败：{msg}", code="DAIDAI_AUTH_FAILED", status_code=401)
        token = str(body.get("access_token") or "").strip()
        if not token:
            raise DaidaiError("呆呆面板登录未返回 access_token", code="DAIDAI_AUTH_FAILED", status_code=401)
        _web_tokens[creds.id] = (token, now + 1500)
        return token

    raise DaidaiError(
        "未配置呆呆面板凭据（请填写 Integration Token、App Key/Secret 或账号密码）",
        code="DAIDAI_MISSING_CREDS",
        status_code=400,
        mark_degraded=False,
    )


async def _authed_request(
    creds: _DaidaiCreds,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[int, dict[str, Any]]:
    api = _api_base(creds.base_url)
    url = f"{api}{path if path.startswith('/') else '/' + path}"
    async with _use_client(client) as c:
        token = await _get_token(creds, c)
        headers = {"Authorization": f"Bearer {token}"}
        try:
            resp = await c.request(method, url, params=params, json=json_body, headers=headers)
            if resp.status_code == 401 and not creds.integration_token:
                token = await _get_token(creds, c, force_refresh=True)
                headers = {"Authorization": f"Bearer {token}"}
                resp = await c.request(method, url, params=params, json=json_body, headers=headers)
        except httpx.HTTPError as exc:
            raise DaidaiError(f"呆呆面板请求失败：{exc}", code="DAIDAI_NETWORK_ERROR") from exc
        body = _safe_json(resp)
        if resp.status_code >= 400:
            msg = str(body.get("error") or body.get("message") or f"HTTP {resp.status_code}")
            raise DaidaiError(f"呆呆面板返回错误：{msg}", code="DAIDAI_API_ERROR", status_code=resp.status_code)
        return resp.status_code, body


async def check_endpoint(
    endpoint_id: int,
    *,
    client: httpx.AsyncClient | None = None,
    persist_state: bool = True,
) -> EndpointCheckOutcome:
    t0 = time.monotonic()

    async def _maybe_persist(st: Literal["active", "degraded", "standby", "disabled"], msg: str) -> None:
        if persist_state:
            await _record_endpoint_state(endpoint_id, st, msg)

    try:
        creds = await _load_creds(endpoint_id)
    except DaidaiError as exc:
        status: Literal["active", "degraded", "standby", "disabled"] = (
            "disabled"
            if exc.code == "DAIDAI_DISABLED"
            else "degraded"
            if exc.mark_degraded
            else "standby"
        )
        await _maybe_persist(status, exc.message)
        return EndpointCheckOutcome(ok=False, status=status, latency_ms=None, message=exc.message)

    try:
        validate_endpoint_url(creds.base_url)
    except Exception as exc:
        msg = f"服务地址不合法：{exc}"
        await _maybe_persist("degraded", msg)
        return EndpointCheckOutcome(ok=False, status="degraded", latency_ms=None, message=msg)

    api = _api_base(creds.base_url)
    async with _use_client(client) as c:
        try:
            h_resp = await c.get(f"{api}/health")
            if h_resp.status_code >= 400:
                raise DaidaiError(f"健康检查失败 HTTP {h_resp.status_code}")
        except Exception as exc:
            latency = int((time.monotonic() - t0) * 1000)
            msg = f"呆呆面板不可达：{exc}"
            await _maybe_persist("degraded", msg)
            return EndpointCheckOutcome(ok=False, status="degraded", latency_ms=latency, message=msg)

        version = ""
        try:
            v_resp = await c.get(f"{api}/version")
            if v_resp.status_code == 200:
                v_body = _safe_json(v_resp)
                version = str(v_body.get("version") or "").strip()
        except Exception:
            pass

        has_auth = bool(
            creds.integration_token
            or (creds.client_id and creds.client_secret)
            or (creds.username and creds.password)
        )
        if not has_auth:
            latency = int((time.monotonic() - t0) * 1000)
            ver_tag = f" v{version}" if version else ""
            msg = f"呆呆面板在线{ver_tag}（未配置凭据，处于 STANDBY 待命）"
            await _maybe_persist("standby", msg)
            return EndpointCheckOutcome(ok=False, status="standby", latency_ms=latency, message=msg)

        envs_total: int | None = None
        tasks_total: int | None = None
        envs_err: str | None = None
        tasks_err: str | None = None

        try:
            _, envs_body = await _authed_request(
                creds, "GET", "/envs", params={"page": 1, "page_size": 1}, client=c
            )
            if isinstance(envs_body.get("total"), int):
                envs_total = int(envs_body["total"])
        except DaidaiError as exc:
            envs_err = (
                "缺少 envs 权限（请在呆呆面板 Open API 应用中勾选 envs scope）"
                if exc.status_code == 403
                else exc.message
            )

        try:
            _, tasks_body = await _authed_request(
                creds, "GET", "/tasks", params={"page": 1, "page_size": 1}, client=c
            )
            if isinstance(tasks_body.get("total"), int):
                tasks_total = int(tasks_body["total"])
        except DaidaiError as exc:
            tasks_err = (
                "缺少 tasks 权限（请在呆呆面板 Open API 应用中勾选 tasks scope）"
                if exc.status_code == 403
                else exc.message
            )

        latency = int((time.monotonic() - t0) * 1000)
        ver_tag = f" v{version}" if version else ""

        if envs_err and tasks_err:
            msg = f"呆呆面板鉴权/权限异常：{envs_err}" if envs_err == tasks_err else f"envs: {envs_err}；tasks: {tasks_err}"
            await _maybe_persist("degraded", msg)
            return EndpointCheckOutcome(
                ok=False, status="degraded", latency_ms=latency, message=msg
            )

        if envs_err or tasks_err:
            parts = [f"呆呆面板部分可用{ver_tag}"]
            if envs_total is not None:
                parts.append(f"变量 {envs_total}")
            if tasks_total is not None:
                parts.append(f"任务 {tasks_total}")
            if envs_err:
                parts.append(envs_err)
            if tasks_err:
                parts.append(tasks_err)
            msg = " · ".join(parts)
            await _maybe_persist("degraded", msg)
            return EndpointCheckOutcome(
                ok=False,
                status="degraded",
                latency_ms=latency,
                message=msg,
                envs_count=envs_total,
                crons_count=tasks_total,
            )

        parts = [f"呆呆面板连接正常{ver_tag}"]
        if envs_total is not None:
            parts.append(f"变量 {envs_total}")
        if tasks_total is not None:
            parts.append(f"任务 {tasks_total}")
        msg = " · ".join(parts)
        await _maybe_persist("active", msg)
        return EndpointCheckOutcome(
            ok=True,
            status="active",
            latency_ms=latency,
            message=msg,
            envs_count=envs_total,
            crons_count=tasks_total,
        )


async def list_envs(
    endpoint_id: int | None = None,
    *,
    names: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    params: dict[str, Any] = {"all": "true"}
    if names:
        params["names"] = names
    _, body = await _authed_request(creds, "GET", "/envs", params=params, client=client)
    data = body.get("data")
    return data if isinstance(data, list) else []


async def env_by_name(
    endpoint_id: int | None,
    name: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    items = await list_envs(endpoint_id, names=name, client=client)
    for item in items:
        if str(item.get("name") or "") == name:
            return item
    return None


async def upsert_env_by_name(
    endpoint_id: int | None,
    name: str,
    value: str,
    *,
    remarks: str = "",
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    creds = await _load_creds(endpoint_id)
    payload: dict[str, Any] = {"name": name, "value": value, "enabled": True}
    if remarks:
        payload["remarks"] = remarks
    _, body = await _authed_request(creds, "PUT", "/envs/by-name", json_body=payload, client=client)
    return body


async def delete_env(
    endpoint_id: int | None,
    env_id: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> None:
    creds = await _load_creds(endpoint_id)
    await _authed_request(creds, "DELETE", f"/envs/{int(env_id)}", client=client)


async def sync_env_exact(
    endpoint_id: int | None,
    env_name: str,
    exact_value: str,
    *,
    comment: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Atomically upsert or delete an env var in Daidai Panel under per-endpoint lock."""
    clean_name = (env_name or "").strip()
    if not clean_name:
        return False, "缺少环境变量名"
    lock = get_endpoint_lock(int(endpoint_id or 0))
    async with lock:
        try:
            if not exact_value:
                existing = await env_by_name(endpoint_id, clean_name, client=client)
                if existing and existing.get("id") is not None:
                    await delete_env(endpoint_id, int(existing["id"]), client=client)
                    return True, f"已清理呆呆面板环境变量 {clean_name}"
                return True, f"呆呆面板环境变量 {clean_name} 无需清理"
            await upsert_env_by_name(
                endpoint_id, clean_name, exact_value, remarks=comment, client=client
            )
            return True, f"已同步至呆呆面板环境变量 {clean_name}"
        except DaidaiError as exc:
            return False, f"呆呆面板环境变量同步失败：{exc.message}"


async def list_tasks(
    endpoint_id: int | None = None,
    *,
    keyword: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    creds = await _load_creds(endpoint_id)
    params: dict[str, Any] = {"all": "true"}
    if keyword:
        params["keyword"] = keyword
    _, body = await _authed_request(creds, "GET", "/tasks", params=params, client=client)
    data = body.get("data")
    return data if isinstance(data, list) else []


async def update_task(
    endpoint_id: int | None,
    task_id: int,
    fields: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Partially update a Daidai Panel task via PUT /api/tasks/{id} (supports native task_before / task_after)."""
    creds = await _load_creds(endpoint_id)
    _, body = await _authed_request(
        creds, "PUT", f"/tasks/{int(task_id)}", json_body=fields, client=client
    )
    data = body.get("data")
    return dict(data) if isinstance(data, dict) else dict(body)


async def apply_task_command_isolation(
    endpoint_id: int | None,
    task_row: dict[str, Any],
    *,
    task_before: str | None = None,
    task_after: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Write native task_before / task_after directly into a Daidai Panel task."""
    tid = task_row.get("id")
    if tid is None:
        raise DaidaiError("呆呆面板任务缺少 id 字段", code="DAIDAI_TASK_INVALID", status_code=400, mark_degraded=False)
    payload: dict[str, Any] = {
        "task_before": (task_before or "").strip() or None,
        "task_after": (task_after or "").strip() or None,
    }
    lock = get_endpoint_lock(int(endpoint_id or 0))
    async with lock:
        return await update_task(endpoint_id, int(tid), payload, client=client)


async def run_task(
    endpoint_id: int | None,
    task_id: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Trigger a Daidai Panel task immediately via POST /api/tasks/{id}/run."""
    creds = await _load_creds(endpoint_id)
    _, body = await _authed_request(
        creds, "POST", f"/tasks/{int(task_id)}/run", client=client
    )
    data = body.get("data")
    return dict(data) if isinstance(data, dict) else dict(body)
