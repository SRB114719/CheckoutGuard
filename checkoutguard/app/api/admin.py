"""Admin API routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import (
    get_clock,
    get_gateway,
    get_session_factory,
    get_settings,
    require_admin,
    require_csrf,
)
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.models.enums import OrderStatus
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.payments.gateway import PaymentGateway
from app.schemas.catalogue import (
    CategoryResponse,
    CreateCategoryRequest,
    CreateProductRequest,
    ProductListResponse,
    ProductResponse,
    UpdateProductRequest,
)
from app.schemas.coupon import (
    CouponListResponse,
    CouponResponse,
    CreateCouponRequest,
    UpdateCouponRequest,
)
from app.schemas.inventory import (
    AdjustInventoryRequest,
    InventoryLedgerResponse,
    InventoryResponse,
)
from app.schemas.maintenance import PurgeExpiredResponse
from app.schemas.order import (
    OrderListResponse,
    OrderResponse,
    ReconcileOrderResponse,
    RefundOrderRequest,
)
from app.services.catalogue_service import (
    create_category_admin,
    create_product_admin,
    list_categories,
    list_products,
    update_product_admin,
)
from app.services.coupon_service import (
    create_coupon_admin,
    list_coupons_admin,
    update_coupon_admin,
)
from app.services.inventory_service import adjust_stock_admin, get_inventory_ledger_admin
from app.services.maintenance_service import purge_expired_records
from app.services.order_service import get_order_admin, list_orders_admin
from app.services.refund_service import reconcile_order, refund_order

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/categories", response_model=list[CategoryResponse])
def admin_list_categories(
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
) -> list[CategoryResponse]:
    return list_categories(db, include_inactive=True)


@router.post("/categories", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
def admin_create_category(
    payload: CreateCategoryRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CategoryResponse:
    return create_category_admin(db, clock, payload=payload)


@router.get("/products", response_model=ProductListResponse)
def admin_list_products(
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[str | None, Query(max_length=120)] = None,
) -> ProductListResponse:
    return list_products(db, q=q, category_slug=category, include_inactive=True)


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def admin_create_product(
    payload: CreateProductRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> ProductResponse:
    return create_product_admin(db, clock, payload=payload)


@router.patch("/products/{product_id}", response_model=ProductResponse)
def admin_update_product(
    product_id: int,
    payload: UpdateProductRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> ProductResponse:
    return update_product_admin(db, clock, product_id=product_id, payload=payload)


@router.get("/coupons", response_model=CouponListResponse)
def admin_list_coupons(
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
) -> CouponListResponse:
    return list_coupons_admin(db)


@router.post("/coupons", response_model=CouponResponse, status_code=status.HTTP_201_CREATED)
def admin_create_coupon(
    payload: CreateCouponRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CouponResponse:
    return create_coupon_admin(db, clock, payload=payload)


@router.patch("/coupons/{coupon_id}", response_model=CouponResponse)
def admin_update_coupon(
    coupon_id: int,
    payload: UpdateCouponRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CouponResponse:
    return update_coupon_admin(db, clock, coupon_id=coupon_id, payload=payload)


@router.get("/inventory/{id}/ledger", response_model=InventoryLedgerResponse)
def admin_get_inventory_ledger(
    id: int,
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
) -> InventoryLedgerResponse:
    return get_inventory_ledger_admin(db, product_id=id)


@router.post("/inventory/{id}/adjust", response_model=InventoryResponse)
def admin_adjust_inventory(
    id: int,
    payload: AdjustInventoryRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> InventoryResponse:
    return adjust_stock_admin(
        db,
        clock,
        product_id=id,
        quantity_delta=payload.quantity_delta,
        note=payload.note,
    )


@router.get("/orders", response_model=OrderListResponse)
def admin_list_orders(
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
    order_status: Annotated[OrderStatus | None, Query(alias="status")] = None,
    user_id: Annotated[int | None, Query(gt=0)] = None,
) -> OrderListResponse:
    return list_orders_admin(
        db,
        status=order_status.value if order_status is not None else None,
        user_id=user_id,
    )


@router.get("/orders/{order_id}", response_model=OrderResponse)
def admin_get_order(
    order_id: int,
    db: Annotated[Session, Depends(get_session)],
    _admin: Annotated[User, Depends(require_admin)],
) -> OrderResponse:
    return get_order_admin(db, order_id=order_id)


@router.post("/orders/{order_id}/refund", response_model=OrderResponse)
def admin_refund_order(
    order_id: int,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    gateway: Annotated[PaymentGateway, Depends(get_gateway)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
    payload: Annotated[RefundOrderRequest | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    outcome = refund_order(
        session_factory,
        settings,
        clock,
        gateway,
        order_id=order_id,
        payload=payload or RefundOrderRequest(),
        idempotency_key=idempotency_key,
    )
    return Response(
        content=outcome.response_json,
        status_code=outcome.status_code,
        media_type="application/json",
    )


@router.post("/orders/{order_id}/reconcile", response_model=ReconcileOrderResponse)
def admin_reconcile_order(
    order_id: int,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    clock: Annotated[Clock, Depends(get_clock)],
    gateway: Annotated[PaymentGateway, Depends(get_gateway)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> ReconcileOrderResponse:
    return reconcile_order(
        session_factory,
        clock,
        gateway,
        order_id=order_id,
    )


@router.post("/maintenance/purge-expired", response_model=PurgeExpiredResponse)
def admin_purge_expired(
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> PurgeExpiredResponse:
    return purge_expired_records(db, settings, clock)
