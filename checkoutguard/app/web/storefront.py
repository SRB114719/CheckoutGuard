"""Server-rendered Jinja2 storefront routes."""

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_clock, get_settings
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.core.errors import AppError
from app.models.cart import Cart, CartItem
from app.models.enums import CartStatus, OrderStatus
from app.models.identity import User
from app.services.auth_service import authenticate_session
from app.services.cart_service import get_cart
from app.services.catalogue_service import get_product, list_categories, list_products
from app.services.coupon_service import validate_coupon
from app.services.order_service import get_user_order, list_user_orders
from app.services.pricing_service import calculate_pricing
from app.web.templating import sanitize_next_path, templates

router = APIRouter(tags=["storefront"], include_in_schema=False)

CANCELLABLE_STATUSES = frozenset({OrderStatus.PENDING_PAYMENT.value, OrderStatus.PAID.value})


def _get_optional_user(
    request: Request,
    db: Session,
    settings: Settings,
    clock: Clock,
) -> User | None:
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        return None
    try:
        _, user = authenticate_session(db, settings, clock, raw_token=raw_token)
        return user
    except AppError:
        return None


def _get_nav_cart_count(db: Session, user: User | None) -> int:
    if user is None:
        return 0
    total = db.scalar(
        select(func.coalesce(func.sum(CartItem.quantity), 0))
        .join(Cart, CartItem.cart_id == Cart.id)
        .where(
            Cart.user_id == user.id,
            Cart.status == CartStatus.ACTIVE.value,
        )
    )
    return int(total or 0)


def _base_context(
    request: Request,
    db: Session,
    settings: Settings,
    user: User | None,
) -> dict[str, object]:
    return {
        "request": request,
        "current_user": user,
        "nav_cart_count": _get_nav_cart_count(db, user),
        "csrf_cookie_name": settings.csrf_cookie_name,
        "csrf_header_name": settings.csrf_header_name,
    }


def _login_redirect(next_path: str) -> RedirectResponse:
    safe_next = sanitize_next_path(next_path)
    encoded = quote(safe_next, safe="/?=&")
    return RedirectResponse(url=f"/login?next={encoded}", status_code=303)


@router.get("/", response_class=HTMLResponse)
def storefront_catalogue(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[str | None, Query(max_length=120)] = None,
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    categories = list_categories(db, include_inactive=False)
    products = list_products(db, q=q, category_slug=category, include_inactive=False)
    ctx = {
        **_base_context(request, db, settings, user),
        "categories": categories,
        "products": products.items,
        "total_products": products.total,
        "search_query": (q or "").strip(),
        "selected_category": (category or "").strip().lower(),
    }
    return templates.TemplateResponse(request=request, name="catalogue.html", context=ctx)


@router.get("/products/{product_id}", response_class=HTMLResponse)
def storefront_product_detail(
    product_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    try:
        product = get_product(db, product_id=product_id, include_inactive=False)
    except AppError as exc:
        ctx = {
            **_base_context(request, db, settings, user),
            "status_code": exc.status_code,
            "error_title": "Product Not Found",
            "error_message": exc.message,
        }
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context=ctx,
            status_code=exc.status_code,
        )

    max_add_qty = min(99, max(1, product.available_quantity))
    ctx = {
        **_base_context(request, db, settings, user),
        "product": product,
        "max_add_qty": max_add_qty,
    }
    return templates.TemplateResponse(request=request, name="product_detail.html", context=ctx)


@router.get("/login", response_class=HTMLResponse)
def storefront_login(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    next_param: Annotated[str | None, Query(alias="next", max_length=255)] = None,
) -> Response:
    safe_next = sanitize_next_path(next_param)
    user = _get_optional_user(request, db, settings, clock)
    if user is not None:
        return RedirectResponse(url=safe_next, status_code=303)

    ctx = {
        **_base_context(request, db, settings, None),
        "next_path": safe_next,
    }
    return templates.TemplateResponse(request=request, name="login.html", context=ctx)


@router.get("/register", response_class=HTMLResponse)
def storefront_register(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    next_param: Annotated[str | None, Query(alias="next", max_length=255)] = None,
) -> Response:
    safe_next = sanitize_next_path(next_param)
    user = _get_optional_user(request, db, settings, clock)
    if user is not None:
        return RedirectResponse(url=safe_next, status_code=303)

    ctx = {
        **_base_context(request, db, settings, None),
        "next_path": safe_next,
    }
    return templates.TemplateResponse(request=request, name="register.html", context=ctx)


@router.get("/cart", response_class=HTMLResponse)
def storefront_cart(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    if user is None:
        return _login_redirect("/cart")

    cart = get_cart(db, clock, user_id=user.id, currency=settings.currency)
    pricing = calculate_pricing(
        subtotal_minor=cart.subtotal_minor,
        discount_minor=0,
        settings=settings,
    )
    ctx = {
        **_base_context(request, db, settings, user),
        "cart": cart,
        "pricing": pricing,
        "free_shipping_threshold_minor": settings.free_shipping_threshold_minor,
    }
    return templates.TemplateResponse(request=request, name="cart.html", context=ctx)


@router.get("/checkout", response_class=HTMLResponse)
def storefront_checkout(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    coupon: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    if user is None:
        return _login_redirect("/checkout")

    cart = get_cart(db, clock, user_id=user.id, currency=settings.currency)
    if cart.item_count == 0:
        return RedirectResponse(url="/cart", status_code=303)

    applied_coupon_code = ""
    coupon_error: str | None = None
    discount_minor = 0
    if coupon and coupon.strip():
        try:
            validated_coupon, discount_minor = validate_coupon(
                db,
                clock,
                code=coupon,
                user_id=user.id,
                subtotal_minor=cart.subtotal_minor,
            )
            applied_coupon_code = validated_coupon.code
        except AppError as exc:
            applied_coupon_code = coupon.strip().upper()
            coupon_error = exc.message

    pricing = calculate_pricing(
        subtotal_minor=cart.subtotal_minor,
        discount_minor=discount_minor,
        settings=settings,
    )
    ctx = {
        **_base_context(request, db, settings, user),
        "cart": cart,
        "pricing": pricing,
        "applied_coupon_code": applied_coupon_code,
        "coupon_error": coupon_error,
        "checkout_idempotency_key": str(uuid.uuid4()),
    }
    return templates.TemplateResponse(request=request, name="checkout.html", context=ctx)


@router.get("/orders", response_class=HTMLResponse)
def storefront_orders(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    if user is None:
        return _login_redirect("/orders")

    order_list = list_user_orders(db, user_id=user.id)
    ctx = {
        **_base_context(request, db, settings, user),
        "orders": order_list.items,
        "total_orders": order_list.total,
    }
    return templates.TemplateResponse(request=request, name="orders.html", context=ctx)


@router.get("/orders/{order_id}", response_class=HTMLResponse)
def storefront_order_detail(
    order_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    user = _get_optional_user(request, db, settings, clock)
    if user is None:
        return _login_redirect(f"/orders/{order_id}")

    try:
        order = get_user_order(db, user_id=user.id, order_id=order_id)
    except AppError as exc:
        ctx = {
            **_base_context(request, db, settings, user),
            "status_code": exc.status_code,
            "error_title": "Order Not Found",
            "error_message": exc.message,
        }
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context=ctx,
            status_code=exc.status_code,
        )

    ctx = {
        **_base_context(request, db, settings, user),
        "order": order,
        "can_cancel": order.status in CANCELLABLE_STATUSES,
        "cancel_idempotency_key": str(uuid.uuid4()),
    }
    return templates.TemplateResponse(request=request, name="order_detail.html", context=ctx)
