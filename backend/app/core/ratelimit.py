"""Sliding-window login rate limiter keyed by (client_ip, email)."""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import AppError


def extract_client_ip(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        xff = request.headers.get("X-Forwarded-For", "").strip()
        if xff:
            first_ip = xff.split(",", 1)[0].strip()
            if first_ip:
                return first_ip
        real_ip = request.headers.get("X-Real-IP", "").strip()
        if real_ip:
            return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@dataclass
class _RateEntry:
    failures: deque[float] = field(default_factory=deque)
    locked_until: float = 0.0


class LoginRateLimiter:
    """In-memory sliding-window limiter: 5 failures within 5m -> 15m lockout (429 + Retry-After)."""

    def __init__(
        self,
        *,
        window_seconds: int = 300,
        max_failures: int = 5,
        lockout_seconds: int = 900,
    ) -> None:
        self.window_seconds = window_seconds
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], _RateEntry] = {}

    @staticmethod
    def _make_key(ip: str, email: str) -> tuple[str, str]:
        return (ip.strip() or "unknown", email.strip().lower())

    def _prune_stale_locked(self, now: float) -> None:
        if len(self._entries) <= 1000:
            return
        cutoff = now - self.window_seconds
        stale_keys: list[tuple[str, str]] = []
        for k, entry in self._entries.items():
            while entry.failures and entry.failures[0] <= cutoff:
                entry.failures.popleft()
            if not entry.failures and entry.locked_until <= now:
                stale_keys.append(k)
        for k in stale_keys:
            self._entries.pop(k, None)

    def check_retry_after(self, ip: str, email: str) -> int:
        key = self._make_key(ip, email)
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.locked_until <= now:
                return 0
            return max(1, int(math.ceil(entry.locked_until - now)))

    def ensure_allowed(self, ip: str, email: str) -> None:
        retry_after = self.check_retry_after(ip, email)
        if retry_after > 0:
            raise AppError(
                status_code=429,
                code="AUTH_RATE_LIMITED",
                message=f"登录失败次数过多，请在 {retry_after} 秒后重试",
                headers={"Retry-After": str(retry_after)},
            )

    def record_failure(self, ip: str, email: str) -> int:
        key = self._make_key(ip, email)
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            self._prune_stale_locked(now)
            entry = self._entries.get(key)
            if entry is None:
                entry = _RateEntry()
                self._entries[key] = entry

            while entry.failures and entry.failures[0] <= cutoff:
                entry.failures.popleft()

            entry.failures.append(now)
            if len(entry.failures) >= self.max_failures:
                entry.locked_until = now + self.lockout_seconds
                entry.failures.clear()
                return self.lockout_seconds
            return 0

    def reset(self, ip: str, email: str) -> None:
        key = self._make_key(ip, email)
        with self._lock:
            self._entries.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._entries.clear()


login_rate_limiter = LoginRateLimiter()
