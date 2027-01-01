"""Shared pytest fixtures and test isolation helpers for TaskDeck v2 backend tests."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import db as core_db  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.ratelimit import (  # noqa: E402
    card_redeem_rate_limiter,
    login_rate_limiter,
    otp_rate_limiter,
    smtp_test_rate_limiter,
)
from app.core.scheduler import stop_scheduler  # noqa: E402
from app.core.security import sse_ticket_manager  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import EmailVerificationCode  # noqa: E402
from app.services import qinglong_async, yyb_async  # noqa: E402
from app.services.email_otp import hash_otp_code, otp_expiry_iso  # noqa: E402
from app.services.events import event_bus  # noqa: E402

ADMIN_EMAIL = "admin@test.local"
ADMIN_PASSWORD = "AdminPass123!"
TEST_SECRET_KEY = "taskdeck-test-master-secret-key-32-bytes-min"


def reset_runtime_singletons() -> None:
    """Clear in-memory caches, rate limiters, SSE tickets, event bus, and upstream sessions."""
    stop_scheduler()
    login_rate_limiter.clear_all()
    otp_rate_limiter.clear_all()
    card_redeem_rate_limiter.clear_all()
    smtp_test_rate_limiter.clear_all()
    sse_ticket_manager.clear_all()
    qinglong_async._openapi_tokens.clear()
    qinglong_async._web_tokens.clear()
    yyb_async._sessions.clear()
    with event_bus._lock:
        event_bus._history.clear()
        event_bus._subscribers.clear()
        event_bus._closed = False


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Provide an isolated per-test SQLite WAL DB, data_dir, settings, and clean teardown."""
    db_file = tmp_path / "taskdeck_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("TASKDECK_DATABASE_URL", db_url)
    monkeypatch.setenv("TASKDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("TASKDECK_SECRET_KEY", TEST_SECRET_KEY)
    monkeypatch.setenv("TASKDECK_ENABLE_SCHEDULER", "false")
    monkeypatch.setenv("TASKDECK_ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("TASKDECK_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("TASKDECK_DEBUG", "false")
    monkeypatch.setenv("TASKDECK_QL_URL", "")
    monkeypatch.setenv("TASKDECK_YYB_URL", "")

    get_settings.cache_clear()
    reset_runtime_singletons()

    core_db.engine.dispose()
    core_db.configure_engine(db_url)

    yield {
        "tmp_path": tmp_path,
        "db_file": db_file,
        "db_url": db_url,
        "data_dir": data_dir,
        "admin_email": ADMIN_EMAIL,
        "admin_password": ADMIN_PASSWORD,
        "secret_key": TEST_SECRET_KEY,
    }

    reset_runtime_singletons()
    core_db.engine.dispose()
    get_settings.cache_clear()


@pytest.fixture
def app(isolated_env: dict[str, Any]):
    return create_app()


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def login_user(client: TestClient, email: str, password: str) -> tuple[dict[str, Any], dict[str, str]]:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, f"Login failed for {email}: {res.status_code} {res.text}"
    body = res.json()
    return body, auth_headers(body["access_token"])


def login_admin(client: TestClient) -> tuple[dict[str, Any], dict[str, str]]:
    return login_user(client, ADMIN_EMAIL, ADMIN_PASSWORD)


def seed_email_otp(email: str, code: str = "123456", *, purpose: str = "register") -> str:
    clean_email = email.strip().lower()
    with core_db.SessionLocal() as db, core_db.atomic_write_tx(db):
        db.add(
            EmailVerificationCode(
                email=clean_email,
                purpose=purpose,
                code_hash=hash_otp_code(clean_email, code, purpose=purpose),
                expires_at=otp_expiry_iso(300),
                used_at=None,
                attempts=0,
                created_ip="127.0.0.1",
                created_at=core_db.utc_iso(),
            )
        )
    return code


def create_invite_and_register(
    client: TestClient,
    admin_hdrs: dict[str, str],
    email: str,
    password: str = "UserPass123!",
    *,
    nickname: str = "",
    kind: str = "single",
    max_uses: int = 1,
    code: str | None = None,
    points: int = 0,
) -> tuple[dict[str, Any], dict[str, str]]:
    inv_res = client.post(
        "/api/admin/invites",
        headers=admin_hdrs,
        json={"kind": kind, "max_uses": max_uses, "code": code},
    )
    assert inv_res.status_code == 201, f"Create invite failed: {inv_res.text}"
    invite_code = inv_res.json()["code"]
    otp_code = seed_email_otp(email)

    reg_res = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": password,
            "verification_code": otp_code,
            "nickname": nickname or email.split("@", 1)[0],
            "invite_code": invite_code,
        },
    )
    assert reg_res.status_code == 201, f"Register failed: {reg_res.text}"
    body = reg_res.json()
    hdrs = auth_headers(body["access_token"])

    if points != 0:
        adj = client.post(
            f"/api/admin/users/{body['user']['id']}/adjust-points",
            headers=admin_hdrs,
            json={"delta": points, "note": "test seed points"},
        )
        assert adj.status_code == 200, f"Adjust points failed: {adj.text}"
        body["user"]["points_balance"] = adj.json()["balance_after"]

    return body, hdrs
