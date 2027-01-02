"""Admin YYB bound account pool management: list unbound/bound/missing, assign, transfer, unbind, rebind-link."""
from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.activities import _record_ql_sync_log, _sync_project_aggregated_to_ql
from app.api.me import _pick_yyb_ref, _safe_meta, cascade_remove_account_enrollments
from app.api.notifications import push_notification
from app.core import db as core_db
from app.core.crypto import hash_rebind_token
from app.core.db import atomic_write_tx, utc_iso, utc_now
from app.core.errors import AppError
from app.deps import require_admin_async
from app.models import (
    AccountRebindLink,
    ProjectEnrollment,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.schemas.admin import (
    AdminAssignYybAccountRequest,
    AdminTransferYybAccountRequest,
    AdminYybAccountActionResponse,
    AdminYybAccountItem,
    AdminYybAccountListResponse,
)
from app.schemas.me import CreateRebindLinkResponse
from app.services import qinglong_async, yyb_async
from app.services.ledger import allocate_slot_atomic, release_slot_atomic, write_audit_log
from app.services.vip import effective_slots
from app.services.yyb_async import YybError

router = APIRouter(tags=["admin-yyb-accounts"])

REBIND_LINK_TTL_SECONDS = 1800


def _load_yyb_endpoints_sync(endpoint_id: int | None) -> list[tuple[int, str, str, bool]]:
    with core_db.SessionLocal() as db:
        stmt = select(ServiceEndpoint).where(ServiceEndpoint.kind == "yyb")
        if endpoint_id is not None:
            stmt = stmt.where(ServiceEndpoint.id == endpoint_id)
        rows = db.scalars(stmt.order_by(ServiceEndpoint.id.asc())).all()
        return [
            (ep.id, ep.name, (ep.status if ep.enabled else "disabled"), bool(ep.enabled))
            for ep in rows
        ]


def _load_local_yyb_state_sync(
    endpoint_id: int | None,
) -> tuple[list[dict[str, Any]], dict[int, tuple[str, str]], dict[int, int]]:
    with core_db.SessionLocal() as db:
        stmt = select(UserBoundAccount).where(UserBoundAccount.channel == "yyb")
        if endpoint_id is not None:
            stmt = stmt.where(UserBoundAccount.endpoint_id == endpoint_id)
        accts = db.scalars(stmt.order_by(UserBoundAccount.id.asc())).all()

        user_ids = sorted({a.user_id for a in accts})
        user_map: dict[int, tuple[str, str]] = {}
        if user_ids:
            for u in db.scalars(select(User).where(User.id.in_(user_ids))).all():
                user_map[u.id] = (u.email, u.nickname or "")

        acct_ids = [a.id for a in accts]
        enroll_counts: dict[int, int] = {}
        if acct_ids:
            for enr_uid, enr_bid, enr_prefs in db.execute(
                select(
                    ProjectEnrollment.user_id,
                    ProjectEnrollment.bound_account_id,
                    ProjectEnrollment.preferences_json,
                ).where(
                    ProjectEnrollment.status == "enrolled",
                    ProjectEnrollment.user_id.in_(user_ids),
                )
            ).all():
                ids_in_enr: set[int] = set()
                if enr_bid is not None:
                    ids_in_enr.add(int(enr_bid))
                if enr_prefs:
                    try:
                        parsed = json.loads(enr_prefs)
                        raw_list = parsed.get("bound_account_ids") if isinstance(parsed, dict) else None
                        if isinstance(raw_list, list):
                            for x in raw_list:
                                if isinstance(x, int):
                                    ids_in_enr.add(x)
                    except ValueError:
                        pass
                for aid in ids_in_enr:
                    enroll_counts[aid] = enroll_counts.get(aid, 0) + 1

        serialized: list[dict[str, Any]] = []
        for a in accts:
            meta = _safe_meta(a.meta_json)
            serialized.append(
                {
                    "id": a.id,
                    "user_id": a.user_id,
                    "endpoint_id": a.endpoint_id,
                    "external_ref": a.external_ref,
                    "yyb_id": int(meta["yyb_id"]) if meta.get("yyb_id") is not None else None,
                    "nickname": a.nickname or "",
                    "remark": a.remark or "",
                    "avatar": str(meta.get("avatar") or ""),
                    "login_channel": str(meta.get("login_channel") or "pcmgr"),
                    "local_status": a.status,
                    "updated_at": a.updated_at or "",
                }
            )
        return serialized, user_map, enroll_counts


@router.get(
    "/yyb-accounts",
    response_model=AdminYybAccountListResponse,
    operation_id="adminListYybAccounts",
)
async def list_admin_yyb_accounts(
    request: Request,
    endpoint_id: int | None = Query(default=None),
    state: Literal["all", "unbound", "bound", "missing"] = Query(default="all"),
    q: str = Query(default=""),
) -> AdminYybAccountListResponse:
    eps = await run_in_threadpool(_load_yyb_endpoints_sync, endpoint_id)
    local_accts, user_map, enroll_counts = await run_in_threadpool(
        _load_local_yyb_state_sync, endpoint_id
    )

    ep_meta = {eid: (name, status, enabled) for eid, name, status, enabled in eps}
    local_by_ep_ref: dict[tuple[int, str], dict[str, Any]] = {}
    local_by_ep_yyb_id: dict[tuple[int, int], dict[str, Any]] = {}
    for row in local_accts:
        local_by_ep_ref[(row["endpoint_id"], row["external_ref"])] = row
        if row["yyb_id"] is not None:
            local_by_ep_yyb_id[(row["endpoint_id"], int(row["yyb_id"]))] = row

    http_client = getattr(request.app.state, "http_client", None)
    upstream_errors: list[str] = []
    upstream_ok_ep_ids: set[int] = set()
    seen_local_ids: set[int] = set()
    items: list[AdminYybAccountItem] = []

    for eid, ep_name, ep_status, enabled in eps:
        if not enabled:
            continue
        try:
            upstream_rows = await yyb_async.list_accounts(eid, client=http_client)
            upstream_ok_ep_ids.add(eid)
        except YybError as exc:
            upstream_errors.append(f"{ep_name}: {exc.message}")
            continue

        for raw in upstream_rows:
            if not isinstance(raw, dict):
                continue
            try:
                ext_ref = _pick_yyb_ref(raw)
            except YybError:
                continue
            raw_yyb_id = int(raw["id"]) if raw.get("id") is not None and str(raw.get("id")).isdigit() else None
            matched = local_by_ep_ref.get((eid, ext_ref))
            if matched is None and raw_yyb_id is not None:
                matched = local_by_ep_yyb_id.get((eid, raw_yyb_id))
            if matched is None and raw.get("id") is not None:
                matched = local_by_ep_ref.get((eid, str(raw.get("id")).strip()))

            extracted_meta = yyb_async.extract_account_metadata(raw)
            nick = yyb_async.pick_account_nickname(raw, ext_ref)
            up_status = str(raw.get("status") or "").strip().lower()
            up_channel = str(
                raw.get("scan_product") or raw.get("product") or raw.get("channel") or "pcmgr"
            ).strip().lower()
            up_remark = str(raw.get("remark") or "").strip()

            if matched is not None:
                seen_local_ids.add(matched["id"])
                owner_email, owner_nick = user_map.get(matched["user_id"], ("", ""))
                items.append(
                    AdminYybAccountItem(
                        state="bound",
                        account_id=matched["id"],
                        endpoint_id=eid,
                        endpoint_name=ep_name,
                        endpoint_status=ep_status,
                        external_ref=matched["external_ref"],
                        yyb_id=raw_yyb_id if raw_yyb_id is not None else matched["yyb_id"],
                        nickname=nick or matched["nickname"],
                        remark=matched["remark"] or up_remark,
                        avatar=str(extracted_meta.get("avatar") or matched["avatar"] or ""),
                        login_channel=up_channel or matched["login_channel"],
                        upstream_status=up_status,
                        owner_user_id=matched["user_id"],
                        owner_email=owner_email,
                        owner_nickname=owner_nick,
                        enrolled_projects_count=enroll_counts.get(matched["id"], 0),
                        local_status=matched["local_status"],
                        updated_at=matched["updated_at"],
                    )
                )
            else:
                items.append(
                    AdminYybAccountItem(
                        state="unbound",
                        account_id=None,
                        endpoint_id=eid,
                        endpoint_name=ep_name,
                        endpoint_status=ep_status,
                        external_ref=ext_ref,
                        yyb_id=raw_yyb_id,
                        nickname=nick,
                        remark=up_remark,
                        avatar=str(extracted_meta.get("avatar") or ""),
                        login_channel=up_channel,
                        upstream_status=up_status,
                        owner_user_id=None,
                        owner_email="",
                        owner_nickname="",
                        enrolled_projects_count=0,
                        local_status="",
                        updated_at="",
                    )
                )

    # Local rows missing from online upstream (or when upstream is offline, show as bound)
    for row in local_accts:
        if row["id"] in seen_local_ids:
            continue
        ep_name, ep_status, _ = ep_meta.get(row["endpoint_id"], ("", "standby", False))
        owner_email, owner_nick = user_map.get(row["user_id"], ("", ""))
        item_state: Literal["bound", "missing"] = (
            "missing" if row["endpoint_id"] in upstream_ok_ep_ids else "bound"
        )
        items.append(
            AdminYybAccountItem(
                state=item_state,
                account_id=row["id"],
                endpoint_id=row["endpoint_id"],
                endpoint_name=ep_name,
                endpoint_status=ep_status,
                external_ref=row["external_ref"],
                yyb_id=row["yyb_id"],
                nickname=row["nickname"],
                remark=row["remark"],
                avatar=row["avatar"],
                login_channel=row["login_channel"],
                upstream_status="missing" if item_state == "missing" else "",
                owner_user_id=row["user_id"],
                owner_email=owner_email,
                owner_nickname=owner_nick,
                enrolled_projects_count=enroll_counts.get(row["id"], 0),
                local_status=row["local_status"],
                updated_at=row["updated_at"],
            )
        )

    counts = {
        "all": len(items),
        "unbound": sum(1 for x in items if x.state == "unbound"),
        "bound": sum(1 for x in items if x.state == "bound"),
        "missing": sum(1 for x in items if x.state == "missing"),
    }

    if state != "all":
        items = [x for x in items if x.state == state]
    kw = (q or "").strip().lower()
    if kw:
        items = [
            x
            for x in items
            if kw in x.external_ref.lower()
            or kw in x.nickname.lower()
            or kw in x.remark.lower()
            or kw in x.owner_email.lower()
            or kw in x.owner_nickname.lower()
        ]

    # Sort unbound first so admins spot newly scanned friend accounts immediately
    order_rank = {"unbound": 0, "missing": 1, "bound": 2}
    items.sort(key=lambda x: (order_rank.get(x.state, 9), x.endpoint_id, x.nickname or x.external_ref))

    return AdminYybAccountListResponse(
        items=items,
        total=len(items),
        counts=counts,
        upstream_errors=upstream_errors,
    )


def _assign_yyb_account_sync(
    payload: AdminAssignYybAccountRequest,
    admin: User,
) -> AdminYybAccountActionResponse:
    now_ts = utc_iso()
    ext_ref = payload.external_ref.strip()
    if not ext_ref:
        raise AppError(400, "INVALID_EXTERNAL_REF", "账号标识不能为空")

    with core_db.SessionLocal() as db, atomic_write_tx(db):
        ep = db.get(ServiceEndpoint, payload.endpoint_id)
        if ep is None or ep.kind != "yyb":
            raise AppError(404, "ENDPOINT_NOT_FOUND", "指定的应用宝端点不存在")

        target = db.get(User, payload.target_user_id)
        if target is None:
            raise AppError(404, "USER_NOT_FOUND", "目标用户不存在")

        existing = db.scalar(
            select(UserBoundAccount).where(
                UserBoundAccount.channel == "yyb",
                UserBoundAccount.external_ref == ext_ref,
            )
        )
        if existing is not None:
            raise AppError(409, "ACCOUNT_ALREADY_BOUND", "该应用宝账号已被绑定，如需更换归属请使用「转移」")

        eff_slots = effective_slots(target, db=db)
        if payload.force_slot:
            # Admin override: atomically increment slot_used without upper bound check
            db.execute(
                update(User)
                .where(User.id == target.id)
                .values(slot_used=func.coalesce(User.slot_used, 0) + 1)
            )
        else:
            allocate_slot_atomic(db, target.id, eff_slots)

        meta: dict[str, Any] = {
            "login_channel": (payload.login_channel or "pcmgr").strip().lower(),
            "last_keepalive_ok": True,
            "last_keepalive_message": "管理员分配绑定",
            "assigned_by": admin.email,
            "synced_at": now_ts,
        }
        if payload.yyb_id is not None:
            meta["yyb_id"] = int(payload.yyb_id)
        if payload.avatar.strip():
            meta["avatar"] = payload.avatar.strip()
        if payload.remark.strip():
            meta["remark"] = payload.remark.strip()

        acct = UserBoundAccount(
            user_id=target.id,
            endpoint_id=ep.id,
            channel="yyb",
            external_ref=ext_ref,
            nickname=(payload.nickname.strip() or ext_ref)[:120],
            remark=payload.remark.strip()[:100],
            status="active",
            meta_json=json.dumps(meta, ensure_ascii=False),
            created_at=now_ts,
            updated_at=now_ts,
        )
        try:
            with db.begin_nested():
                db.add(acct)
                db.flush()
        except IntegrityError:
            raise AppError(409, "ACCOUNT_ALREADY_BOUND", "该应用宝账号已被其他操作绑定")

        write_audit_log(
            db,
            admin,
            "admin.bound_account.assign",
            "user_bound_account",
            acct.id,
            {},
            {
                "external_ref": ext_ref,
                "target_user_id": target.id,
                "target_email": target.email,
                "endpoint_id": ep.id,
                "force_slot": bool(payload.force_slot),
            },
        )
        push_notification(
            db,
            target.id,
            kind="account",
            title="应用宝账号已绑定",
            body=f"管理员已将应用宝账号「{acct.nickname}」绑定到您的名下，可前往活动中心报名。",
            ref_id=f"assign:{acct.id}",
        )
        return AdminYybAccountActionResponse(
            ok=True,
            message=f"已将「{acct.nickname}」分配给 {target.nickname or target.email}",
            account_id=acct.id,
        )


@router.post(
    "/yyb-accounts/assign",
    response_model=AdminYybAccountActionResponse,
    operation_id="adminAssignYybAccount",
)
async def assign_yyb_account(
    payload: AdminAssignYybAccountRequest,
    request: Request,
    admin: User = Depends(require_admin_async),
) -> AdminYybAccountActionResponse:
    res = await run_in_threadpool(_assign_yyb_account_sync, payload, admin)
    http_client = getattr(request.app.state, "http_client", None)
    await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)
    return res


def _transfer_yyb_account_sync(
    account_id: int,
    payload: AdminTransferYybAccountRequest,
    admin: User,
) -> tuple[AdminYybAccountActionResponse, list[int]]:
    now_ts = utc_iso()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if acct is None:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在")
        if acct.user_id == payload.target_user_id:
            raise AppError(400, "SAME_OWNER", "该账号已属于目标用户，无需转移")

        old_owner = db.get(User, acct.user_id)
        new_owner = db.get(User, payload.target_user_id)
        if new_owner is None:
            raise AppError(404, "USER_NOT_FOUND", "目标用户不存在")

        cancelled_count = 0
        affected_project_ids: list[int] = []
        if old_owner is not None:
            cancelled_count, affected_project_ids = cascade_remove_account_enrollments(
                db, acct.id, old_owner, reason_label="管理员转移账号"
            )
            release_slot_atomic(db, old_owner.id)

        eff_slots = effective_slots(new_owner, db=db)
        if payload.force_slot:
            db.execute(
                update(User)
                .where(User.id == new_owner.id)
                .values(slot_used=func.coalesce(User.slot_used, 0) + 1)
            )
        else:
            allocate_slot_atomic(db, new_owner.id, eff_slots)

        old_uid = acct.user_id
        old_email = old_owner.email if old_owner else f"UID#{old_uid}"
        acct.user_id = new_owner.id
        acct.updated_at = now_ts
        db.flush()

        # Revoke any active rebind links issued by previous owner
        db.execute(
            update(AccountRebindLink)
            .where(
                AccountRebindLink.bound_account_id == acct.id,
                AccountRebindLink.used_at.is_(None),
                AccountRebindLink.revoked_at.is_(None),
            )
            .values(revoked_at=now_ts)
        )

        write_audit_log(
            db,
            admin,
            "admin.bound_account.transfer",
            "user_bound_account",
            acct.id,
            {"user_id": old_uid, "email": old_email},
            {
                "user_id": new_owner.id,
                "email": new_owner.email,
                "cancelled_enrollments": cancelled_count,
                "force_slot": bool(payload.force_slot),
            },
        )
        if old_owner is not None:
            push_notification(
                db,
                old_owner.id,
                kind="account",
                title="应用宝账号已移出",
                body=f"管理员已将账号「{acct.nickname or acct.external_ref}」转移给其他用户，并已释放 1 个车位。",
                ref_id=f"transfer_out:{acct.id}:{now_ts}",
            )
        push_notification(
            db,
            new_owner.id,
            kind="account",
            title="收到应用宝账号转移",
            body=f"管理员已将账号「{acct.nickname or acct.external_ref}」转移到您的名下，可前往活动中心报名。",
            ref_id=f"transfer_in:{acct.id}:{now_ts}",
        )
        return (
            AdminYybAccountActionResponse(
                ok=True,
                message=(
                    f"已将「{acct.nickname or acct.external_ref}」转移给 {new_owner.nickname or new_owner.email}"
                    + (f"，原用户取消 {cancelled_count} 个关联活动" if cancelled_count else "")
                ),
                account_id=acct.id,
                cancelled_enrollments=cancelled_count,
            ),
            affected_project_ids,
        )


@router.post(
    "/yyb-accounts/{account_id}/transfer",
    response_model=AdminYybAccountActionResponse,
    operation_id="adminTransferYybAccount",
)
async def transfer_yyb_account(
    account_id: int,
    payload: AdminTransferYybAccountRequest,
    request: Request,
    admin: User = Depends(require_admin_async),
) -> AdminYybAccountActionResponse:
    res, affected_pids = await run_in_threadpool(
        _transfer_yyb_account_sync, account_id, payload, admin
    )
    http_client = getattr(request.app.state, "http_client", None)
    synced_ok = 0
    synced_fail = 0
    for pid in affected_pids:
        ok, sync_msg = await _sync_project_aggregated_to_ql(pid, client=http_client)
        if ok:
            synced_ok += 1
        else:
            synced_fail += 1
        await run_in_threadpool(_record_ql_sync_log, pid, f"[转移账号同步] {sync_msg}", ok)
    await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)
    if affected_pids:
        res.ql_sync_summary = f"上游同步成功 {synced_ok} 项" + (f"，失败 {synced_fail} 项" if synced_fail else "")
    return res


def _admin_unbind_yyb_account_sync(
    account_id: int,
    admin: User,
) -> tuple[str, int, list[int]]:
    now_ts = utc_iso()
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if acct is None:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在")
        owner = db.get(User, acct.user_id)
        nick = acct.nickname or acct.external_ref
        old_uid = acct.user_id
        old_email = owner.email if owner else f"UID#{old_uid}"

        cancelled_count = 0
        affected_project_ids: list[int] = []
        if owner is not None:
            cancelled_count, affected_project_ids = cascade_remove_account_enrollments(
                db, acct.id, owner, reason_label="管理员解绑账号"
            )

        db.execute(delete(UserBoundAccount).where(UserBoundAccount.id == account_id))
        if owner is not None:
            release_slot_atomic(db, owner.id)

        write_audit_log(
            db,
            admin,
            "admin.bound_account.unbind",
            "user_bound_account",
            account_id,
            {"user_id": old_uid, "email": old_email, "external_ref": acct.external_ref},
            {"cancelled_enrollments": cancelled_count},
        )
        if owner is not None:
            push_notification(
                db,
                owner.id,
                kind="account",
                title="应用宝账号已被解绑",
                body=f"管理员已解绑您的应用宝账号「{nick}」，已释放 1 个车位。",
                ref_id=f"admin_unbind:{account_id}:{now_ts}",
            )
        return nick, cancelled_count, affected_project_ids


@router.delete(
    "/yyb-accounts/{account_id}",
    response_model=AdminYybAccountActionResponse,
    operation_id="adminUnbindYybAccount",
)
async def admin_unbind_yyb_account(
    account_id: int,
    request: Request,
    admin: User = Depends(require_admin_async),
) -> AdminYybAccountActionResponse:
    nick, cancelled_count, affected_pids = await run_in_threadpool(
        _admin_unbind_yyb_account_sync, account_id, admin
    )
    http_client = getattr(request.app.state, "http_client", None)
    synced_ok = 0
    synced_fail = 0
    for pid in affected_pids:
        ok, sync_msg = await _sync_project_aggregated_to_ql(pid, client=http_client)
        if ok:
            synced_ok += 1
        else:
            synced_fail += 1
        await run_in_threadpool(_record_ql_sync_log, pid, f"[管理员解绑同步] {sync_msg}", ok)
    await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)
    ql_summary = ""
    if affected_pids:
        ql_summary = f"上游同步成功 {synced_ok} 项" + (f"，失败 {synced_fail} 项" if synced_fail else "")
    return AdminYybAccountActionResponse(
        ok=True,
        message=(
            f"已解绑「{nick}」并释放 1 个车位"
            + (f"，级联取消 {cancelled_count} 个活动" if cancelled_count else "")
        ),
        account_id=account_id,
        cancelled_enrollments=cancelled_count,
        ql_sync_summary=ql_summary,
    )


def _admin_create_rebind_link_sync(
    account_id: int,
    admin: User,
) -> CreateRebindLinkResponse:
    now = utc_now()
    now_ts = utc_iso(now)
    exp_ts = utc_iso(now + timedelta(seconds=REBIND_LINK_TTL_SECONDS))
    raw_token = secrets.token_urlsafe(24)
    tok_hash = hash_rebind_token(raw_token)

    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.channel != "yyb":
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或不支持生成更新链接")

        db.execute(
            update(AccountRebindLink)
            .where(
                AccountRebindLink.bound_account_id == acct.id,
                AccountRebindLink.used_at.is_(None),
                AccountRebindLink.revoked_at.is_(None),
            )
            .values(revoked_at=now_ts)
        )
        link = AccountRebindLink(
            token_hash=tok_hash,
            user_id=acct.user_id,
            bound_account_id=acct.id,
            endpoint_id=acct.endpoint_id,
            qr_session_id=None,
            expires_at=exp_ts,
            used_at=None,
            revoked_at=None,
            created_at=now_ts,
        )
        db.add(link)
        db.flush()

        write_audit_log(
            db,
            admin,
            "admin.bound_account.rebind_link.create",
            "account_rebind_link",
            link.id,
            {},
            {
                "bound_account_id": acct.id,
                "owner_user_id": acct.user_id,
                "link_id": link.id,
                "expires_at": exp_ts,
            },
        )
        return CreateRebindLinkResponse(
            ok=True,
            link_id=link.id,
            token=raw_token,
            path=f"/rebind/{raw_token}",
            expires_at=exp_ts,
            expires_in_seconds=REBIND_LINK_TTL_SECONDS,
        )


@router.post(
    "/yyb-accounts/{account_id}/rebind-link",
    response_model=CreateRebindLinkResponse,
    operation_id="adminCreateYybRebindLink",
)
async def admin_create_yyb_rebind_link(
    account_id: int,
    admin: User = Depends(require_admin_async),
) -> CreateRebindLinkResponse:
    return await run_in_threadpool(_admin_create_rebind_link_sync, account_id, admin)
