"""Admin multi-instance QingLong / YYB endpoint CRUD, HKDF masking, SSRF guard & check."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, select, update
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
from app.models import ServiceEndpoint, User, UserBoundAccount
from app.schemas.admin import (
    ENDPOINT_SECRET_FIELDS,
    EndpointCheckResponse,
    EndpointCreate,
    EndpointListResponse,
    EndpointOut,
    EndpointUpdate,
)
from app.schemas.common import ActionMessageResponse
from app.services import qinglong_async, yyb_async
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-endpoints"])


def _endpoint_to_out(ep: ServiceEndpoint) -> EndpointOut:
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


def _invalidate_cache(kind: str, endpoint_id: int) -> None:
    if kind == "qinglong":
        qinglong_async.invalidate_endpoint_cache(endpoint_id)
    elif kind == "yyb":
        yyb_async.invalidate_endpoint_cache(endpoint_id)


@router.get("/endpoints", response_model=EndpointListResponse, operation_id="adminListEndpoints")
async def list_endpoints(
    kind: Literal["qinglong", "yyb"] | None = Query(default=None),
) -> EndpointListResponse:
    def _read(db) -> EndpointListResponse:
        stmt = select(ServiceEndpoint).order_by(ServiceEndpoint.id.asc())
        if kind is not None:
            stmt = stmt.where(ServiceEndpoint.kind == kind)
        rows = db.scalars(stmt).all()
        return EndpointListResponse(
            items=[_endpoint_to_out(r) for r in rows],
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
        return _endpoint_to_out(ep)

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
            row = ServiceEndpoint(
                kind=payload.kind,
                name=payload.name.strip(),
                base_url=ssrf.normalized_url,
                lan_warning=ssrf.lan_warning,
                enabled=bool(payload.enabled),
                status="standby" if payload.enabled else "disabled",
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
            out = _endpoint_to_out(row)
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
            out = _endpoint_to_out(ep)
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

            # Release slot_used on affected users before cascade-deleting bound accounts.
            bound_counts = db.execute(
                select(UserBoundAccount.user_id, func.count(UserBoundAccount.id))
                .where(UserBoundAccount.endpoint_id == endpoint_id)
                .group_by(UserBoundAccount.user_id)
            ).all()
            for uid, cnt in bound_counts:
                dec = max(0, int(cnt or 0))
                if dec > 0:
                    db.execute(
                        update(User)
                        .where(User.id == uid)
                        .values(
                            slot_used=case(
                                (User.slot_used >= dec, User.slot_used - dec),
                                else_=0,
                            )
                        )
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
            out = _endpoint_to_out(ep)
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
            )

    return await run_in_db(_save_outcome)
