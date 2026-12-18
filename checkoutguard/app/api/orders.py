"""Checkout and user order API routes."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import (
    get_clock,
    get_current_user,
    get_gateway,
    get_session_factory,
    get_settings,
    require_csrf,
)
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.models.enums import UserRole
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.payments.gateway import PaymentGateway
from app.schemas.order import (
    CancelOrderRequest,
    CheckoutRequest,
    OrderListResponse,
    OrderResponse,
)
from app.services.checkout_service import execute_checkout
from app.services.order_service import get_user_order, list_user_orders
from app.services.refund_service import cancel_order

router = APIRouter(tags=["orders"])


@router.post(
    "/checkout",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_checkout(
    payload: CheckoutRequest,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    gateway: Annotated[PaymentGateway, Depends(get_gateway)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    _, user = session_and_user
    outcome = execute_checkout(
        session_factory,
        settings,
        clock,
        gateway,
        user_id=user.id,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    return Response(
        content=outcome.response_json,
        status_code=outcome.status_code,
        media_type="application/json",
    )


@router.get("/orders", response_model=OrderListResponse)
def get_orders(
    db: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> OrderListResponse:
    return list_user_orders(db, user_id=user.id)


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order_detail(
    order_id: int,
    db: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> OrderResponse:
    return get_user_order(db, user_id=user.id, order_id=order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderResponse)
def post_cancel_order(
    order_id: int,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    gateway: Annotated[PaymentGateway, Depends(get_gateway)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
    payload: Annotated[CancelOrderRequest | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Response:
    _, user = session_and_user
    outcome = cancel_order(
        session_factory,
        settings,
        clock,
        gateway,
        order_id=order_id,
        user_id=user.id,
        is_admin=(user.role == UserRole.ADMIN.value),
        payload=payload or CancelOrderRequest(),
        idempotency_key=idempotency_key,
    )
    return Response(
        content=outcome.response_json,
        status_code=outcome.status_code,
        media_type="application/json",
    )
