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


class OtpRateLimiter:
    """Sliding-window OTP send limiter: 60s email cooldown, 10/h per email, 20/h per IP."""

    def __init__(
        self,
        *,
        email_cooldown_seconds: int = 60,
        email_window_seconds: int = 3600,
        email_max_per_window: int = 10,
        ip_window_seconds: int = 3600,
        ip_max_per_window: int = 20,
    ) -> None:
        self.email_cooldown_seconds = email_cooldown_seconds
        self.email_window_seconds = email_window_seconds
        self.email_max_per_window = email_max_per_window
        self.ip_window_seconds = ip_window_seconds
        self.ip_max_per_window = ip_max_per_window
        self._lock = threading.Lock()
        self._email_hits: dict[str, deque[float]] = {}
        self._ip_hits: dict[str, deque[float]] = {}

    def _prune(self, hits: deque[float], cutoff: float) -> None:
        while hits and hits[0] <= cutoff:
            hits.popleft()

    def ensure_and_record(self, ip: str, email: str) -> None:
        ip_key = ip.strip() or "unknown"
        email_key = email.strip().lower()
        now = time.monotonic()

        with self._lock:
            e_hits = self._email_hits.setdefault(email_key, deque())
            self._prune(e_hits, now - self.email_window_seconds)
            if e_hits:
                elapsed = now - e_hits[-1]
                if elapsed < self.email_cooldown_seconds:
                    retry_after = max(1, int(math.ceil(self.email_cooldown_seconds - elapsed)))
                    raise AppError(
                        status_code=429,
                        code="OTP_RATE_LIMITED",
                        message=f"发送过于频繁，请在 {retry_after} 秒后重试",
                        headers={"Retry-After": str(retry_after)},
                    )
            if len(e_hits) >= self.email_max_per_window:
                retry_after = max(
                    1, int(math.ceil(self.email_window_seconds - (now - e_hits[0])))
                )
                raise AppError(
                    status_code=429,
                    code="OTP_RATE_LIMITED",
                    message=f"该邮箱请求验证码次数过多，请在 {retry_after} 秒后重试",
                    headers={"Retry-After": str(retry_after)},
                )

            i_hits = self._ip_hits.setdefault(ip_key, deque())
            self._prune(i_hits, now - self.ip_window_seconds)
            if len(i_hits) >= self.ip_max_per_window:
                retry_after = max(
                    1, int(math.ceil(self.ip_window_seconds - (now - i_hits[0])))
                )
                raise AppError(
                    status_code=429,
                    code="OTP_RATE_LIMITED",
                    message=f"当前网络请求验证码过于频繁，请在 {retry_after} 秒后重试",
                    headers={"Retry-After": str(retry_after)},
                )

            e_hits.append(now)
            i_hits.append(now)

    def clear_all(self) -> None:
        with self._lock:
            self._email_hits.clear()
            self._ip_hits.clear()


otp_rate_limiter = OtpRateLimiter()


class CardRedeemRateLimiter(LoginRateLimiter):
    """Anti-bruteforce limiter for card redemption: 8 failures in 5m -> 10m lockout."""

    def __init__(self) -> None:
        super().__init__(window_seconds=300, max_failures=8, lockout_seconds=600)

    def ensure_allowed(self, ip: str, email: str) -> None:
        retry_after = self.check_retry_after(ip, email)
        if retry_after > 0:
            raise AppError(
                status_code=429,
                code="CARD_REDEEM_RATE_LIMITED",
                message=f"卡密兑换失败次数过多，请在 {retry_after} 秒后重试",
                headers={"Retry-After": str(retry_after)},
            )


card_redeem_rate_limiter = CardRedeemRateLimiter()


class SmtpTestRateLimiter:
    """Sliding-window limiter for admin SMTP test emails: max 5 per 60s per (ip, admin)."""

    def __init__(self, *, window_seconds: int = 60, max_requests: int = 5) -> None:
        self.window_seconds = window_seconds
        self.max_requests = max_requests
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def ensure_and_record(self, ip: str, actor: str) -> None:
        key = (ip.strip() or "unknown", actor.strip().lower() or "admin")
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = max(1, int(math.ceil(self.window_seconds - (now - hits[0]))))
                raise AppError(
                    status_code=429,
                    code="SMTP_TEST_RATE_LIMITED",
                    message=f"测试邮件发送过于频繁，请在 {retry_after} 秒后重试",
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)

    def clear_all(self) -> None:
        with self._lock:
            self._hits.clear()


smtp_test_rate_limiter = SmtpTestRateLimiter()
