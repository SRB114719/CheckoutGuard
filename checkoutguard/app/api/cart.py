"""Authenticated shopping cart and coupon preview API routes."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_clock, get_current_user, get_settings, require_csrf
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.schemas.cart import AddCartItemRequest, CartResponse, UpdateCartItemRequest
from app.schemas.coupon import CouponPreviewRequest, CouponPreviewResponse
from app.services.cart_service import (
    add_cart_item,
    clear_cart,
    get_cart,
    remove_cart_item,
    update_cart_item,
)
from app.services.coupon_service import validate_coupon

router = APIRouter(prefix="/cart", tags=["cart"])


@router.get("", response_model=CartResponse)
def read_cart(
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    user: Annotated[User, Depends(get_current_user)],
) -> CartResponse:
    return get_cart(db, clock, user_id=user.id, currency=settings.currency)


@router.post("/items", response_model=CartResponse)
def post_cart_item(
    payload: AddCartItemRequest,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CartResponse:
    _, user = session_and_user
    return add_cart_item(
        db,
        clock,
        user_id=user.id,
        product_id=payload.product_id,
        quantity=payload.quantity,
        currency=settings.currency,
    )


@router.patch("/items/{product_id}", response_model=CartResponse)
def patch_cart_item(
    product_id: int,
    payload: UpdateCartItemRequest,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CartResponse:
    _, user = session_and_user
    return update_cart_item(
        db,
        clock,
        user_id=user.id,
        product_id=product_id,
        quantity=payload.quantity,
        currency=settings.currency,
    )


@router.delete("/items/{product_id}", response_model=CartResponse)
def delete_cart_item(
    product_id: int,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CartResponse:
    _, user = session_and_user
    return remove_cart_item(
        db,
        clock,
        user_id=user.id,
        product_id=product_id,
        currency=settings.currency,
    )


@router.delete("", response_model=CartResponse)
def delete_cart(
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CartResponse:
    _, user = session_and_user
    return clear_cart(db, clock, user_id=user.id, currency=settings.currency)


@router.post("/coupon/preview", response_model=CouponPreviewResponse)
def preview_coupon(
    payload: CouponPreviewRequest,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> CouponPreviewResponse:
    _, user = session_and_user
    cart = get_cart(db, clock, user_id=user.id, currency=settings.currency)
    coupon, discount_minor = validate_coupon(
        db,
        clock,
        code=payload.code,
        user_id=user.id,
        subtotal_minor=cart.subtotal_minor,
    )
    return CouponPreviewResponse(
        code=coupon.code,
        discount_type=coupon.discount_type,
        discount_value=coupon.discount_value,
        subtotal_minor=cart.subtotal_minor,
        discount_minor=discount_minor,
        discounted_subtotal_minor=cart.subtotal_minor - discount_minor,
    )
