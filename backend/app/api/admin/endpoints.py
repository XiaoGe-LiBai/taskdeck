"""Admin multi-instance QingLong / YYB endpoint CRUD, HKDF masking, SSRF guard & check."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.crypto import (
    decrypt_endpoint_fields,
    encrypt_secret,
    mask_secret,
    resolve_secret_update,
)
from app.core.db import atomic_write_tx, run_in_db, utc_iso
from app.core.errors import AppError
from app.core.ssrf import validate_endpoint_url
from app.deps import require_admin_async
from app.models import Project, RuntimeJob, ServiceEndpoint, User, UserBoundAccount
from app.schemas.admin import (
    ENDPOINT_SECRET_FIELDS,
    EndpointCheckResponse,
    EndpointCreate,
    EndpointListResponse,
    EndpointOut,
    EndpointUpdate,
)
from app.schemas.common import ActionMessageResponse
from app.services import daidai_async, qinglong_async, yyb_async
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-endpoints"])


def _load_endpoint_ref_counts(
    db,
    endpoint_ids: list[int],
) -> tuple[dict[int, int], dict[int, int], dict[str, int]]:
    if not endpoint_ids:
        return {}, {}, {}
    proj_counts: dict[int, int] = {eid: 0 for eid in endpoint_ids}
    projects = db.execute(
        select(Project.id, Project.endpoint_id, Project.ql_endpoint_id).where(
            or_(
                Project.endpoint_id.in_(endpoint_ids),
                Project.ql_endpoint_id.in_(endpoint_ids),
            )
        )
    ).all()
    for _, eid, ql_id in projects:
        seen: set[int] = set()
        if eid in proj_counts:
            proj_counts[eid] += 1
            seen.add(eid)
        if ql_id in proj_counts and ql_id not in seen:
            proj_counts[ql_id] += 1

    acct_rows = db.execute(
        select(UserBoundAccount.endpoint_id, func.count(UserBoundAccount.id))
        .where(UserBoundAccount.endpoint_id.in_(endpoint_ids))
        .group_by(UserBoundAccount.endpoint_id)
    ).all()
    acct_counts = {int(eid): int(cnt) for eid, cnt in acct_rows}

    job_rows = db.execute(
        select(RuntimeJob.channel, func.count(RuntimeJob.id))
        .where(RuntimeJob.enabled.is_(True))
        .group_by(RuntimeJob.channel)
    ).all()
    job_counts_by_kind = {str(ch): int(cnt) for ch, cnt in job_rows}

    return proj_counts, acct_counts, job_counts_by_kind


def _endpoint_to_out(
    ep: ServiceEndpoint,
    *,
    project_ref_count: int = 0,
    bound_account_count: int = 0,
    runtime_job_count: int = 0,
    scan_settings_supported: bool | None = None,
    active_scan_channel: str | None = None,
) -> EndpointOut:
    decrypted, any_degraded = decrypt_endpoint_fields(
        {
            "client_id": ep.client_id_enc,
            "client_secret": ep.client_secret_enc,
            "username": ep.username_enc,
            "password": ep.password_enc,
            "integration_token": ep.integration_token_enc,
        }
    )

    flags_and_masks: dict[str, str | bool] = {}
    for field in ENDPOINT_SECRET_FIELDS:
        enc_val = getattr(ep, f"{field}_enc")
        has_flag = bool(enc_val)
        if not has_flag:
            mask_val = ""
        elif decrypted[field] is not None:
            mask_val = mask_secret(decrypted[field])
        else:
            mask_val = "[KEY_MISMATCH]"
        flags_and_masks[f"has_{field}"] = has_flag
        flags_and_masks[f"{field}_mask"] = mask_val

    eff_status = ep.status
    eff_msg = ep.last_message or ""
    if any_degraded and ep.enabled and ep.status != "disabled":
        eff_status = "degraded"
        if not eff_msg:
            eff_msg = "密钥变更，请重新录入凭据"

    return EndpointOut(
        id=ep.id,
        kind=ep.kind,  # type: ignore[arg-type]
        name=ep.name,
        base_url=ep.base_url,
        lan_warning=bool(ep.lan_warning),
        enabled=bool(ep.enabled),
        status=eff_status,  # type: ignore[arg-type]
        default_scan_channel=str(ep.default_scan_channel or "pcmgr"),
        note=str(ep.note or ""),
        sort_order=int(ep.sort_order or 0),
        is_default=bool(ep.is_default),
        project_ref_count=project_ref_count,
        bound_account_count=bound_account_count,
        runtime_job_count=runtime_job_count,
        scan_settings_supported=scan_settings_supported,
        active_scan_channel=active_scan_channel,
        has_client_id=bool(flags_and_masks["has_client_id"]),
        client_id_mask=str(flags_and_masks["client_id_mask"]),
        has_client_secret=bool(flags_and_masks["has_client_secret"]),
        client_secret_mask=str(flags_and_masks["client_secret_mask"]),
        has_username=bool(flags_and_masks["has_username"]),
        username_mask=str(flags_and_masks["username_mask"]),
        has_password=bool(flags_and_masks["has_password"]),
        password_mask=str(flags_and_masks["password_mask"]),
        has_integration_token=bool(flags_and_masks["has_integration_token"]),
        integration_token_mask=str(flags_and_masks["integration_token_mask"]),
        last_check=ep.last_check,
        last_message=eff_msg,
        created_at=ep.created_at,
        updated_at=ep.updated_at,
    )


def _endpoint_to_out_with_counts(
    db,
    ep: ServiceEndpoint,
    *,
    scan_settings_supported: bool | None = None,
    active_scan_channel: str | None = None,
) -> EndpointOut:
    proj_counts, acct_counts, job_counts = _load_endpoint_ref_counts(db, [ep.id])
    return _endpoint_to_out(
        ep,
        project_ref_count=proj_counts.get(ep.id, 0),
        bound_account_count=acct_counts.get(ep.id, 0),
        runtime_job_count=job_counts.get(ep.kind, 0),
        scan_settings_supported=scan_settings_supported,
        active_scan_channel=active_scan_channel,
    )


def _invalidate_cache(kind: str, endpoint_id: int) -> None:
    if kind == "qinglong":
        qinglong_async.invalidate_endpoint_cache(endpoint_id)
    elif kind == "yyb":
        yyb_async.invalidate_endpoint_cache(endpoint_id)
    elif kind == "daidai":
        daidai_async.invalidate_endpoint_cache(endpoint_id)


@router.get("/endpoints", response_model=EndpointListResponse, operation_id="adminListEndpoints")
async def list_endpoints(
    kind: Literal["qinglong", "yyb", "daidai"] | None = Query(default=None),
) -> EndpointListResponse:
    def _read(db) -> EndpointListResponse:
        stmt = select(ServiceEndpoint).order_by(
            ServiceEndpoint.sort_order.asc(),
            ServiceEndpoint.is_default.desc(),
            ServiceEndpoint.id.asc(),
        )
        if kind is not None:
            stmt = stmt.where(ServiceEndpoint.kind == kind)
        rows = db.scalars(stmt).all()
        proj_counts, acct_counts, job_counts = _load_endpoint_ref_counts(
            db, [r.id for r in rows]
        )
        return EndpointListResponse(
            items=[
                _endpoint_to_out(
                    r,
                    project_ref_count=proj_counts.get(r.id, 0),
                    bound_account_count=acct_counts.get(r.id, 0),
                    runtime_job_count=job_counts.get(r.kind, 0),
                )
                for r in rows
            ],
            total=len(rows),
        )

    return await run_in_db(_read)


@router.get(
    "/endpoints/{endpoint_id}",
    response_model=EndpointOut,
    operation_id="adminGetEndpoint",
)
async def get_endpoint(endpoint_id: int) -> EndpointOut:
    def _read(db) -> EndpointOut:
        ep = db.get(ServiceEndpoint, endpoint_id)
        if ep is None:
            raise AppError(404, "ENDPOINT_NOT_FOUND", "服务端点不存在")
        return _endpoint_to_out_with_counts(db, ep)

    return await run_in_db(_read)


@router.post(
    "/endpoints",
    response_model=EndpointOut,
    status_code=201,
    operation_id="adminCreateEndpoint",
)
async def create_endpoint(
    payload: EndpointCreate,
    admin: User = Depends(require_admin_async),
) -> EndpointOut:
    ssrf = await run_in_threadpool(validate_endpoint_url, payload.base_url, resolve_dns=True)

    def _clean_enc(val: str | None) -> str | None:
        if val is None:
            return None
        stripped = val.strip()
        return encrypt_secret(stripped) if stripped else None

    def _write(db) -> EndpointOut:
        now_ts = utc_iso()
        with atomic_write_tx(db):
            if payload.is_default:
                db.execute(
                    update(ServiceEndpoint)
                    .where(ServiceEndpoint.kind == payload.kind)
                    .values(is_default=False)
                )
            row = ServiceEndpoint(
                kind=payload.kind,
                name=payload.name.strip(),
                base_url=ssrf.normalized_url,
                lan_warning=ssrf.lan_warning,
                enabled=bool(payload.enabled),
                status="standby" if payload.enabled else "disabled",
                default_scan_channel=(
                    payload.default_scan_channel if payload.kind == "yyb" else "pcmgr"
                ),
                note=payload.note.strip(),
                sort_order=int(payload.sort_order or 0),
                is_default=bool(payload.is_default),
                client_id_enc=_clean_enc(payload.client_id),
                client_secret_enc=_clean_enc(payload.client_secret),
                username_enc=_clean_enc(payload.username),
                password_enc=_clean_enc(payload.password),
                integration_token_enc=_clean_enc(payload.integration_token),
                last_check=None,
                last_message="已创建，待测连" if payload.enabled else "已停用",
                created_at=now_ts,
                updated_at=now_ts,
            )
            db.add(row)
            db.flush()
            out = _endpoint_to_out_with_counts(db, row)
            write_audit_log(
                db,
                admin,
                action="admin.endpoint.create",
                target_type="service_endpoint",
                target_id=row.id,
                before_obj={},
                after_obj=out.model_dump(),
            )
            return out

    return await run_in_db(_write)


async def _update_endpoint_impl(
    endpoint_id: int,
    payload: EndpointUpdate,
    admin: User,
) -> EndpointOut:
    ssrf = (
        await run_in_threadpool(validate_endpoint_url, payload.base_url, resolve_dns=True)
        if payload.base_url is not None
        else None
    )

    def _write(db) -> tuple[EndpointOut, str]:
        with atomic_write_tx(db):
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None:
                raise AppError(404, "ENDPOINT_NOT_FOUND", "服务端点不存在")

            before = _endpoint_to_out(ep).model_dump()

            if payload.name is not None:
                ep.name = payload.name.strip()
            if payload.default_scan_channel is not None and ep.kind == "yyb":
                ep.default_scan_channel = payload.default_scan_channel
            if payload.note is not None:
                ep.note = payload.note.strip()
            if payload.sort_order is not None:
                ep.sort_order = int(payload.sort_order)
            if payload.is_default is not None:
                if payload.is_default:
                    db.execute(
                        update(ServiceEndpoint)
                        .where(
                            ServiceEndpoint.kind == ep.kind,
                            ServiceEndpoint.id != ep.id,
                        )
                        .values(is_default=False)
                    )
                ep.is_default = bool(payload.is_default)
            if ssrf is not None:
                ep.base_url = ssrf.normalized_url
                ep.lan_warning = ssrf.lan_warning

            secret_touched = bool(payload.clear_fields)
            for field in ENDPOINT_SECRET_FIELDS:
                incoming = getattr(payload, field)
                if incoming is not None and incoming.strip() != "":
                    secret_touched = True
                col = f"{field}_enc"
                setattr(
                    ep,
                    col,
                    resolve_secret_update(
                        field,
                        incoming,
                        getattr(ep, col),
                        payload.clear_fields,
                    ),
                )

            if payload.enabled is False:
                ep.enabled = False
                ep.status = "disabled"
                ep.last_message = "已停用"
            elif payload.enabled is True:
                ep.enabled = True
                if ep.status == "disabled":
                    ep.status = "standby"
                    ep.last_message = "已启用，待测连"

            if (
                ep.enabled
                and ep.status == "degraded"
                and (ssrf is not None or secret_touched)
            ):
                ep.status = "standby"
                ep.last_message = "配置已更新，待重新测连"

            ep.updated_at = utc_iso()
            db.flush()
            out = _endpoint_to_out_with_counts(db, ep)
            write_audit_log(
                db,
                admin,
                action="admin.endpoint.update",
                target_type="service_endpoint",
                target_id=ep.id,
                before_obj=before,
                after_obj=out.model_dump(),
            )
            return out, ep.kind

    out, kind = await run_in_db(_write)
    _invalidate_cache(kind, endpoint_id)
    return out


@router.put(
    "/endpoints/{endpoint_id}",
    response_model=EndpointOut,
    operation_id="adminUpdateEndpoint",
)
async def update_endpoint(
    endpoint_id: int,
    payload: EndpointUpdate,
    admin: User = Depends(require_admin_async),
) -> EndpointOut:
    return await _update_endpoint_impl(endpoint_id, payload, admin)


@router.patch(
    "/endpoints/{endpoint_id}",
    response_model=EndpointOut,
    operation_id="adminPatchEndpoint",
)
async def patch_endpoint(
    endpoint_id: int,
    payload: EndpointUpdate,
    admin: User = Depends(require_admin_async),
) -> EndpointOut:
    return await _update_endpoint_impl(endpoint_id, payload, admin)


@router.delete(
    "/endpoints/{endpoint_id}",
    response_model=ActionMessageResponse,
    operation_id="adminDeleteEndpoint",
)
async def delete_endpoint(
    endpoint_id: int,
    admin: User = Depends(require_admin_async),
) -> ActionMessageResponse:
    def _delete(db) -> str:
        with atomic_write_tx(db):
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None:
                raise AppError(404, "ENDPOINT_NOT_FOUND", "服务端点不存在")

            before = _endpoint_to_out(ep).model_dump()
            ep_kind = ep.kind

            proj_counts, acct_counts, _ = _load_endpoint_ref_counts(db, [endpoint_id])
            proj_refs = proj_counts.get(endpoint_id, 0)
            acct_refs = acct_counts.get(endpoint_id, 0)
            if proj_refs > 0 or acct_refs > 0:
                parts: list[str] = []
                if proj_refs > 0:
                    parts.append(f"{proj_refs} 个活动")
                if acct_refs > 0:
                    parts.append(f"{acct_refs} 个绑定账号")
                raise AppError(
                    409,
                    "ENDPOINT_IN_USE",
                    f"该节点仍被 {'、'.join(parts)} 引用，禁止删除，请改为「停用」",
                )

            db.delete(ep)
            db.flush()
            write_audit_log(
                db,
                admin,
                action="admin.endpoint.delete",
                target_type="service_endpoint",
                target_id=endpoint_id,
                before_obj=before,
                after_obj={},
            )
            return ep_kind

    kind = await run_in_db(_delete)
    _invalidate_cache(kind, endpoint_id)
    return ActionMessageResponse(ok=True, message="服务端点已删除")


@router.post(
    "/endpoints/{endpoint_id}/check",
    response_model=EndpointCheckResponse,
    operation_id="adminCheckEndpoint",
)
async def check_endpoint(
    endpoint_id: int,
    request: Request,
    admin: User = Depends(require_admin_async),
) -> EndpointCheckResponse:
    def _load_preflight(
        db,
    ) -> tuple[str, str, bool, str, EndpointCheckResponse | None]:
        ep = db.get(ServiceEndpoint, endpoint_id)
        if ep is None:
            raise AppError(404, "ENDPOINT_NOT_FOUND", "服务端点不存在")

        if not ep.enabled or ep.status == "disabled":
            return (
                ep.kind,
                ep.base_url,
                False,
                ep.status,
                EndpointCheckResponse(
                    ok=False,
                    endpoint=_endpoint_to_out(ep),
                    latency_ms=None,
                    message="端点已停用",
                ),
            )

        if not (ep.base_url or "").strip():
            prev_status = ep.status
            with atomic_write_tx(db):
                now_ts = utc_iso()
                ep.status = "standby"
                ep.last_check = now_ts
                ep.last_message = "未配置服务地址"
                ep.updated_at = now_ts
                db.flush()
                out = _endpoint_to_out(ep)
                write_audit_log(
                    db,
                    admin,
                    action="admin.endpoint.check",
                    target_type="service_endpoint",
                    target_id=ep.id,
                    before_obj={"status": prev_status},
                    after_obj={"status": "standby", "message": "未配置服务地址"},
                )
            return (
                ep.kind,
                ep.base_url,
                False,
                "standby",
                EndpointCheckResponse(
                    ok=False,
                    endpoint=out,
                    latency_ms=None,
                    message="未配置服务地址",
                ),
            )

        _, any_degraded = decrypt_endpoint_fields(
            {
                "client_id": ep.client_id_enc,
                "client_secret": ep.client_secret_enc,
                "username": ep.username_enc,
                "password": ep.password_enc,
                "integration_token": ep.integration_token_enc,
            }
        )
        if any_degraded:
            prev_status = ep.status
            with atomic_write_tx(db):
                now_ts = utc_iso()
                ep.status = "degraded"
                ep.last_check = now_ts
                ep.last_message = "密钥变更，请重新录入凭据"
                ep.updated_at = now_ts
                db.flush()
                out = _endpoint_to_out(ep)
                write_audit_log(
                    db,
                    admin,
                    action="admin.endpoint.check",
                    target_type="service_endpoint",
                    target_id=ep.id,
                    before_obj={"status": prev_status},
                    after_obj={"status": "degraded", "message": "密钥变更，请重新录入凭据"},
                )
            return (
                ep.kind,
                ep.base_url,
                True,
                prev_status,
                EndpointCheckResponse(
                    ok=False,
                    endpoint=out,
                    latency_ms=None,
                    message="密钥变更，请重新录入凭据",
                ),
            )

        return ep.kind, ep.base_url, False, ep.status, None

    ep_kind, raw_url, _, prev_status, early_response = await run_in_db(_load_preflight)
    if early_response is not None:
        return early_response

    try:
        ssrf = await run_in_threadpool(validate_endpoint_url, raw_url, resolve_dns=True)
    except AppError as exc:
        def _mark_ssrf_degraded(db) -> None:
            with atomic_write_tx(db):
                ep = db.get(ServiceEndpoint, endpoint_id)
                if ep is None:
                    return
                now_ts = utc_iso()
                ep.status = "degraded"
                ep.last_check = now_ts
                ep.last_message = exc.message
                ep.updated_at = now_ts
                write_audit_log(
                    db,
                    admin,
                    action="admin.endpoint.check",
                    target_type="service_endpoint",
                    target_id=endpoint_id,
                    before_obj={"status": prev_status},
                    after_obj={"status": "degraded", "message": exc.message},
                )

        await run_in_db(_mark_ssrf_degraded)
        raise

    http_client = getattr(request.app.state, "http_client", None)
    if ep_kind == "qinglong":
        outcome = await qinglong_async.check_endpoint(
            endpoint_id,
            client=http_client,
            persist_state=False,
        )
    elif ep_kind == "daidai":
        outcome = await daidai_async.check_endpoint(
            endpoint_id,
            client=http_client,
            persist_state=False,
        )
    else:
        outcome = await yyb_async.check_endpoint(
            endpoint_id,
            client=http_client,
            persist_state=False,
        )

    def _save_outcome(db) -> EndpointCheckResponse:
        with atomic_write_tx(db):
            ep = db.get(ServiceEndpoint, endpoint_id)
            if ep is None:
                raise AppError(404, "ENDPOINT_NOT_FOUND", "服务端点不存在")
            now_ts = utc_iso()
            ep.status = outcome.status
            ep.lan_warning = ssrf.lan_warning
            ep.last_check = now_ts
            ep.last_message = outcome.message[:500]
            ep.updated_at = now_ts
            db.flush()
            scan_supported = getattr(outcome, "scan_settings_supported", None)
            active_channel = getattr(outcome, "active_scan_channel", None)
            out = _endpoint_to_out_with_counts(
                db,
                ep,
                scan_settings_supported=scan_supported,
                active_scan_channel=active_channel,
            )
            write_audit_log(
                db,
                admin,
                action="admin.endpoint.check",
                target_type="service_endpoint",
                target_id=ep.id,
                before_obj={"status": prev_status},
                after_obj={
                    "status": outcome.status,
                    "lan_warning": ssrf.lan_warning,
                    "message": outcome.message,
                },
            )
            return EndpointCheckResponse(
                ok=outcome.ok,
                endpoint=out,
                latency_ms=outcome.latency_ms,
                message=outcome.message,
                scan_settings_supported=scan_supported,
                active_scan_channel=active_channel,
            )

    return await run_in_db(_save_outcome)


@router.post("/endpoints/check-all", operation_id="adminCheckAllEndpoints")
async def check_all_endpoints(
    request: Request,
    admin: User = Depends(require_admin_async),
) -> dict[str, Any]:
    """Concurrently check all enabled endpoints with bounded concurrency (Semaphore(4))."""
    import asyncio

    def _list_enabled_ids(db: Session) -> list[int]:
        return [
            int(eid)
            for eid in db.scalars(
                select(ServiceEndpoint.id).where(ServiceEndpoint.enabled.is_(True))
            ).all()
        ]

    ids = await run_in_db(_list_enabled_ids)
    sem = asyncio.Semaphore(4)
    results: list[dict[str, Any]] = []

    async def _one(eid: int) -> dict[str, Any]:
        async with sem:
            try:
                res = await check_endpoint(eid, request, admin)
                return {
                    "id": eid,
                    "name": res.endpoint.name,
                    "kind": res.endpoint.kind,
                    "ok": res.ok,
                    "status": res.endpoint.status,
                    "latency_ms": res.latency_ms,
                    "message": res.message,
                }
            except Exception as exc:
                return {"id": eid, "ok": False, "status": "degraded", "message": str(exc)[:200]}

    if ids:
        results = list(await asyncio.gather(*[_one(eid) for eid in ids]))

    ok_count = sum(1 for r in results if r.get("ok"))
    fail_count = len(results) - ok_count
    return {
        "ok": fail_count == 0,
        "total": len(results),
        "ok_count": ok_count,
        "fail_count": fail_count,
        "items": results,
    }
