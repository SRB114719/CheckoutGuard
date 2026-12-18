"""Two-transaction idempotent checkout service.

Design rule: no order/inventory database transaction is ever held open across the
``PaymentGateway.charge(...)`` call.
"""

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.models.cart import Cart, CartItem
from app.models.catalogue import Category, Product
from app.models.enums import CartStatus, GatewayChargeStatus, OrderStatus, PaymentStatus
from app.models.gateway import GatewayCharge
from app.models.orders import IdempotencyKey, Order, OrderItem, OrderStatusHistory, Payment
from app.payments.gateway import GatewayTimeoutError, PaymentGateway
from app.schemas.order import CheckoutRequest
from app.services.coupon_service import (
    consume_coupon,
    release_coupon,
    reserve_coupon,
    validate_coupon,
)
from app.services.inventory_service import commit_sale, release_stock, reserve_stock
from app.services.order_service import build_order_response
from app.services.pricing_service import calculate_pricing

IDEMPOTENCY_TTL_HOURS = 24


@dataclass(frozen=True)
class CheckoutOutcome:
    status_code: int
    response_json: str


def _validate_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None or not raw_key.strip():
        raise AppError(
            "Idempotency-Key header is required.",
            code="MISSING_IDEMPOTENCY_KEY",
            status_code=400,
        )
    trimmed = raw_key.strip()
    if len(trimmed) > 128:
        raise AppError(
            "Idempotency-Key must be at most 128 characters.",
            code="INVALID_IDEMPOTENCY_KEY",
            status_code=400,
        )
    return trimmed


def _compute_request_hash(payload: CheckoutRequest) -> str:
    canonical = json.dumps(
        {
            "shipping_address": payload.shipping_address.model_dump(),
            "coupon_code": payload.coupon_code,
            "payment_token": payload.payment_token,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _generate_order_number(now: datetime) -> str:
    return f"ORD-{now.strftime('%Y%m%d')}-{secrets.token_hex(6).upper()}"


def _outcome_from_payment_token(payment_token: str) -> str:
    if payment_token == "tok_decline":
        return "failed"
    if payment_token == "tok_timeout":
        return "timeout"
    return "succeeded"


def _resolve_existing_idempotency(
    db: Session,
    *,
    idem: IdempotencyKey,
    user_id: int,
    key: str,
    request_hash: str,
) -> tuple[CheckoutOutcome | None, tuple[int, int, int] | None]:
    """Return ``(replay_outcome, retry_target)`` or raise 409 conflict / in-progress."""
    if idem.request_hash != request_hash:
        raise AppError(
            "Idempotency-Key was already used with a different request payload.",
            code="IDEMPOTENCY_KEY_CONFLICT",
            status_code=409,
        )

    if idem.response_status is not None and idem.response_body is not None:
        return (
            CheckoutOutcome(status_code=idem.response_status, response_json=idem.response_body),
            None,
        )

    order = db.scalar(select(Order).where(Order.user_id == user_id, Order.idempotency_key == key))
    if order is None:
        raise AppError(
            "Checkout with this Idempotency-Key is currently in progress.",
            code="CHECKOUT_IN_PROGRESS",
            status_code=409,
        )

    payment = db.scalar(
        select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())
    )
    if (
        order.status == OrderStatus.PENDING_PAYMENT.value
        and payment is not None
        and payment.status == PaymentStatus.UNKNOWN.value
    ):
        return None, (order.id, payment.id, order.total_minor)

    raise AppError(
        "Checkout with this Idempotency-Key is currently in progress.",
        code="CHECKOUT_IN_PROGRESS",
        status_code=409,
    )


def execute_checkout(
    session_factory: sessionmaker[Session],
    settings: Settings,
    clock: Clock,
    gateway: PaymentGateway,
    *,
    user_id: int,
    idempotency_key: str | None,
    payload: CheckoutRequest,
) -> CheckoutOutcome:
    """Execute idempotent checkout across Tx 1 (reserve), Gateway call, and Tx 2 (settle)."""
    key = _validate_idempotency_key(idempotency_key)
    scope = f"checkout:user:{user_id}"
    request_hash = _compute_request_hash(payload)

    # ---------------- Transaction 1: Validate, Reserve, Persist ----------------
    with session_factory() as tx1:
        existing_idem = tx1.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.scope == scope,
                IdempotencyKey.key == key,
            )
        )
        if existing_idem is not None:
            replay, retry_target = _resolve_existing_idempotency(
                tx1,
                idem=existing_idem,
                user_id=user_id,
                key=key,
                request_hash=request_hash,
            )
            if replay is not None:
                return replay
            assert retry_target is not None
            order_id, payment_id, total_minor = retry_target
        else:
            cart = tx1.scalar(
                select(Cart).where(
                    Cart.user_id == user_id,
                    Cart.status == CartStatus.ACTIVE.value,
                )
            )
            if cart is None:
                raise AppError(
                    "Active cart is empty.",
                    code="EMPTY_CART",
                    status_code=400,
                )

            # Sort by Product.id ascending for deterministic reservation lock order.
            cart_rows = tx1.execute(
                select(CartItem, Product, Category)
                .join(Product, CartItem.product_id == Product.id)
                .join(Category, Product.category_id == Category.id)
                .where(CartItem.cart_id == cart.id)
                .order_by(Product.id.asc())
            ).all()
            if not cart_rows:
                raise AppError(
                    "Active cart is empty.",
                    code="EMPTY_CART",
                    status_code=400,
                )

            for _, product, category in cart_rows:
                if not product.is_active or not category.is_active:
                    raise AppError(
                        f"Product '{product.sku}' is no longer available.",
                        code="PRODUCT_UNAVAILABLE",
                        status_code=409,
                    )

            subtotal_minor = sum(
                product.price_minor * cart_item.quantity for cart_item, product, _ in cart_rows
            )
            if payload.coupon_code is not None:
                _, discount_minor = validate_coupon(
                    tx1,
                    clock,
                    code=payload.coupon_code,
                    user_id=user_id,
                    subtotal_minor=subtotal_minor,
                )
            else:
                discount_minor = 0

            pricing = calculate_pricing(
                subtotal_minor=subtotal_minor,
                discount_minor=discount_minor,
                settings=settings,
            )

            now = clock.now()
            idem = IdempotencyKey(
                scope=scope,
                key=key,
                request_hash=request_hash,
                response_status=None,
                response_body=None,
                expires_at=now + timedelta(hours=IDEMPOTENCY_TTL_HOURS),
                created_at=now,
            )
            addr = payload.shipping_address
            order = Order(
                order_number=_generate_order_number(now),
                user_id=user_id,
                cart_id=cart.id,
                idempotency_key=key,
                status=OrderStatus.PENDING_PAYMENT.value,
                currency=settings.currency,
                subtotal_minor=pricing.subtotal_minor,
                discount_minor=pricing.discount_minor,
                tax_minor=pricing.tax_minor,
                shipping_minor=pricing.shipping_minor,
                total_minor=pricing.total_minor,
                shipping_full_name=addr.full_name,
                shipping_line1=addr.line1,
                shipping_city=addr.city,
                shipping_state=addr.state,
                shipping_postal_code=addr.postal_code,
                shipping_country=addr.country,
                created_at=now,
                updated_at=now,
            )
            tx1.add_all([idem, order])
            try:
                tx1.flush()
            except IntegrityError as exc:
                tx1.rollback()
                raced_idem = tx1.scalar(
                    select(IdempotencyKey).where(
                        IdempotencyKey.scope == scope,
                        IdempotencyKey.key == key,
                    )
                )
                if raced_idem is None:
                    raise AppError(
                        "Checkout with this Idempotency-Key is currently in progress.",
                        code="CHECKOUT_IN_PROGRESS",
                        status_code=409,
                    ) from exc
                replay, retry_target = _resolve_existing_idempotency(
                    tx1,
                    idem=raced_idem,
                    user_id=user_id,
                    key=key,
                    request_hash=request_hash,
                )
                if replay is not None:
                    return replay
                assert retry_target is not None
                order_id, payment_id, total_minor = retry_target
            else:
                for cart_item, product, _ in cart_rows:
                    line_total = product.price_minor * cart_item.quantity
                    tx1.add(
                        OrderItem(
                            order_id=order.id,
                            product_id=product.id,
                            product_name=product.name,
                            sku=product.sku,
                            quantity=cart_item.quantity,
                            unit_price_minor=product.price_minor,
                            line_total_minor=line_total,
                            created_at=now,
                        )
                    )
                tx1.add(
                    OrderStatusHistory(
                        order_id=order.id,
                        from_status=None,
                        to_status=OrderStatus.PENDING_PAYMENT.value,
                        reason="Checkout initiated",
                        created_at=now,
                    )
                )
                tx1.flush()

                for cart_item, product, _ in cart_rows:
                    reserve_stock(
                        tx1,
                        clock,
                        product_id=product.id,
                        quantity=cart_item.quantity,
                        order_id=order.id,
                        note=f"Reserve for {order.order_number}",
                        commit=False,
                    )

                if payload.coupon_code is not None:
                    reserve_coupon(
                        tx1,
                        clock,
                        code=payload.coupon_code,
                        user_id=user_id,
                        order_id=order.id,
                        subtotal_minor=subtotal_minor,
                        commit=False,
                    )

                # Zero-total orders skip Payment & gateway and settle atomically inside Tx 1.
                if pricing.total_minor == 0:
                    for cart_item, product, _ in cart_rows:
                        commit_sale(
                            tx1,
                            clock,
                            product_id=product.id,
                            quantity=cart_item.quantity,
                            order_id=order.id,
                            note=f"Zero-total sale {order.order_number}",
                            commit=False,
                        )
                    if payload.coupon_code is not None:
                        consume_coupon(tx1, clock, order_id=order.id, commit=False)

                    cart.status = CartStatus.CHECKED_OUT.value
                    cart.updated_at = now
                    order.status = OrderStatus.PAID.value
                    order.updated_at = now
                    tx1.add(
                        OrderStatusHistory(
                            order_id=order.id,
                            from_status=OrderStatus.PENDING_PAYMENT.value,
                            to_status=OrderStatus.PAID.value,
                            reason="Zero-total order settled",
                            created_at=now,
                        )
                    )
                    tx1.flush()
                    resp_json = build_order_response(tx1, order).model_dump_json()
                    idem.response_status = 201
                    idem.response_body = resp_json
                    tx1.commit()
                    return CheckoutOutcome(status_code=201, response_json=resp_json)

                payment = Payment(
                    order_id=order.id,
                    status=PaymentStatus.PENDING.value,
                    amount_minor=pricing.total_minor,
                    currency=settings.currency,
                    gateway_charge_id=None,
                    failure_code=None,
                    created_at=now,
                    updated_at=now,
                )
                tx1.add(payment)
                tx1.flush()

                order_id = order.id
                payment_id = payment.id
                total_minor = pricing.total_minor
                tx1.commit()

    # ---------------- Gateway Call (Outside Order DB Transaction) ----------------
    gateway_ref = f"chg_ord_{order_id}"
    desired_outcome = _outcome_from_payment_token(payload.payment_token)
    charge: GatewayCharge | None = None
    timeout_exc: GatewayTimeoutError | None = None

    with session_factory() as gw_db:
        try:
            charge = gateway.charge(
                gw_db,
                clock,
                gateway_ref=gateway_ref,
                amount_minor=total_minor,
                currency=settings.currency,
                outcome=desired_outcome,
                commit=True,
            )
        except GatewayTimeoutError as exc:
            timeout_exc = exc

    # ---------------- Transaction 2: Settle Outcome ----------------
    with session_factory() as tx2:
        order = tx2.get(Order, order_id)
        payment = tx2.get(Payment, payment_id)
        idem = tx2.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.scope == scope,
                IdempotencyKey.key == key,
            )
        )
        assert order is not None and payment is not None and idem is not None

        order_items = tx2.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.product_id.asc())
        ).all()
        now = clock.now()

        if timeout_exc is not None or (
            charge is not None and charge.status == GatewayChargeStatus.PENDING.value
        ):
            record_id = timeout_exc.record_id if timeout_exc is not None else charge.id  # type: ignore[union-attr]
            payment.gateway_charge_id = record_id
            payment.status = PaymentStatus.UNKNOWN.value
            payment.updated_at = now
            tx2.commit()
            if timeout_exc is not None:
                raise timeout_exc
            raise GatewayTimeoutError(
                "Payment gateway charge is still pending reconciliation.",
                gateway_ref=gateway_ref,
                record_id=record_id,
            )

        assert charge is not None
        if charge.status == GatewayChargeStatus.SUCCEEDED.value:
            payment.gateway_charge_id = charge.id
            payment.status = PaymentStatus.SUCCEEDED.value
            payment.failure_code = None
            payment.updated_at = now

            for item in order_items:
                commit_sale(
                    tx2,
                    clock,
                    product_id=item.product_id,
                    quantity=item.quantity,
                    order_id=order.id,
                    note=f"Sale {order.order_number}",
                    commit=False,
                )
            consume_coupon(tx2, clock, order_id=order.id, commit=False)

            if order.cart_id is not None:
                cart = tx2.get(Cart, order.cart_id)
                if cart is not None and cart.status == CartStatus.ACTIVE.value:
                    cart.status = CartStatus.CHECKED_OUT.value
                    cart.updated_at = now

            order.status = OrderStatus.PAID.value
            order.updated_at = now
            tx2.add(
                OrderStatusHistory(
                    order_id=order.id,
                    from_status=OrderStatus.PENDING_PAYMENT.value,
                    to_status=OrderStatus.PAID.value,
                    reason="Payment succeeded",
                    created_at=now,
                )
            )
            tx2.flush()
            resp_json = build_order_response(tx2, order).model_dump_json()
            idem.response_status = 201
            idem.response_body = resp_json
            tx2.commit()
            return CheckoutOutcome(status_code=201, response_json=resp_json)

        # Failed or voided gateway charge -> release stock & coupon, leave cart active
        payment.gateway_charge_id = charge.id
        payment.status = (
            PaymentStatus.VOIDED.value
            if charge.status == GatewayChargeStatus.VOIDED.value
            else PaymentStatus.FAILED.value
        )
        payment.failure_code = charge.failure_reason or "PAYMENT_DECLINED"
        payment.updated_at = now

        for item in order_items:
            release_stock(
                tx2,
                clock,
                product_id=item.product_id,
                quantity=item.quantity,
                order_id=order.id,
                note=f"Payment failed {order.order_number}",
                commit=False,
            )
        release_coupon(tx2, clock, order_id=order.id, commit=False)

        order.status = OrderStatus.PAYMENT_FAILED.value
        order.updated_at = now
        tx2.add(
            OrderStatusHistory(
                order_id=order.id,
                from_status=OrderStatus.PENDING_PAYMENT.value,
                to_status=OrderStatus.PAYMENT_FAILED.value,
                reason=payment.failure_code,
                created_at=now,
            )
        )
        err_payload = {
            "error": {
                "code": "PAYMENT_FAILED",
                "message": "Payment was declined.",
                "details": {
                    "order_id": order.id,
                    "order_number": order.order_number,
                    "reason": payment.failure_code,
                },
            }
        }
        resp_json = json.dumps(err_payload)
        idem.response_status = 402
        idem.response_body = resp_json
        tx2.commit()
        return CheckoutOutcome(status_code=402, response_json=resp_json)
