"""Application settings powered by pydantic-settings."""
from __future__ import annotations

import logging
import os
import platform
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TASKDECK_",
        env_file=(".env", str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "托管鸭"
    app_env: str = "production"
    debug: bool = False
    version: str = "2.0.0"

    # Database: SQLite (WAL) by default, PostgreSQL-compatible URL supported seamlessly.
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'taskdeck.db').as_posix()}"

    # Security & Token TTLs / Cookies
    secret_key: str = ""
    _ephemeral_secret: str | None = PrivateAttr(default=None)
    access_token_ttl_seconds: int = 900  # 15m
    refresh_token_ttl_seconds: int = 604800  # 7d
    sse_ticket_ttl_seconds: int = 30
    access_cookie_name: str = "td_access"
    refresh_cookie_name: str = "td_refresh"
    cookie_secure: bool = False
    trust_proxy_headers: bool = True

    # Admin bootstrap & seed
    admin_email: str = "admin@taskdeck.local"
    admin_password: str = "taskdeck2026"
    seed_demo_data: bool = False

    # Optional QingLong / YYB endpoint seed variables
    ql_name: str = "默认青龙实例"
    ql_url: str = ""
    ql_client_id: str = ""
    ql_client_secret: str = ""
    ql_username: str = ""
    ql_password: str = ""

    yyb_name: str = "默认应用宝实例"
    yyb_url: str = ""
    yyb_integration_token: str = ""
    yyb_username: str = ""
    yyb_password: str = ""

    # Paths
    data_dir: Path = BACKEND_DIR / "data"
    frontend_dist_dir: Path = PROJECT_ROOT / "frontend" / "dist"

    # Runtime meta
    arch_label: str = (platform.machine() or "AMD64").upper()

    # CORS (dev server)
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:13012",
        "http://127.0.0.1:13012",
    ]

    # Scheduler toggle (disable during pytest)
    enable_scheduler: bool = True

    # SMTP email OTP settings (optional; never hardcode credentials)
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_sender: str = ""
    smtp_use_ssl: bool | None = None
    dev_otp_expose: bool = False

    def smtp_configured(self) -> bool:
        return bool(
            self.smtp_host.strip()
            and self.smtp_password.strip()
            and (self.smtp_sender.strip() or self.smtp_user.strip())
        )

    def resolved_secret_key(self) -> str:
        explicit = self.secret_key.strip()
        if explicit:
            return explicit
        if self._ephemeral_secret:
            return self._ephemeral_secret

        key_file = self.data_dir / ".runtime_secret"
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if key_file.exists():
                value = key_file.read_text(encoding="utf-8").strip()
                if value:
                    self._ephemeral_secret = value
                    return value
            value = secrets.token_urlsafe(48)
            key_file.write_text(value, encoding="utf-8")
            try:
                os.chmod(key_file, 0o600)
            except OSError:
                pass
            self._ephemeral_secret = value
            return value
        except OSError as exc:
            logger.warning(
                "Unable to read/write runtime secret at %s (%s); using process-ephemeral secret.",
                key_file,
                exc,
            )
            self._ephemeral_secret = secrets.token_urlsafe(48)
            return self._ephemeral_secret


@lru_cache
def get_settings() -> Settings:
    return Settings()
