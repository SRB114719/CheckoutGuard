"""Admin API routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Response, status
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
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.payments.gateway import PaymentGateway
from app.schemas.catalogue import CreateProductRequest, ProductResponse
from app.schemas.inventory import AdjustInventoryRequest, InventoryResponse
from app.schemas.order import OrderResponse, ReconcileOrderResponse, RefundOrderRequest
from app.services.catalogue_service import create_product_admin
from app.services.inventory_service import adjust_stock_admin
from app.services.refund_service import reconcile_order, refund_order

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def admin_create_product(
    payload: CreateProductRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> ProductResponse:
    return create_product_admin(db, clock, payload=payload)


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
