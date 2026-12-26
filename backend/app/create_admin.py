"""CLI utility to create or promote/reset a TaskDeck administrator account.

Usage:
    python -m app.create_admin --email admin@taskdeck.local --password StrongPassword123!
"""
from __future__ import annotations

import argparse
import secrets
import sys

from sqlalchemy import select

from app.core import db as core_db
from app.core.security import hash_password
from app.models import User
from app.schemas.common import validate_and_normalize_email
from app.services.ledger import write_audit_log


def _validate_password(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("密码格式无效")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("密码不能包含控制字符")
    if not raw.strip() or len(raw) < 6 or len(raw) > 128:
        raise ValueError("密码长度需在 6 到 128 个字符之间")
    return raw


def create_or_promote_admin(
    email_raw: str,
    password_raw: str,
    nickname_raw: str = "",
) -> tuple[int, str, str]:
    email = validate_and_normalize_email(email_raw)
    password = _validate_password(password_raw)
    clean_nick = nickname_raw.strip()[:120]

    # Compute Argon2id hash BEFORE entering atomic_write_tx
    pw_hash = hash_password(password)

    core_db.Base.metadata.create_all(bind=core_db.engine)
    now_ts = core_db.utc_iso()

    with core_db.SessionLocal() as db:
        with core_db.atomic_write_tx(db):
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                nick = clean_nick or email.split("@", 1)[0]
                user = User(
                    email=email,
                    password_hash=pw_hash,
                    nickname=nick,
                    role="admin",
                    status="normal",
                    points_balance=0,
                    slot_total=2,
                    invite_code=f"TD{secrets.token_hex(3).upper()}",
                    token_version=1,
                    created_at=now_ts,
                )
                db.add(user)
                db.flush()
                write_audit_log(
                    db,
                    user,
                    action="admin.cli_create",
                    target_type="user",
                    target_id=user.id,
                    before_obj={},
                    after_obj={"email": user.email, "role": "admin", "status": "normal"},
                    request_id="cli",
                    op_label=f"cli:{user.email}",
                )
                action = "created"
            else:
                before = {
                    "role": user.role,
                    "status": user.status,
                    "nickname": user.nickname,
                    "token_version": user.token_version,
                }
                user.password_hash = pw_hash
                user.role = "admin"
                user.status = "normal"
                user.token_version = int(user.token_version or 1) + 1
                if clean_nick:
                    user.nickname = clean_nick
                db.flush()
                write_audit_log(
                    db,
                    user,
                    action="admin.cli_promote_reset",
                    target_type="user",
                    target_id=user.id,
                    before_obj=before,
                    after_obj={
                        "role": user.role,
                        "status": user.status,
                        "nickname": user.nickname,
                        "token_version": user.token_version,
                    },
                    request_id="cli",
                    op_label=f"cli:{user.email}",
                )
                action = "updated"
            return int(user.id), user.email, action


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or promote a TaskDeck admin user.")
    parser.add_argument("--email", required=True, help="Admin email address")
    parser.add_argument("--password", required=True, help="Admin password (6-128 chars)")
    parser.add_argument("--nickname", default="", help="Optional display nickname")
    args = parser.parse_args(argv)

    try:
        user_id, email, action = create_or_promote_admin(
            args.email,
            args.password,
            args.nickname,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Admin {action}: id={user_id}, email={email}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
