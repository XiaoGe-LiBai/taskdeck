"""Security primitives: Argon2id hashing, HS256 access/refresh JWTs, cookies, SSE tickets, security headers."""
from __future__ import annotations

import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings

_password_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, stored: str) -> bool:
    if not stored:
        return False
    try:
        return bool(_password_hasher.verify(stored, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError, ValueError, TypeError):
        return False


async def hash_password_async(password: str) -> str:
    return await run_in_threadpool(hash_password, password)


async def verify_password_async(password: str, stored: str) -> bool:
    return await run_in_threadpool(verify_password, password, stored)


def _create_jwt(
    *,
    user_id: int,
    role: str,
    token_version: int,
    token_type: Literal["access", "refresh"],
    ttl_seconds: int,
) -> tuple[str, int]:
    settings = get_settings()
    issued = int(time.time())
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "user_id": int(user_id),
        "role": str(role),
        "token_version": int(token_version),
        "type": token_type,
        "iat": issued,
        "exp": issued + int(ttl_seconds),
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(payload, settings.resolved_secret_key(), algorithm="HS256")
    return token, int(ttl_seconds)


def create_access_token(user_id: int, role: str, token_version: int = 1) -> tuple[str, int]:
    settings = get_settings()
    return _create_jwt(
        user_id=user_id,
        role=role,
        token_version=token_version,
        token_type="access",
        ttl_seconds=settings.access_token_ttl_seconds,
    )


def create_refresh_token(user_id: int, role: str, token_version: int = 1) -> tuple[str, int]:
    settings = get_settings()
    return _create_jwt(
        user_id=user_id,
        role=role,
        token_version=token_version,
        token_type="refresh",
        ttl_seconds=settings.refresh_token_ttl_seconds,
    )


def decode_token(
    token: str,
    *,
    expected_type: Literal["access", "refresh"] | None = None,
) -> dict[str, Any] | None:
    if not token:
        return None
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.resolved_secret_key(),
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "sub", "user_id", "role", "token_version", "type", "jti"]},
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        return None

    if expected_type is not None and payload.get("type") != expected_type:
        return None
    return payload


def decode_access_token(token: str) -> dict[str, Any] | None:
    return decode_token(token, expected_type="access")


def decode_refresh_token(token: str) -> dict[str, Any] | None:
    return decode_token(token, expected_type="refresh")


def set_access_cookie(response: Response, access_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.access_cookie_name,
        value=access_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
        max_age=settings.access_token_ttl_seconds,
    )


def set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    settings = get_settings()
    set_access_cookie(response, access_token)
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/api/auth",
        max_age=settings.refresh_token_ttl_seconds,
    )


def clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=settings.access_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path="/api/auth",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@dataclass(frozen=True)
class SseTicketData:
    user_id: int
    role: str
    token_version: int


class SseTicketManager:
    """Thread-safe, single-use, short-lived SSE ticket registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tickets: dict[str, tuple[float, SseTicketData]] = {}

    def _purge_expired_locked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._tickets.items() if exp <= now]
        for key in expired:
            self._tickets.pop(key, None)

    def issue(
        self,
        user_id: int,
        role: str,
        token_version: int,
        *,
        ttl_seconds: int | None = None,
    ) -> tuple[str, int]:
        ttl = int(ttl_seconds if ttl_seconds is not None else get_settings().sse_ticket_ttl_seconds)
        now = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        data = SseTicketData(
            user_id=int(user_id),
            role=str(role),
            token_version=int(token_version),
        )
        with self._lock:
            self._purge_expired_locked(now)
            self._tickets[ticket] = (now + ttl, data)
        return ticket, ttl

    def consume(self, ticket: str) -> SseTicketData | None:
        if not ticket:
            return None
        now = time.monotonic()
        with self._lock:
            self._purge_expired_locked(now)
            entry = self._tickets.pop(ticket, None)
        if entry is None:
            return None
        expires_at, data = entry
        if expires_at <= now:
            return None
        return data

    def clear_all(self) -> None:
        with self._lock:
            self._tickets.clear()


sse_ticket_manager = SseTicketManager()


_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://thirdwx.qlogo.cn https://wx.qlogo.cn https://q.qlogo.cn https://q1.qlogo.cn https://q2.qlogo.cn https://q3.qlogo.cn https://q4.qlogo.cn; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

BASELINE_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": _CSP_POLICY,
}

_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = tuple(
    (key.lower().encode("ascii"), value.encode("ascii"))
    for key, value in BASELINE_SECURITY_HEADERS.items()
)


class SecurityHeadersMiddleware:
    """Pure ASGI middleware injecting baseline security headers without interfering with SSE."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in headers}
                for key, value in _SECURITY_HEADERS:
                    if key not in existing:
                        headers.append((key, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class CsrfOriginMiddleware:
    """Validate Origin/Referer on cookie-authenticated write requests (skipped for Bearer API clients)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        if method not in _UNSAFE_METHODS or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        raw_headers = {
            k.decode("latin-1").lower(): v.decode("latin-1").strip()
            for k, v in scope.get("headers", [])
        }
        # Pure Bearer token requests are immune to browser Cookie CSRF
        if raw_headers.get("authorization", "").lower().startswith("bearer "):
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        cookie_hdr = raw_headers.get("cookie", "")
        has_auth_cookie = (
            f"{settings.access_cookie_name}=" in cookie_hdr
            or f"{settings.refresh_cookie_name}=" in cookie_hdr
        )
        if not has_auth_cookie:
            await self.app(scope, receive, send)
            return

        origin = raw_headers.get("origin", "")
        referer = raw_headers.get("referer", "")
        check_url = origin or referer
        if check_url:
            from urllib.parse import urlparse

            parsed = urlparse(check_url)
            src_host = (parsed.netloc or "").lower()
            req_host = (
                raw_headers.get("x-forwarded-host", "").split(",")[0].strip()
                if settings.trust_proxy_headers and raw_headers.get("x-forwarded-host")
                else raw_headers.get("host", "")
            ).lower()
            allowed_hosts = {req_host}
            for orig in settings.cors_origins:
                p = urlparse(orig)
                if p.netloc:
                    allowed_hosts.add(p.netloc.lower())
            if src_host and src_host not in allowed_hosts:
                import json

                req_id = scope.get("state", {}).get("request_id", "-")
                payload = json.dumps(
                    {
                        "code": "CSRF_ORIGIN_MISMATCH",
                        "message": "跨站请求来源被拒绝",
                        "detail": "Origin/Referer mismatch",
                        "request_id": req_id,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(payload)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": payload})
                return

        await self.app(scope, receive, send)
