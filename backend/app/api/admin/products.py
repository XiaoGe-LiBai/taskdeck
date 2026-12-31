"""Admin products CRUD and orders inspection endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import atomic_write_tx, get_db, utc_iso
from app.core.errors import AppError
from app.deps import require_admin
from app.models import Order, Product, User
from app.schemas.admin import (
    AdminOrderListResponse,
    AdminProductCreateRequest,
    AdminProductItem,
    AdminProductListResponse,
    AdminProductUpdateRequest,
)
from app.schemas.common import ActionMessageResponse
from app.schemas.payments import OrderOut
from app.services.ledger import write_audit_log

router = APIRouter(tags=["admin-products"])


@router.get("/products", response_model=AdminProductListResponse, operation_id="adminListProducts")
def list_products(db: Session = Depends(get_db)) -> AdminProductListResponse:
    rows = db.scalars(select(Product).order_by(Product.sort_order, Product.id)).all()
    return AdminProductListResponse(
        items=[AdminProductItem.model_validate(r) for r in rows],
        total=len(rows),
    )


_PROTECTED_PRODUCT_CODES = frozenset({"vip-month", "vip-year", "slot-1"})


@router.post(
    "/products",
    response_model=AdminProductItem,
    status_code=201,
    operation_id="adminCreateProduct",
)
def create_product(
    payload: AdminProductCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminProductItem:
    code = payload.code.strip()
    with atomic_write_tx(db):
        if db.scalar(select(Product.id).where(Product.code == code)) is not None:
            raise AppError(409, "PRODUCT_CODE_EXISTS", "商品编码已存在")

        row = Product(
            code=code,
            name=payload.name.strip(),
            description=payload.description.strip(),
            product_type=payload.product_type,
            target_vip_level=payload.target_vip_level if payload.product_type == "vip" else 0,
            grant_value=payload.grant_value,
            points_price=payload.points_price,
            badge=payload.badge.strip(),
            sort_order=payload.sort_order,
            status=payload.status,
            created_at=utc_iso(),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            raise AppError(409, "PRODUCT_CODE_EXISTS", "商品编码已存在") from exc

        write_audit_log(
            db,
            admin,
            action="admin.product.create",
            target_type="product",
            target_id=row.id,
            before_obj={},
            after_obj=AdminProductItem.model_validate(row).model_dump(),
        )
        return AdminProductItem.model_validate(row)


@router.put(
    "/products/{product_id}",
    response_model=AdminProductItem,
    operation_id="adminUpdateProduct",
)
def update_product(
    product_id: int,
    payload: AdminProductUpdateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminProductItem:
    with atomic_write_tx(db):
        row = db.get(Product, product_id)
        if not row:
            raise AppError(404, "PRODUCT_NOT_FOUND", "商品不存在")

        before = AdminProductItem.model_validate(row).model_dump()
        if payload.code is not None:
            new_code = payload.code.strip()
            dup = db.scalar(
                select(Product.id).where(Product.code == new_code, Product.id != product_id)
            )
            if dup is not None:
                raise AppError(409, "PRODUCT_CODE_EXISTS", "商品编码已存在")
            row.code = new_code
        if payload.name is not None:
            row.name = payload.name.strip()
        if payload.description is not None:
            row.description = payload.description.strip()
        if payload.product_type is not None:
            row.product_type = payload.product_type
        if payload.target_vip_level is not None:
            row.target_vip_level = payload.target_vip_level if row.product_type == "vip" else 0
        if payload.grant_value is not None:
            row.grant_value = payload.grant_value
        if payload.points_price is not None:
            row.points_price = payload.points_price
        if payload.badge is not None:
            row.badge = payload.badge.strip()
        if payload.sort_order is not None:
            row.sort_order = payload.sort_order
        if payload.status is not None:
            row.status = payload.status

        db.flush()
        after = AdminProductItem.model_validate(row).model_dump()
        write_audit_log(
            db,
            admin,
            action="admin.product.update",
            target_type="product",
            target_id=product_id,
            before_obj=before,
            after_obj=after,
        )
        return AdminProductItem.model_validate(row)


@router.delete(
    "/products/{product_id}",
    response_model=ActionMessageResponse,
    operation_id="adminDeleteProduct",
)
def delete_product(
    product_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionMessageResponse:
    with atomic_write_tx(db):
        row = db.get(Product, product_id)
        if not row:
            raise AppError(404, "PRODUCT_NOT_FOUND", "商品不存在")
        if row.code in _PROTECTED_PRODUCT_CODES:
            raise AppError(
                409,
                "PRODUCT_DELETE_PROTECTED",
                "内置商品禁止物理删除，请改为停用/下架",
            )
        has_orders = (
            db.scalar(select(func.count(Order.id)).where(Order.product_id == product_id)) or 0
        ) > 0
        if has_orders:
            raise AppError(
                409,
                "PRODUCT_DELETE_PROTECTED",
                "该商品已有关联订单，禁止物理删除，请改为停用/下架",
            )
        before = AdminProductItem.model_validate(row).model_dump()
        db.delete(row)
        db.flush()
        write_audit_log(
            db,
            admin,
            action="admin.product.delete",
            target_type="product",
            target_id=product_id,
            before_obj=before,
            after_obj={},
        )
    return ActionMessageResponse(ok=True, message="商品已删除")


@router.get("/orders", response_model=AdminOrderListResponse, operation_id="adminListOrders")
def list_orders(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
) -> AdminOrderListResponse:
    stmt = select(Order)
    count_stmt = select(func.count(Order.id))

    if status:
        stmt = stmt.where(Order.status == status)
        count_stmt = count_stmt.where(Order.status == status)
    if provider:
        stmt = stmt.where(Order.provider == provider)
        count_stmt = count_stmt.where(Order.provider == provider)
    if user_id is not None:
        stmt = stmt.where(Order.user_id == user_id)
        count_stmt = count_stmt.where(Order.user_id == user_id)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(desc(Order.id)).offset((page - 1) * size).limit(size)
    ).all()
    return AdminOrderListResponse(
        items=[OrderOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        size=size,
    )
