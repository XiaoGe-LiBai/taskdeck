"""Unified secret & PII redaction helpers for logs, task_runs, audit_logs, SSE, and errors."""
from __future__ import annotations

import re
from typing import Any

_KV_SECRET_RE = re.compile(
    r"((?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APPKEY|COOKIE|AUTHORIZATION|BEARER|SESSION|YYB_PROTOCOL_TOKEN|YYB_API_KEY|TTOCR_APPKEY)[A-Za-z0-9_-]*\s*[=:]\s*)"
    r"('[^']*'|\"[^\"]*\"|[^\s;,&'\"}\]]+)",
    re.IGNORECASE,
)
_BEARER_HEADER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_OTP_RE = re.compile(r"((?:验证码|verification_code|otp|dev_code)\s*[=:：]\s*)(\d{6})\b", re.IGNORECASE)
_SENSITIVE_DICT_KEYS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "api_key",
    "appkey",
    "authorization",
    "verification_code",
    "temporary_password",
    "dev_code",
    "code_hash",
    "password_hash",
)


def redact_text(raw: str | None) -> str:
    """Redact credentials, tokens, cookies, passwords, and 6-digit OTPs from free text."""
    if not raw:
        return ""
    out = _BEARER_HEADER_RE.sub(r"\1***", str(raw))
    out = _KV_SECRET_RE.sub(r"\1***", out)
    out = _OTP_RE.sub(r"\1******", out)
    return out


def redact_obj(obj: Any) -> Any:
    """Recursively redact sensitive keys and free-text values in dicts/lists."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(item) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(sk in kl for sk in _SENSITIVE_DICT_KEYS):
                cleaned[k] = "***"
            else:
                cleaned[k] = redact_obj(v)
        return cleaned
    return obj


def mask_external_ref(raw: str | None) -> str:
    """Mask an external account identifier (e.g. pcmgr:123456789 -> pcmgr:12***89) for non-owner display."""
    s = (raw or "").strip()
    if not s:
        return ""
    if ":" in s:
        prefix, rest = s.split(":", 1)
        if len(rest) <= 4:
            return f"{prefix}:****"
        return f"{prefix}:{rest[:2]}***{rest[-2:]}"
    if len(s) <= 4:
        return "****"
    return f"{s[:2]}***{s[-2:]}"
