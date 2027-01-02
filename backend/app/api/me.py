"""User bound accounts, container refresh, cascade unbind, and hosting slot management."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import secrets

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.activities import _record_ql_sync_log, _resolve_ql_sync_target
from app.core import db as core_db
from app.core.crypto import hash_rebind_token
from app.core.db import atomic_write_tx, get_db, utc_iso, utc_now
from app.core.errors import AppError
from app.deps import get_current_user, get_current_user_async
from app.models import (
    AccountRebindLink,
    Project,
    ProjectEnrollment,
    ServiceEndpoint,
    User,
    UserBoundAccount,
)
from app.core.redact import redact_text
from app.schemas.me import (
    AccountHostedJobOut,
    AccountHostedJobsResponse,
    AccountHostedRunOut,
    AccountHostedRunsResponse,
    AccountLogResponse,
    AccountPushConfigOut,
    AccountRunLogRequest,
    BoundAccountOut,
    CreateRebindLinkResponse,
    MyAccountsResponse,
    RefreshBoundAccountResponse,
    RunAccountJobRequest,
    RunAccountJobResponse,
    SyncYybAccountsResponse,
    ToggleAccountJobRequest,
    ToggleAccountJobResponse,
    UnbindBoundAccountResponse,
    UpdateAccountPushRequest,
    UpdateBoundAccountRemarkRequest,
    UpdateBoundAccountRemarkResponse,
)
from app.services import qinglong_async, yyb_async
from app.services.ledger import (
    allocate_slot_atomic,
    refund_enrollment_atomic,
    release_slot_atomic,
    write_audit_log,
)
from app.services.vip import effective_slots, parse_utc_iso
from app.services.yyb_async import YybError

router = APIRouter(prefix="/me", tags=["me"])


def _safe_meta(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _to_bound_account_out(
    row: UserBoundAccount,
    *,
    endpoint_name: str = "",
    endpoint_status: str = "standby",
    enrolled_projects_count: int = 0,
) -> BoundAccountOut:
    meta = _safe_meta(row.meta_json)
    login_channel = str(
        meta.get("login_channel") or meta.get("scan_product") or meta.get("effective_channel") or ""
    ).strip()
    avatar, _ = yyb_async.normalize_avatar_url(meta.get("avatar") or meta.get("headimgurl"))
    last_refresh_at = str(meta["last_refresh_at"]) if meta.get("last_refresh_at") else None
    last_keepalive_message = str(meta.get("last_keepalive_message") or "").strip()
    raw_ok = meta.get("last_keepalive_ok")
    last_keepalive_ok = bool(raw_ok) if isinstance(raw_ok, bool) else None
    raw_yyb_id = meta.get("id")
    yyb_id: int | None = None
    if raw_yyb_id is not None:
        try:
            yyb_id = int(raw_yyb_id)
        except (TypeError, ValueError):
            yyb_id = None
    proxy_mode = str(meta.get("proxy_mode") or "").strip().lower()
    proxy_label = str(meta.get("proxy_label") or meta.get("proxy_type") or "").strip()
    next_refresh_at = _epoch_to_iso(meta.get("next_refresh_at"))
    credential_expires_at = _epoch_to_iso(meta.get("credential_expires_at"))
    rescan_recommended = bool(meta.get("rescan_recommended"))
    renewal_health = str(meta.get("renewal_health") or "").strip().lower()
    return BoundAccountOut(
        id=row.id,
        user_id=row.user_id,
        endpoint_id=row.endpoint_id,
        endpoint_name=endpoint_name,
        endpoint_status=endpoint_status,
        channel=row.channel,  # type: ignore[arg-type]
        login_channel=login_channel,
        external_ref=row.external_ref,
        yyb_id=yyb_id,
        nickname=row.nickname,
        remark=row.remark or "",
        avatar=avatar,
        proxy_mode=proxy_mode,
        proxy_label=proxy_label,
        next_refresh_at=next_refresh_at,
        credential_expires_at=credential_expires_at,
        rescan_recommended=rescan_recommended,
        renewal_health=renewal_health,
        status=row.status,  # type: ignore[arg-type]
        last_refresh_at=last_refresh_at,
        last_keepalive_message=last_keepalive_message,
        last_keepalive_ok=last_keepalive_ok,
        enrolled_projects_count=enrolled_projects_count,
        meta=meta,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/accounts", response_model=MyAccountsResponse, operation_id="listMyAccounts")
def list_my_accounts(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MyAccountsResponse:
    rows = db.scalars(
        select(UserBoundAccount)
        .where(UserBoundAccount.user_id == user.id)
        .order_by(UserBoundAccount.id.desc())
    ).all()
    ep_ids = {r.endpoint_id for r in rows}
    ep_map: dict[int, tuple[str, str]] = {}
    if ep_ids:
        for ep in db.scalars(select(ServiceEndpoint).where(ServiceEndpoint.id.in_(ep_ids))).all():
            ep_map[ep.id] = (ep.name, ep.status if ep.enabled else "disabled")

    acct_ids = [r.id for r in rows]
    enroll_counts: dict[int, int] = {}
    if acct_ids:
        for acct_id, cnt in db.execute(
            select(ProjectEnrollment.bound_account_id, func.count(ProjectEnrollment.id))
            .where(
                ProjectEnrollment.user_id == user.id,
                ProjectEnrollment.status == "enrolled",
                ProjectEnrollment.bound_account_id.in_(acct_ids),
            )
            .group_by(ProjectEnrollment.bound_account_id)
        ).all():
            if acct_id is not None:
                enroll_counts[int(acct_id)] = int(cnt or 0)

    slot_eff = effective_slots(user, db=db)
    slot_used = max(0, int(user.slot_used or 0))
    slot_total = int(user.slot_total or 0)
    over_limit = slot_used > slot_eff

    return MyAccountsResponse(
        items=[
            _to_bound_account_out(
                r,
                endpoint_name=ep_map.get(r.endpoint_id, ("", "standby"))[0],
                endpoint_status=ep_map.get(r.endpoint_id, ("", "standby"))[1],
                enrolled_projects_count=enroll_counts.get(r.id, 0),
            )
            for r in rows
        ],
        slot_used=slot_used,
        slot_total=slot_total,
        slot_effective=slot_eff,
        over_limit=over_limit,
        can_bind_more=slot_used < slot_eff,
    )


def _load_account_for_refresh(account_id: int, user_id: int) -> tuple[int, str, str]:
    with core_db.SessionLocal() as db:
        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.user_id != user_id:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权操作")
        return acct.endpoint_id, acct.channel, acct.external_ref


def _persist_account_refresh(
    account_id: int,
    user_id: int,
    *,
    ok: bool,
    message: str,
    upstream_data: dict | None = None,
) -> BoundAccountOut:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.user_id != user_id:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权操作")
        now_ts = utc_iso()
        meta = _safe_meta(acct.meta_json)
        meta["last_refresh_at"] = now_ts
        meta["last_keepalive_ok"] = ok
        meta["last_keepalive_message"] = message[:240]
        if upstream_data:
            extracted_meta = yyb_async.extract_account_metadata(upstream_data)
            meta.update(extracted_meta)
            # In-place migrate legacy numeric row ID external_ref (e.g. "2") to canonical OpenID ("pcmgr:...")
            upstream_openid = str(upstream_data.get("openid") or "").strip()
            if (
                acct.channel == "yyb"
                and upstream_openid
                and acct.external_ref != upstream_openid
                and acct.external_ref.isdigit()
            ):
                conflict = db.scalar(
                    select(UserBoundAccount.id).where(
                        UserBoundAccount.channel == "yyb",
                        UserBoundAccount.external_ref == upstream_openid,
                        UserBoundAccount.id != acct.id,
                    )
                )
                if conflict is None:
                    acct.external_ref = upstream_openid
            new_nick = yyb_async.pick_account_nickname(upstream_data, "")
            if new_nick:
                acct.nickname = new_nick[:120]
        acct.status = "active" if ok else "expired"
        acct.meta_json = json.dumps(meta, ensure_ascii=False)
        acct.updated_at = now_ts
        db.flush()

        ep = db.get(ServiceEndpoint, acct.endpoint_id)
        ep_name = ep.name if ep else ""
        ep_status = (ep.status if ep.enabled else "disabled") if ep else "standby"
        cnt = int(
            db.scalar(
                select(func.count(ProjectEnrollment.id)).where(
                    ProjectEnrollment.user_id == user_id,
                    ProjectEnrollment.status == "enrolled",
                    ProjectEnrollment.bound_account_id == acct.id,
                )
            )
            or 0
        )
        return _to_bound_account_out(
            acct,
            endpoint_name=ep_name,
            endpoint_status=ep_status,
            enrolled_projects_count=cnt,
        )


@router.post(
    "/accounts/{account_id}/refresh",
    response_model=RefreshBoundAccountResponse,
    operation_id="refreshMyAccount",
)
async def refresh_my_account(
    account_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> RefreshBoundAccountResponse:
    ep_id, channel, external_ref = await run_in_threadpool(
        _load_account_for_refresh, account_id, user.id
    )
    if channel != "yyb":
        raise AppError(400, "UNSUPPORTED_CHANNEL", "当前仅支持刷新应用宝账号")

    http_client = getattr(request.app.state, "http_client", None)
    try:
        upstream = await yyb_async.refresh_account(ep_id, external_ref, client=http_client)
    except YybError as exc:
        await run_in_threadpool(
            _persist_account_refresh,
            account_id,
            user.id,
            ok=False,
            message=exc.message,
        )
        raise AppError(exc.status_code or 502, "YYB_REFRESH_FAILED", exc.message) from exc

    acct_out = await run_in_threadpool(
        _persist_account_refresh,
        account_id,
        user.id,
        ok=True,
        message="刷新成功，会话在线",
        upstream_data=upstream if isinstance(upstream, dict) else None,
    )
    return RefreshBoundAccountResponse(
        ok=True,
        message="已刷新应用宝账号状态",
        account=acct_out,
    )


def cascade_remove_account_enrollments(
    db: Session,
    account_id: int,
    owner_user: User,
    *,
    reason_label: str = "解绑账号",
) -> tuple[int, list[int]]:
    """Remove a bound account from all active enrollments of owner_user, refund pre-deadline, and return (cancelled_count, affected_project_ids)."""
    from app.api.notifications import push_notification

    affected_project_ids: list[int] = []
    seen_pids: set[int] = set()
    cancelled_count = 0

    enrollments = db.scalars(
        select(ProjectEnrollment).where(
            ProjectEnrollment.user_id == owner_user.id,
            ProjectEnrollment.status == "enrolled",
        )
    ).all()

    now = utc_now()
    now_ts = utc_iso(now)
    for enr in enrollments:
        prefs: dict = {}
        if enr.preferences_json:
            try:
                parsed = json.loads(enr.preferences_json)
                if isinstance(parsed, dict):
                    prefs = parsed
            except Exception:
                prefs = {}

        raw_ids = prefs.get("bound_account_ids")
        selected_ids: list[int] = []
        if isinstance(raw_ids, list):
            for x in raw_ids:
                if isinstance(x, int) and x not in selected_ids:
                    selected_ids.append(x)
        if not selected_ids and enr.bound_account_id is not None:
            selected_ids = [int(enr.bound_account_id)]

        if account_id not in selected_ids and enr.bound_account_id != account_id:
            continue

        project = db.get(Project, enr.project_id)
        if project is not None:
            from app.api.activities import ensure_activity_not_running

            ensure_activity_not_running(db, project)
            if project.id not in seen_pids:
                seen_pids.add(project.id)
                affected_project_ids.append(project.id)

        remaining = [aid for aid in selected_ids if aid != account_id]
        if remaining:
            prefs["bound_account_ids"] = remaining
            enr.bound_account_id = remaining[0]
            enr.preferences_json = json.dumps(prefs, ensure_ascii=False)
            enr.updated_at = now_ts
            continue

        if project is not None:
            deadline = parse_utc_iso(project.deadline_at)
            pre_deadline = deadline is None or now <= deadline
            if pre_deadline:
                refunded, refund_tx = refund_enrollment_atomic(
                    db, enr.id, owner_user, project_name=project.name
                )
                if refunded > 0:
                    bal = (
                        int(refund_tx.balance_after)
                        if refund_tx is not None
                        else int(owner_user.points_balance or 0)
                    )
                    push_notification(
                        db,
                        owner_user.id,
                        kind="points",
                        title="活动取消退分到账",
                        body=f"{reason_label}级联取消「{project.name}」，已退回 +{refunded / 100:.2f} PTS（余额 {bal / 100:.2f} PTS）。",
                        ref_id=f"refund:{enr.id}",
                    )
            else:
                db.execute(
                    update(ProjectEnrollment)
                    .where(
                        ProjectEnrollment.id == enr.id,
                        ProjectEnrollment.status == "enrolled",
                    )
                    .values(status="cancelled", updated_at=now_ts)
                )
            db.execute(
                update(Project)
                .where(Project.id == project.id)
                .values(
                    enrolled_count=case(
                        (Project.enrolled_count > 0, Project.enrolled_count - 1),
                        else_=0,
                    )
                )
            )
        else:
            db.execute(
                update(ProjectEnrollment)
                .where(ProjectEnrollment.id == enr.id)
                .values(status="cancelled", updated_at=now_ts)
            )
        cancelled_count += 1

    return cancelled_count, affected_project_ids


def _unbind_my_account_sync(
    account_id: int,
    user_id: int,
) -> tuple[int, list[int]]:
    """Delete bound account, release 1 slot, update/cancel multi-account enrollments, return affected project IDs."""
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        user = db.get(User, user_id)
        if not user:
            raise AppError(401, "AUTH_REQUIRED", "请先登录")

        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.user_id != user_id:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权解绑")

        cancelled_count, affected_project_ids = cascade_remove_account_enrollments(
            db, account_id, user, reason_label="解绑账号"
        )

        res = db.execute(
            delete(UserBoundAccount).where(
                UserBoundAccount.id == account_id,
                UserBoundAccount.user_id == user_id,
            )
        )
        if res.rowcount != 1:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权解绑")
        release_slot_atomic(db, user_id)

    return cancelled_count, affected_project_ids


@router.delete(
    "/accounts/{account_id}",
    response_model=UnbindBoundAccountResponse,
    operation_id="unbindMyAccount",
)
async def unbind_my_account(
    account_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> UnbindBoundAccountResponse:
    from app.api.activities import _sync_project_aggregated_to_ql

    cancelled_count, affected_project_ids = await run_in_threadpool(
        _unbind_my_account_sync, account_id, user.id
    )

    synced_ok = 0
    synced_fail = 0
    http_client = getattr(request.app.state, "http_client", None)
    for pid in affected_project_ids:
        ok, sync_msg = await _sync_project_aggregated_to_ql(pid, client=http_client)
        if ok:
            synced_ok += 1
        else:
            synced_fail += 1
        await run_in_threadpool(
            _record_ql_sync_log,
            pid,
            f"[解绑清理同步] {sync_msg}",
            ok,
        )

    ql_summary = ""
    if affected_project_ids:
        ql_summary = f"上游同步成功 {synced_ok} 项" + (f"，失败 {synced_fail} 项" if synced_fail else "")

    parts = ["已解绑托管账号并释放 1 个车位"]
    if cancelled_count > 0:
        parts.append(f"已同步取消 {cancelled_count} 个关联活动")
    if ql_summary:
        parts.append(ql_summary)

    return UnbindBoundAccountResponse(
        ok=True,
        message=" · ".join(parts),
        cancelled_enrollments=cancelled_count,
        ql_sync_summary=ql_summary,
    )


def _epoch_to_iso(val: object) -> str | None:
    if isinstance(val, (int, float)) and val > 0:
        try:
            return datetime.fromtimestamp(float(val), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, OSError):
            return None
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def _pick_yyb_nickname(acc: dict, fallback_ref: str) -> str:
    for key in ("remark", "alias", "nickname"):
        raw = acc.get(key)
        if raw is None:
            continue
        cleaned = str(raw).strip().replace("\u3000", "").replace("\xa0", "").strip()
        if cleaned:
            return str(raw).strip()[:120]
    return fallback_ref[:120]


def _pick_yyb_ref(acc: dict) -> str:
    openid = str(acc.get("openid") or "").strip()
    if openid:
        return openid
    return yyb_async.extract_account_ref(acc)


def _list_enabled_yyb_endpoint_ids(endpoint_id: int | None = None) -> list[int]:
    with core_db.SessionLocal() as db:
        if endpoint_id is not None:
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None or ep.kind != "yyb":
                raise AppError(404, "ENDPOINT_NOT_FOUND", "指定的应用宝端点不存在")
            return [ep.id]
        return list(
            db.scalars(
                select(ServiceEndpoint.id)
                .where(ServiceEndpoint.kind == "yyb", ServiceEndpoint.enabled.is_(True))
                .order_by(ServiceEndpoint.id.asc())
            ).all()
        )


def _upsert_yyb_accounts_for_admin(
    admin_user_id: int,
    endpoint_id: int,
    upstream_accounts: list[dict],
    *,
    import_unbound: bool = False,
) -> tuple[int, int, int, int]:
    imported = 0
    updated = 0
    marked_offline = 0
    skipped = 0
    now_ts = utc_iso()
    seen_refs: set[str] = set()

    with core_db.SessionLocal() as db, atomic_write_tx(db):
        admin_user = db.get(User, admin_user_id)
        if admin_user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        eff_slots = effective_slots(admin_user, db=db)

        for raw in upstream_accounts:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            try:
                external_ref = _pick_yyb_ref(raw)
            except YybError:
                skipped += 1
                continue
            seen_refs.add(external_ref)

            nickname = yyb_async.pick_account_nickname(raw, external_ref)
            scan_product = str(
                raw.get("scan_product") or raw.get("product") or raw.get("channel") or "pcmgr"
            ).strip().lower()
            raw_status = str(raw.get("status") or "").strip().lower()
            is_alive = raw_status in ("alive", "active", "online", "ok")
            mapped_status = "active" if is_alive else "expired"
            extracted_meta = yyb_async.extract_account_metadata(raw)
            last_checked_iso = (
                _epoch_to_iso(raw.get("last_checked_at"))
                or _epoch_to_iso(raw.get("updated_at"))
                or now_ts
            )

            existing = db.scalar(
                select(UserBoundAccount).where(
                    UserBoundAccount.channel == "yyb",
                    UserBoundAccount.endpoint_id == endpoint_id,
                    UserBoundAccount.external_ref == external_ref,
                )
            )
            # In-place reconcile legacy numeric ID row (e.g. external_ref="2") with canonical OpenID
            if existing is None and raw.get("id") is not None:
                legacy_ref = str(raw.get("id")).strip()
                if legacy_ref and legacy_ref != external_ref:
                    legacy_row = db.scalar(
                        select(UserBoundAccount).where(
                            UserBoundAccount.user_id == admin_user_id,
                            UserBoundAccount.channel == "yyb",
                            UserBoundAccount.endpoint_id == endpoint_id,
                            UserBoundAccount.external_ref == legacy_ref,
                        )
                    )
                    if legacy_row is not None:
                        conflict = db.scalar(
                            select(UserBoundAccount.id).where(
                                UserBoundAccount.channel == "yyb",
                                UserBoundAccount.external_ref == external_ref,
                                UserBoundAccount.id != legacy_row.id,
                            )
                        )
                        if conflict is None:
                            legacy_row.external_ref = external_ref
                            existing = legacy_row

            if existing is not None:
                if existing.user_id != admin_user_id:
                    skipped += 1
                    continue
                prev_meta = _safe_meta(existing.meta_json)
                prev_meta.update(extracted_meta)
                prev_meta["login_channel"] = scan_product
                prev_meta["effective_channel"] = scan_product
                prev_meta["last_refresh_at"] = last_checked_iso
                prev_meta["last_keepalive_ok"] = is_alive
                prev_meta["last_keepalive_message"] = "容器同步：在线" if is_alive else f"容器同步：{raw_status or '离线'}"
                prev_meta["synced_at"] = now_ts
                existing.nickname = nickname
                existing.status = mapped_status
                existing.meta_json = json.dumps(prev_meta, ensure_ascii=False)
                existing.updated_at = now_ts
                updated += 1
            else:
                if not import_unbound:
                    skipped += 1
                    continue
                try:
                    allocate_slot_atomic(db, admin_user_id, eff_slots)
                except AppError:
                    skipped += 1
                    continue
                meta_dict: dict = dict(extracted_meta)
                meta_dict["login_channel"] = scan_product
                meta_dict["effective_channel"] = scan_product
                meta_dict["last_refresh_at"] = last_checked_iso
                meta_dict["last_keepalive_ok"] = is_alive
                meta_dict["last_keepalive_message"] = "容器同步：在线" if is_alive else f"容器同步：{raw_status or '离线'}"
                meta_dict["synced_at"] = now_ts
                db.add(
                    UserBoundAccount(
                        user_id=admin_user_id,
                        endpoint_id=endpoint_id,
                        channel="yyb",
                        external_ref=external_ref,
                        nickname=nickname,
                        status=mapped_status,
                        meta_json=json.dumps(meta_dict, ensure_ascii=False),
                        created_at=now_ts,
                        updated_at=now_ts,
                    )
                )
                imported += 1

        # Mark admin's local accounts missing from upstream as offline (never auto-delete)
        local_rows = db.scalars(
            select(UserBoundAccount).where(
                UserBoundAccount.user_id == admin_user_id,
                UserBoundAccount.endpoint_id == endpoint_id,
                UserBoundAccount.channel == "yyb",
            )
        ).all()
        for row in local_rows:
            if row.external_ref not in seen_refs and row.status != "disabled":
                prev_meta = _safe_meta(row.meta_json)
                prev_meta["last_keepalive_ok"] = False
                prev_meta["last_keepalive_message"] = "容器内未检测到该账号"
                prev_meta["synced_at"] = now_ts
                row.status = "expired"
                row.meta_json = json.dumps(prev_meta, ensure_ascii=False)
                row.updated_at = now_ts
                marked_offline += 1

    return imported, updated, marked_offline, skipped


@router.post(
    "/accounts/sync-yyb",
    response_model=SyncYybAccountsResponse,
    operation_id="syncMyYybAccounts",
)
async def sync_my_yyb_accounts(
    request: Request,
    endpoint_id: int | None = None,
    import_unbound: bool = False,
    user: User = Depends(get_current_user_async),
) -> SyncYybAccountsResponse:
    if user.role != "admin":
        raise AppError(403, "ADMIN_REQUIRED", "仅管理员可执行应用宝容器账号同步")

    ep_ids = await run_in_threadpool(_list_enabled_yyb_endpoint_ids, endpoint_id)
    if not ep_ids:
        raise AppError(404, "YYB_ENDPOINT_STANDBY", "未找到已启用的应用宝端点")

    http_client = getattr(request.app.state, "http_client", None)
    total_imported = 0
    total_updated = 0
    total_offline = 0
    total_skipped = 0

    for ep_id in ep_ids:
        try:
            upstream = await yyb_async.list_accounts(ep_id, client=http_client)
        except YybError as exc:
            raise AppError(exc.status_code or 502, "YYB_SYNC_FAILED", exc.message) from exc
        imp, upd, off, skp = await run_in_threadpool(
            _upsert_yyb_accounts_for_admin,
            user.id,
            ep_id,
            upstream,
            import_unbound=import_unbound,
        )
        total_imported += imp
        total_updated += upd
        total_offline += off
        total_skipped += skp

    parts = [f"新增 {total_imported}", f"更新 {total_updated}"]
    if total_offline:
        parts.append(f"标记离线 {total_offline}")
    if total_skipped:
        parts.append(f"跳过 {total_skipped}")

    await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)

    return SyncYybAccountsResponse(
        ok=True,
        message=f"容器同步完成：{' · '.join(parts)}",
        imported=total_imported,
        updated=total_updated,
        marked_offline=total_offline,
        skipped=total_skipped,
    )


def _save_remark_local(
    account_id: int,
    user_id: int,
    user_role: str,
    remark: str,
    *,
    synced_upstream: bool = False,
) -> tuple[BoundAccountOut, str, int, str]:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if not acct:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "未找到该绑定账号")
        if acct.user_id != user_id and user_role != "admin":
            raise AppError(403, "FORBIDDEN", "无权修改他人的账号备注")

        actor = db.get(User, user_id)
        old_remark = acct.remark or ""
        acct.remark = remark
        if synced_upstream:
            meta = _safe_meta(acct.meta_json)
            meta["remark"] = remark
            acct.meta_json = json.dumps(meta, ensure_ascii=False)
        acct.updated_at = utc_iso()
        if not synced_upstream and actor is not None:
            write_audit_log(
                db,
                actor,
                "bound_account.remark.update",
                "user_bound_account",
                acct.id,
                {"remark": old_remark},
                {"remark": remark},
            )
        db.flush()
        ep = db.get(ServiceEndpoint, acct.endpoint_id)
        ep_name = ep.name if ep else ""
        ep_status = (ep.status if ep.enabled else "disabled") if ep else "standby"
        enrolled_cnt = int(
            db.scalar(
                select(func.count(ProjectEnrollment.id)).where(
                    ProjectEnrollment.user_id == acct.user_id,
                    ProjectEnrollment.status == "enrolled",
                    ProjectEnrollment.bound_account_id == acct.id,
                )
            )
            or 0
        )
        out = _to_bound_account_out(
            acct,
            endpoint_name=ep_name,
            endpoint_status=ep_status,
            enrolled_projects_count=enrolled_cnt,
        )
        return out, acct.channel, acct.endpoint_id, acct.external_ref


@router.patch(
    "/bound-accounts/{account_id}/remark",
    response_model=UpdateBoundAccountRemarkResponse,
    operation_id="updateBoundAccountRemark",
)
async def update_bound_account_remark(
    account_id: int,
    payload: UpdateBoundAccountRemarkRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> UpdateBoundAccountRemarkResponse:
    remark = (payload.remark or "").strip()
    if len(remark) > 100:
        raise AppError(400, "REMARK_TOO_LONG", "备注长度不能超过 100 个字符")

    out, channel, ep_id, external_ref = await run_in_threadpool(
        _save_remark_local, account_id, user.id, user.role, remark, synced_upstream=False
    )

    if channel != "yyb":
        return UpdateBoundAccountRemarkResponse(
            ok=True,
            synced_to_upstream=False,
            message="备注已保存",
            account=out,
        )

    http_client = getattr(request.app.state, "http_client", None)
    try:
        await yyb_async.set_remark(ep_id, external_ref, remark, client=http_client)
    except YybError:
        await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)
        return UpdateBoundAccountRemarkResponse(
            ok=True,
            synced_to_upstream=False,
            message="本地备注已保存，但同步至应用宝容器失败（容器离线或暂不可用）",
            account=out,
        )

    out, _, _, _ = await run_in_threadpool(
        _save_remark_local, account_id, user.id, user.role, remark, synced_upstream=True
    )
    await qinglong_async.sync_yyb_account_names_to_ql(None, client=http_client)
    return UpdateBoundAccountRemarkResponse(
        ok=True,
        synced_to_upstream=True,
        message="备注已保存并同步至应用宝容器",
        account=out,
    )


REBIND_LINK_TTL_SECONDS = 1800


def _create_rebind_link_sync(account_id: int, user_id: int) -> CreateRebindLinkResponse:
    now = utc_now()
    now_ts = utc_iso(now)
    exp_ts = utc_iso(now + timedelta(seconds=REBIND_LINK_TTL_SECONDS))
    raw_token = secrets.token_urlsafe(24)
    tok_hash = hash_rebind_token(raw_token)

    with core_db.SessionLocal() as db, atomic_write_tx(db):
        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.user_id != user_id:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权操作")
        if acct.channel != "yyb":
            raise AppError(400, "UNSUPPORTED_CHANNEL", "当前仅支持为应用宝账号生成更新链接")

        # Single-active mutex: revoke any prior unused links for this bound account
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
            user_id=user_id,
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

        actor = db.get(User, user_id)
        if actor is not None:
            write_audit_log(
                db,
                actor,
                "bound_account.rebind_link.create",
                "account_rebind_link",
                link.id,
                {},
                {
                    "bound_account_id": acct.id,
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
    "/accounts/{account_id}/rebind-link",
    response_model=CreateRebindLinkResponse,
    operation_id="createMyAccountRebindLink",
)
async def create_my_account_rebind_link(
    account_id: int,
    user: User = Depends(get_current_user_async),
) -> CreateRebindLinkResponse:
    return await run_in_threadpool(_create_rebind_link_sync, account_id, user.id)


# ---------------------------------------------------------------------------
# Per-Account YYB-Go Independent Push & Hosted Jobs / Runs
# ---------------------------------------------------------------------------

_MAX_HOSTED_LOG_CHARS = 64_000
_VALID_PUSH_CHANNELS = frozenset({"none", "serverchan", "pushplus", "qywx", "webhook"})


def _load_owned_yyb_account(account_id: int, user_id: int) -> tuple[int, str, str]:
    """Verify current user owns this YYB bound account and return (endpoint_id, external_ref, nickname)."""
    with core_db.SessionLocal() as db:
        acct = db.get(UserBoundAccount, account_id)
        if acct is None or acct.user_id != user_id:
            raise AppError(404, "BOUND_ACCOUNT_NOT_FOUND", "托管账号不存在或无权操作")
        if acct.channel != "yyb":
            raise AppError(400, "UNSUPPORTED_CHANNEL", "当前仅支持应用宝托管账号")
        return acct.endpoint_id, acct.external_ref, acct.nickname or acct.external_ref


def _map_yyb_hosted_error(exc: YybError) -> AppError:
    msg = redact_text(exc.message or "应用宝容器请求失败")
    if exc.code in ("ENDPOINT_STANDBY", "ENDPOINT_DISABLED", "YYB_STANDBY", "YYB_DISABLED"):
        return AppError(503, exc.code, "所属应用宝容器当前处于离线或 STANDBY 状态，暂不可用")
    if "面板 OpenAPI 未配置" in msg or ("青龙" in msg and "未配置" in msg):
        return AppError(
            503,
            "YYB_QINGLONG_NOT_CONFIGURED",
            "应用宝容器尚未对接青龙面板，请联系管理员在 YYB 容器中完成配置",
        )
    if exc.status_code == 409 or "子成员" in msg:
        return AppError(409, "YYB_FLEET_MEMBER_NOT_ALLOWED", msg)
    if exc.status_code == 400:
        return AppError(400, "YYB_BAD_REQUEST", msg)
    status = exc.status_code if exc.status_code in (400, 401, 403, 404, 409, 502, 503) else 502
    return AppError(status, exc.code or "YYB_ERROR", msg)


def _sanitize_hosted_log(raw: object) -> tuple[str, bool]:
    text = redact_text(str(raw or ""))
    if len(text) > _MAX_HOSTED_LOG_CHARS:
        return text[-_MAX_HOSTED_LOG_CHARS:], True
    return text, False


def _normalize_push_out(data: dict) -> AccountPushConfigOut:
    raw_ch = str(data.get("channel") or "none").strip().lower()
    ch = raw_ch if raw_ch in _VALID_PUSH_CHANNELS else "none"
    return AccountPushConfigOut(
        channel=ch,  # type: ignore[arg-type]
        token_configured=bool(data.get("token_configured")),
        topic_configured=bool(data.get("topic_configured")),
    )


def _write_user_account_audit(
    user: User,
    action: str,
    account_id: int,
    after_obj: dict,
) -> None:
    with core_db.SessionLocal() as db, atomic_write_tx(db):
        write_audit_log(
            db,
            user,
            action=action,
            target_type="user_bound_account",
            target_id=account_id,
            before_obj={},
            after_obj=after_obj,
        )


@router.get(
    "/accounts/{account_id}/push",
    response_model=AccountPushConfigOut,
    operation_id="getMyAccountPush",
)
async def get_my_account_push(
    account_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> AccountPushConfigOut:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.push_config(ep_id, ref, client=http_client)
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc
    return _normalize_push_out(data)


@router.put(
    "/accounts/{account_id}/push",
    response_model=AccountPushConfigOut,
    operation_id="updateMyAccountPush",
)
async def update_my_account_push(
    account_id: int,
    payload: UpdateAccountPushRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> AccountPushConfigOut:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    clean_token = payload.token.strip()
    if payload.channel == "webhook" and clean_token:
        lower = clean_token.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise AppError(400, "INVALID_WEBHOOK_URL", "Webhook 地址必须以 http:// 或 https:// 开头")

    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.update_push_config(
            ep_id,
            ref,
            channel=payload.channel,
            token=clean_token,
            topic=payload.topic.strip() if payload.topic is not None else None,
            client=http_client,
        )
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    # Audit without ever logging raw push tokens, topics, or webhook URLs
    await run_in_threadpool(
        _write_user_account_audit,
        user,
        "bound_account.push.update",
        account_id,
        {
            "channel": payload.channel,
            "credential_updated": bool(clean_token),
            "topic_updated": payload.topic is not None,
        },
    )
    return _normalize_push_out(data)


@router.get(
    "/accounts/{account_id}/jobs",
    response_model=AccountHostedJobsResponse,
    operation_id="listMyAccountJobs",
)
async def list_my_account_jobs(
    account_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> AccountHostedJobsResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.hosted_jobs(ep_id, ref, client=http_client)
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    raw_jobs = data.get("jobs") if isinstance(data.get("jobs"), list) else []
    items: list[AccountHostedJobOut] = []
    for row in raw_jobs:
        if not isinstance(row, dict) or not row.get("script_key"):
            continue
        items.append(
            AccountHostedJobOut(
                script_key=str(row.get("script_key") or ""),
                name=str(row.get("name") or row.get("script_key") or ""),
                schedule=str(row.get("schedule") or ""),
                provisioned=bool(row.get("provisioned")),
                enabled=bool(row.get("enabled")),
                running=bool(row.get("running")),
                ql_cron_id=int(row["ql_cron_id"]) if row.get("ql_cron_id") is not None else None,
                last_execution_at=int(row.get("last_execution_at") or 0),
                last_running_time=int(row.get("last_running_time") or 0),
                global_task_active=bool(row.get("global_task_active")),
            )
        )
    return AccountHostedJobsResponse(items=items, count=len(items))


@router.put(
    "/accounts/{account_id}/jobs/enable",
    response_model=ToggleAccountJobResponse,
    operation_id="toggleMyAccountJob",
)
async def toggle_my_account_job(
    account_id: int,
    payload: ToggleAccountJobRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> ToggleAccountJobResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.enable_hosted_job(
            ep_id,
            ref,
            payload.script_key.strip(),
            payload.enabled,
            client=http_client,
        )
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    await run_in_threadpool(
        _write_user_account_audit,
        user,
        "bound_account.job.toggle",
        account_id,
        {"script_key": payload.script_key.strip(), "enabled": payload.enabled},
    )
    return ToggleAccountJobResponse(
        ok=True,
        enabled=bool(data.get("enabled", payload.enabled)),
        provisioned=bool(data.get("provisioned", True)),
        ql_cron_id=int(data["ql_cron_id"]) if data.get("ql_cron_id") is not None else None,
    )


@router.post(
    "/accounts/{account_id}/jobs/run",
    response_model=RunAccountJobResponse,
    operation_id="runMyAccountJob",
)
async def run_my_account_job(
    account_id: int,
    payload: RunAccountJobRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> RunAccountJobResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.run_hosted_job(
            ep_id,
            ref,
            payload.script_key.strip(),
            client=http_client,
        )
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    await run_in_threadpool(
        _write_user_account_audit,
        user,
        "bound_account.job.run",
        account_id,
        {"script_key": payload.script_key.strip(), "ql_cron_id": data.get("ql_cron_id")},
    )
    return RunAccountJobResponse(
        ok=True,
        started=bool(data.get("started", True)),
        script_key=str(data.get("script_key") or payload.script_key.strip()),
        name=str(data.get("name") or ""),
        ql_cron_id=int(data["ql_cron_id"]) if data.get("ql_cron_id") is not None else None,
        submitted_at=int(data.get("submitted_at") or 0),
    )


@router.get(
    "/accounts/{account_id}/jobs/log",
    response_model=AccountLogResponse,
    operation_id="getMyAccountJobLog",
)
async def get_my_account_job_log(
    account_id: int,
    request: Request,
    script_key: str = Query(..., min_length=1, max_length=200),
    user: User = Depends(get_current_user_async),
) -> AccountLogResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.hosted_job_log(ep_id, ref, script_key.strip(), client=http_client)
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    sanitized, truncated = _sanitize_hosted_log(data.get("log"))
    return AccountLogResponse(
        script_key=str(data.get("script_key") or script_key.strip()),
        log_key="",
        log=sanitized,
        truncated=truncated,
    )


@router.get(
    "/accounts/{account_id}/runs",
    response_model=AccountHostedRunsResponse,
    operation_id="listMyAccountRuns",
)
async def list_my_account_runs(
    account_id: int,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> AccountHostedRunsResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.hosted_runs(ep_id, ref, client=http_client)
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    raw_runs = data.get("runs") if isinstance(data.get("runs"), list) else []
    items: list[AccountHostedRunOut] = []
    for row in raw_runs:
        if not isinstance(row, dict) or not row.get("log_key"):
            continue
        items.append(
            AccountHostedRunOut(
                script_key=str(row.get("script_key") or ""),
                name=str(row.get("name") or row.get("script_key") or ""),
                ql_cron_id=int(row["ql_cron_id"]) if row.get("ql_cron_id") is not None else None,
                log_key=str(row.get("log_key") or ""),
                started_at=int(row.get("started_at") or 0),
                size=int(row.get("size") or 0),
                running=bool(row.get("running")),
                status=str(row.get("status") or ""),
            )
        )
    return AccountHostedRunsResponse(items=items, count=len(items))


@router.post(
    "/accounts/{account_id}/runs/log",
    response_model=AccountLogResponse,
    operation_id="getMyAccountRunLog",
)
async def get_my_account_run_log(
    account_id: int,
    payload: AccountRunLogRequest,
    request: Request,
    user: User = Depends(get_current_user_async),
) -> AccountLogResponse:
    ep_id, ref, _ = await run_in_threadpool(_load_owned_yyb_account, account_id, user.id)
    http_client = getattr(request.app.state, "http_client", None)
    try:
        data = await yyb_async.hosted_run_log(
            ep_id,
            ref,
            payload.log_key.strip(),
            script_key=payload.script_key.strip(),
            client=http_client,
        )
    except YybError as exc:
        raise _map_yyb_hosted_error(exc) from exc

    sanitized, truncated = _sanitize_hosted_log(data.get("log"))
    return AccountLogResponse(
        script_key=str(data.get("script_key") or payload.script_key.strip()),
        log_key=str(data.get("log_key") or payload.log_key.strip()),
        log=sanitized,
        truncated=truncated,
    )
