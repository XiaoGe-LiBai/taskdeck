"""End-to-end tests for cross-container backup export and restore (Container A -> Container B)."""
from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import db as core_db
from app.core.config import get_settings
from app.main import create_app
from tests.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    auth_headers,
    create_invite_and_register,
    login_admin,
    login_user,
    reset_runtime_singletons,
)


def _boot_container(
    tmp_path: Path,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    explicit_secret: str = "",
) -> tuple[TestClient, Path]:
    c_dir = tmp_path / name
    data_dir = c_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "taskdeck.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setenv("TASKDECK_DATABASE_URL", db_url)
    monkeypatch.setenv("TASKDECK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("TASKDECK_SECRET_KEY", explicit_secret)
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
    app = create_app()
    return TestClient(app), data_dir


def test_cross_container_a_to_b_backup_and_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate real Container A -> export .tar.gz -> fresh Container B -> restore -> verify ALL data & secrets."""
    # --- Container A (auto-generated .runtime_secret) ---
    client_a, data_a = _boot_container(tmp_path, "container_a", monkeypatch, explicit_secret="")
    with client_a:
        _, admin_a = login_admin(client_a)
        secret_a = (data_a / ".runtime_secret").read_text(encoding="utf-8").strip()
        assert len(secret_a) >= 24

        # Create user, activity with mini_program_link, encrypted endpoint, encrypted SMTP, and unused card on A
        u_body, _ = create_invite_and_register(client_a, admin_a, "migrated_friend@test.local", points=888)
        ep_res = client_a.post(
            "/api/admin/endpoints",
            headers=admin_a,
            json={
                "kind": "qinglong",
                "name": "QL-ContainerA",
                "base_url": "http://192.168.2.254:5700",
                "client_id": "cid_from_A",
                "client_secret": "csec_from_A_supersecret",
            },
        )
        assert ep_res.status_code == 201, ep_res.text

        smtp_res = client_a.put(
            "/api/admin/settings/smtp",
            headers=admin_a,
            json={
                "enabled": True,
                "host": "smtp.container-a.test",
                "port": 465,
                "security": "ssl",
                "username": "bot@container-a.test",
                "password": "smtp_pw_from_A_secret",
                "from_email": "noreply@container-a.test",
                "from_name": "容器A发件",
            },
        )
        assert smtp_res.status_code == 200, smtp_res.text

        act_res = client_a.post(
            "/api/admin/activities",
            headers=admin_a,
            json={
                "project_key": "act_from_a",
                "name": "容器A活动",
                "channel": "yyb",
                "bind_type": "yyb_qr",
                "mini_program_link": "#小程序://ioiMALL/73YBI8s51wg6BNw",
            },
        )
        assert act_res.status_code == 201, act_res.text

        card_res = client_a.post(
            "/api/admin/cards/batch",
            headers=admin_a,
            json={"count": 1, "points_value": 500, "prefix": "XG"},
        )
        assert card_res.status_code == 201, card_res.text
        plain_card = card_res.json()["codes"][0]

        # Export backup archive from Container A
        exp = client_a.post("/api/admin/backups/export", headers=admin_a)
        assert exp.status_code == 200
        assert "application/gzip" in exp.headers.get("content-type", "")
        archive_bytes = exp.content
        assert len(archive_bytes) > 500

        # List backups on A
        lst = client_a.get("/api/admin/backups", headers=admin_a)
        assert lst.status_code == 200
        assert lst.json()["total"] >= 1

    # --- Container B (completely fresh DB + DIFFERENT auto-generated .runtime_secret) ---
    client_b, data_b = _boot_container(tmp_path, "container_b", monkeypatch, explicit_secret="")
    with client_b:
        _, admin_b = login_admin(client_b)
        secret_b_before = (data_b / ".runtime_secret").read_text(encoding="utf-8").strip()
        assert secret_b_before != secret_a

        # Restore without confirm=true must be rejected
        no_confirm = client_b.post(
            "/api/admin/backups/restore",
            headers={**admin_b, "Content-Type": "application/gzip"},
            content=archive_bytes,
        )
        assert no_confirm.status_code == 400
        assert no_confirm.json()["code"] == "RESTORE_CONFIRM_REQUIRED"

        # Restore Container A archive onto Container B
        rest = client_b.post(
            "/api/admin/backups/restore?confirm=true",
            headers={**admin_b, "Content-Type": "application/gzip"},
            content=archive_bytes,
        )
        assert rest.status_code == 200, rest.text
        r_body = rest.json()
        assert r_body["ok"] is True
        assert r_body["secret_mode"] == "adopted_runtime_secret"
        assert r_body["relogin_recommended"] is True
        assert r_body["pre_restore_backup"].startswith("pre-restore-")
        assert r_body["counts"]["users"] >= 2

        # Re-login on Container B (now signed with Container A's adopted secret!)
        _, admin_b_after = login_admin(client_b)
        _, friend_hdrs = login_user(client_b, "migrated_friend@test.local", "UserPass123!")

        # Verify friend balance & activity mini_program_link survived
        me = client_b.get("/api/auth/me", headers=friend_hdrs)
        assert me.status_code == 200
        assert me.json()["points_balance"] == 888

        acts = client_b.get("/api/activities", headers=friend_hdrs)
        assert acts.status_code == 200
        assert any(
            a["project_key"] == "act_from_a" and a["mini_program_link"] == "#小程序://ioiMALL/73YBI8s51wg6BNw"
            for a in acts.json()["items"]
        )

        # Verify endpoint credentials & SMTP password decrypt cleanly on Container B (NOT degraded!)
        eps = client_b.get("/api/admin/endpoints", headers=admin_b_after)
        assert eps.status_code == 200
        ql_ep = next(e for e in eps.json()["items"] if e["name"] == "QL-ContainerA")
        assert ql_ep["has_client_secret"] is True
        assert "****" in ql_ep["client_secret_mask"]

        smtp_b = client_b.get("/api/admin/settings/smtp", headers=admin_b_after)
        assert smtp_b.status_code == 200
        assert smtp_b.json()["host"] == "smtp.container-a.test"
        assert smtp_b.json()["password_degraded"] is False
        assert smtp_b.json()["effective_configured"] is True

        # Verify unused card generated on Container A can be redeemed on Container B!
        redeem = client_b.post(
            "/api/points/redeem",
            headers=friend_hdrs,
            json={"code": plain_card},
        )
        assert redeem.status_code == 200, redeem.text
        assert redeem.json()["balance"] == 888 + 500

    reset_runtime_singletons()
    core_db.engine.dispose()
    get_settings.cache_clear()


def test_restore_rejects_tampered_or_unsafe_archives(client: TestClient) -> None:
    _, admin_hdrs = login_admin(client)

    # 1) Path traversal member rejected
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="../evil.txt")
        data = b"pwned"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    res_unsafe = client.post(
        "/api/admin/backups/restore?confirm=true",
        headers={**admin_hdrs, "Content-Type": "application/gzip"},
        content=buf.getvalue(),
    )
    assert res_unsafe.status_code == 400
    assert res_unsafe.json()["code"] == "BACKUP_ARCHIVE_UNSAFE"

    # 2) Checksum mismatch rejected
    exp = client.post("/api/admin/backups/export", headers=admin_hdrs)
    assert exp.status_code == 200
    orig_buf = io.BytesIO(exp.content)
    tampered_buf = io.BytesIO()
    with tarfile.open(fileobj=orig_buf, mode="r:gz") as src, tarfile.open(fileobj=tampered_buf, mode="w:gz") as dst:
        for m in src.getmembers():
            raw = src.extractfile(m).read()
            if m.name == "runtime_secret":
                raw = b"tampered_secret_value_1234567890"
            ni = tarfile.TarInfo(name=m.name)
            ni.size = len(raw)
            dst.addfile(ni, io.BytesIO(raw))

    res_bad_sha = client.post(
        "/api/admin/backups/restore?confirm=true",
        headers={**admin_hdrs, "Content-Type": "application/gzip"},
        content=tampered_buf.getvalue(),
    )
    assert res_bad_sha.status_code == 400
    assert res_bad_sha.json()["code"] == "BACKUP_CHECKSUM_MISMATCH"
