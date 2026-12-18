"""Two-transaction order cancellation, full-order refunds, and payment/refund reconciliation.

Design rules:
1. No order/inventory database transaction is ever held open across gateway calls.
2. All Tx 2 state transitions use conditional SQL ``UPDATE ... WHERE status = :expected``
   (checking ``rowcount == 1``) before mutating inventory or coupons.
3. ``payment.status == 'voided'`` is used strictly for cancelled ``pending_payment`` orders;
   ``paid -> refunded`` keeps ``payment.status == 'succeeded'`` so ``refunds`` is authoritative.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.models.cart import Cart
from app.models.enums import (
    CartStatus,
    GatewayChargeStatus,
    GatewayRefundStatus,
    OrderStatus,
    PaymentStatus,
    RefundStatus,
)
from app.models.gateway import GatewayRefund
from app.models.orders import (
    IdempotencyKey,
    Order,
    OrderItem,
    OrderStatusHistory,
    Payment,
    Refund,
)
from app.payments.gateway import GatewayTimeoutError, PaymentGateway
from app.schemas.order import (
    CancelOrderRequest,
    ReconcileOrderResponse,
    RefundOrderRequest,
)
from app.services.coupon_service import consume_coupon, release_coupon
from app.services.inventory_service import commit_sale, release_stock, restore_return
from app.services.order_service import build_order_response

IDEMPOTENCY_TTL_HOURS = 24
MAX_REFUND_ATTEMPTS = 3


@dataclass(frozen=True)
class ServiceOutcome:
    status_code: int
    response_json: str


def _normalize_optional_idem_key(raw_key: str | None) -> str | None:
    if raw_key is None:
        return None
    trimmed = raw_key.strip()
    if not trimmed or len(trimmed) > 128:
        raise AppError(
            "Idempotency-Key must be 1..128 non-blank characters when provided.",
            code="INVALID_IDEMPOTENCY_KEY",
            status_code=400,
        )
    return trimmed


def _hash_refund_payload(payload: RefundOrderRequest) -> str:
    canonical = json.dumps(
        {"reason": payload.reason, "payment_token": payload.payment_token},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _refund_outcome_from_token(payment_token: str) -> str:
    if payment_token == "tok_refund_fail":
        return "failed"
    if payment_token == "tok_refund_timeout":
        return "timeout"
    if payment_token == "tok_refund_unknown":
        return "unknown"
    return "succeeded"


def _load_sorted_order_items(db: Session, order_id: int) -> list[OrderItem]:
    return list(
        db.scalars(
            select(OrderItem)
            .where(OrderItem.order_id == order_id)
            .order_by(OrderItem.product_id.asc())
        ).all()
    )


def refund_order(
    session_factory: sessionmaker[Session],
    settings: Settings,
    clock: Clock,
    gateway: PaymentGateway,
    *,
    order_id: int,
    payload: RefundOrderRequest,
    idempotency_key: str | None = None,
) -> ServiceOutcome:
    """Execute a full-order refund across Tx 1 (persist pending), Gateway, and Tx 2 (settle)."""
    key = _normalize_optional_idem_key(idempotency_key)
    scope = f"refund:order:{order_id}"
    request_hash = _hash_refund_payload(payload)

    # ---------------- Transaction 1: Validate & Persist Pending Refund ----------------
    with session_factory() as tx1:
        order = tx1.get(Order, order_id)
        if order is None:
            raise AppError("Order not found.", code="ORDER_NOT_FOUND", status_code=404)

        if key is not None:
            existing_idem = tx1.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == scope,
                    IdempotencyKey.key == key,
                )
            )
            if existing_idem is not None:
                if existing_idem.request_hash != request_hash:
                    raise AppError(
                        "Idempotency-Key was already used with a different refund payload.",
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        status_code=409,
                    )
                if (
                    existing_idem.response_status is not None
                    and existing_idem.response_body is not None
                ):
                    return ServiceOutcome(
                        status_code=existing_idem.response_status,
                        response_json=existing_idem.response_body,
                    )
                raise AppError(
                    "An existing refund attempt is pending reconciliation.",
                    code="REFUND_PENDING_RECONCILIATION",
                    status_code=409,
                )

        if order.status == OrderStatus.REFUNDED.value:
            raise AppError(
                "Order has already been refunded.",
                code="ORDER_ALREADY_REFUNDED",
                status_code=409,
            )
        if order.status != OrderStatus.PAID.value:
            raise AppError(
                "Only paid orders can be refunded.",
                code="ORDER_NOT_REFUNDABLE",
                status_code=409,
            )

        payment = tx1.scalar(
            select(Payment).where(
                Payment.order_id == order.id,
                Payment.status == PaymentStatus.SUCCEEDED.value,
            )
        )
        now = clock.now()

        # Zero-total paid orders have no Payment or gateway charge; refund & restock in Tx 1.
        if order.total_minor == 0 and payment is None:
            cond = tx1.execute(
                update(Order)
                .where(Order.id == order.id, Order.status == OrderStatus.PAID.value)
                .values(status=OrderStatus.REFUNDED.value, updated_at=now)
            )
            if cond.rowcount != 1:
                raise AppError(
                    "Order is no longer in paid status.",
                    code="ORDER_NOT_REFUNDABLE",
                    status_code=409,
                )
            for item in _load_sorted_order_items(tx1, order.id):
                restore_return(
                    tx1,
                    clock,
                    product_id=item.product_id,
                    quantity=item.quantity,
                    order_id=order.id,
                    note=f"Zero-total refund {order.order_number}",
                    commit=False,
                )
            tx1.add(
                OrderStatusHistory(
                    order_id=order.id,
                    from_status=OrderStatus.PAID.value,
                    to_status=OrderStatus.REFUNDED.value,
                    reason=payload.reason or "Zero-total order refunded",
                    created_at=now,
                )
            )
            tx1.refresh(order)
            resp_json = build_order_response(tx1, order).model_dump_json()
            if key is not None:
                tx1.add(
                    IdempotencyKey(
                        scope=scope,
                        key=key,
                        request_hash=request_hash,
                        response_status=200,
                        response_body=resp_json,
                        expires_at=now + timedelta(hours=IDEMPOTENCY_TTL_HOURS),
                        created_at=now,
                    )
                )
            tx1.commit()
            return ServiceOutcome(status_code=200, response_json=resp_json)

        if payment is None or payment.gateway_charge_id is None:
            raise AppError(
                "No succeeded gateway payment found for this order.",
                code="ORDER_NOT_REFUNDABLE",
                status_code=409,
            )

        existing_refunds = list(
            tx1.scalars(
                select(Refund)
                .where(Refund.order_id == order.id)
                .order_by(Refund.attempt_number.asc())
            ).all()
        )
        for existing_ref in existing_refunds:
            if existing_ref.status in (RefundStatus.PENDING.value, RefundStatus.UNKNOWN.value):
                raise AppError(
                    "An existing refund attempt is pending reconciliation.",
                    code="REFUND_PENDING_RECONCILIATION",
                    status_code=409,
                )
            if existing_ref.status == RefundStatus.SUCCEEDED.value:
                raise AppError(
                    "Order has already been refunded.",
                    code="ORDER_ALREADY_REFUNDED",
                    status_code=409,
                )

        non_failed_sum = sum(
            ref.amount_minor for ref in existing_refunds if ref.status != RefundStatus.FAILED.value
        )
        refund_amount = payment.amount_minor
        if non_failed_sum + refund_amount > payment.amount_minor:
            raise AppError(
                "Cumulative refund amount exceeds payment amount.",
                code="REFUND_AMOUNT_EXCEEDED",
                status_code=409,
            )

        attempt_number = (existing_refunds[-1].attempt_number + 1) if existing_refunds else 1
        if attempt_number > MAX_REFUND_ATTEMPTS:
            raise AppError(
                "Maximum of 3 refund attempts reached.",
                code="MAX_REFUND_ATTEMPTS_EXCEEDED",
                status_code=409,
            )

        if key is not None:
            tx1.add(
                IdempotencyKey(
                    scope=scope,
                    key=key,
                    request_hash=request_hash,
                    response_status=None,
                    response_body=None,
                    expires_at=now + timedelta(hours=IDEMPOTENCY_TTL_HOURS),
                    created_at=now,
                )
            )
        refund = Refund(
            order_id=order.id,
            payment_id=payment.id,
            attempt_number=attempt_number,
            status=RefundStatus.PENDING.value,
            amount_minor=refund_amount,
            currency=settings.currency,
            gateway_refund_id=None,
            reason=payload.reason,
            created_at=now,
            updated_at=now,
        )
        tx1.add(refund)
        try:
            tx1.flush()
        except IntegrityError as exc:
            tx1.rollback()
            if key is not None:
                raced_idem = tx1.scalar(
                    select(IdempotencyKey).where(
                        IdempotencyKey.scope == scope,
                        IdempotencyKey.key == key,
                    )
                )
                if raced_idem is not None and raced_idem.request_hash != request_hash:
                    raise AppError(
                        "Idempotency-Key was already used with a different refund payload.",
                        code="IDEMPOTENCY_KEY_CONFLICT",
                        status_code=409,
                    ) from exc
                if (
                    raced_idem is not None
                    and raced_idem.response_status is not None
                    and raced_idem.response_body is not None
                ):
                    return ServiceOutcome(
                        status_code=raced_idem.response_status,
                        response_json=raced_idem.response_body,
                    )
            raise AppError(
                "An existing refund attempt is pending reconciliation.",
                code="REFUND_PENDING_RECONCILIATION",
                status_code=409,
            ) from exc

        refund_id = refund.id
        gateway_charge_id = payment.gateway_charge_id
        tx1.commit()

    # ---------------- Gateway Call (Outside Order DB Transaction) ----------------
    gateway_ref = f"ref_ord_{order_id}_att_{attempt_number}"
    desired_outcome = _refund_outcome_from_token(payload.payment_token)
    gw_refund: GatewayRefund | None = None
    timeout_exc: GatewayTimeoutError | None = None

    with session_factory() as gw_db:
        try:
            gw_refund = gateway.refund_charge(
                gw_db,
                clock,
                gateway_charge_id=gateway_charge_id,
                gateway_ref=gateway_ref,
                amount_minor=refund_amount,
                currency=settings.currency,
                outcome=desired_outcome,
                commit=True,
            )
        except GatewayTimeoutError as exc:
            timeout_exc = exc

    # ---------------- Transaction 2: Settle Refund Outcome ----------------
    with session_factory() as tx2:
        now = clock.now()
        idem = (
            tx2.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.scope == scope,
                    IdempotencyKey.key == key,
                )
            )
            if key is not None
            else None
        )

        if timeout_exc is not None or (
            gw_refund is not None
            and gw_refund.status
            in (GatewayRefundStatus.PENDING.value, GatewayRefundStatus.UNKNOWN.value)
        ):
            rec_id = timeout_exc.record_id if timeout_exc is not None else gw_refund.id  # type: ignore[union-attr]
            tx2.execute(
                update(Refund)
                .where(Refund.id == refund_id, Refund.status == RefundStatus.PENDING.value)
                .values(
                    status=RefundStatus.UNKNOWN.value,
                    gateway_refund_id=rec_id,
                    updated_at=now,
                )
            )
            tx2.commit()
            if timeout_exc is not None:
                raise timeout_exc
            raise GatewayTimeoutError(
                "Payment gateway refund status is indeterminate.",
                gateway_ref=gateway_ref,
                record_id=rec_id,
            )

        assert gw_refund is not None
        if gw_refund.status == GatewayRefundStatus.SUCCEEDED.value:
            ref_cond = tx2.execute(
                update(Refund)
                .where(Refund.id == refund_id, Refund.status == RefundStatus.PENDING.value)
                .values(
                    status=RefundStatus.SUCCEEDED.value,
                    gateway_refund_id=gw_refund.id,
                    updated_at=now,
                )
            )
            ord_cond = tx2.execute(
                update(Order)
                .where(Order.id == order_id, Order.status == OrderStatus.PAID.value)
                .values(status=OrderStatus.REFUNDED.value, updated_at=now)
            )
            order = tx2.get(Order, order_id)
            assert order is not None

            if ref_cond.rowcount == 1 and ord_cond.rowcount == 1:
                for item in _load_sorted_order_items(tx2, order_id):
                    restore_return(
                        tx2,
                        clock,
                        product_id=item.product_id,
                        quantity=item.quantity,
                        order_id=order_id,
                        note=f"Refund {order.order_number}",
                        commit=False,
                    )
                tx2.add(
                    OrderStatusHistory(
                        order_id=order_id,
                        from_status=OrderStatus.PAID.value,
                        to_status=OrderStatus.REFUNDED.value,
                        reason=payload.reason or "Full-order refund succeeded",
                        created_at=now,
                    )
                )

            tx2.flush()
            tx2.refresh(order)
            resp_json = build_order_response(tx2, order).model_dump_json()
            if idem is not None:
                idem.response_status = 200
                idem.response_body = resp_json
            tx2.commit()
            return ServiceOutcome(status_code=200, response_json=resp_json)

        # Gateway refund failed: keep Order 'paid' & Payment 'succeeded', do NOT restock.
        tx2.execute(
            update(Refund)
            .where(Refund.id == refund_id, Refund.status == RefundStatus.PENDING.value)
            .values(
                status=RefundStatus.FAILED.value,
                gateway_refund_id=gw_refund.id,
                updated_at=now,
            )
        )
        err_payload = {
            "error": {
                "code": "REFUND_FAILED",
                "message": "Gateway refund was declined.",
                "details": {
                    "order_id": order_id,
                    "attempt_number": attempt_number,
                    "reason": gw_refund.failure_reason or "Gateway refund declined",
                },
            }
        }
        resp_json = json.dumps(err_payload)
        if idem is not None:
            idem.response_status = 402
            idem.response_body = resp_json
        tx2.commit()
        return ServiceOutcome(status_code=402, response_json=resp_json)


def cancel_order(
    session_factory: sessionmaker[Session],
    settings: Settings,
    clock: Clock,
    gateway: PaymentGateway,
    *,
    order_id: int,
    user_id: int,
    is_admin: bool = False,
    payload: CancelOrderRequest,
    idempotency_key: str | None = None,
) -> ServiceOutcome:
    """Cancel a ``pending_payment`` (void + release) or ``paid`` (refund + restock) order."""
    # ---------------- Transaction 1: Inspect & Guard ----------------
    with session_factory() as tx1:
        stmt = select(Order).where(Order.id == order_id)
        if not is_admin:
            stmt = stmt.where(Order.user_id == user_id)
        order = tx1.scalar(stmt)
        if order is None:
            raise AppError("Order not found.", code="ORDER_NOT_FOUND", status_code=404)

        if order.status == OrderStatus.CANCELLED.value:
            return ServiceOutcome(
                status_code=200,
                response_json=build_order_response(tx1, order).model_dump_json(),
            )

        if order.status == OrderStatus.PAID.value:
            if order.total_minor == 0:
                now = clock.now()
                cond = tx1.execute(
                    update(Order)
                    .where(Order.id == order.id, Order.status == OrderStatus.PAID.value)
                    .values(status=OrderStatus.CANCELLED.value, updated_at=now)
                )
                if cond.rowcount == 1:
                    for item in _load_sorted_order_items(tx1, order.id):
                        restore_return(
                            tx1,
                            clock,
                            product_id=item.product_id,
                            quantity=item.quantity,
                            order_id=order.id,
                            note=f"Cancelled zero-total order {order.order_number}",
                            commit=False,
                        )
                    tx1.add(
                        OrderStatusHistory(
                            order_id=order.id,
                            from_status=OrderStatus.PAID.value,
                            to_status=OrderStatus.CANCELLED.value,
                            reason=payload.reason or "Zero-total order cancelled",
                            created_at=now,
                        )
                    )
                tx1.flush()
                tx1.refresh(order)
                resp_json = build_order_response(tx1, order).model_dump_json()
                tx1.commit()
                return ServiceOutcome(status_code=200, response_json=resp_json)

            # Paid order with gateway charge delegates to two-tx refund + restore_return.
            delegate_to_refund = True
        elif order.status == OrderStatus.PENDING_PAYMENT.value:
            delegate_to_refund = False
            payment = tx1.scalar(
                select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())
            )
            if payment is not None and payment.status == PaymentStatus.PENDING.value:
                raise AppError(
                    "Checkout is currently in flight; cannot cancel yet.",
                    code="CHECKOUT_IN_PROGRESS",
                    status_code=409,
                )
            total_minor = order.total_minor
            currency = order.currency
            payment_id = payment.id if payment is not None else None
        else:
            raise AppError(
                f"Order in status '{order.status}' cannot be cancelled.",
                code="ORDER_NOT_CANCELLABLE",
                status_code=409,
            )

    if delegate_to_refund:
        return refund_order(
            session_factory,
            settings,
            clock,
            gateway,
            order_id=order_id,
            payload=RefundOrderRequest(
                reason=payload.reason or "Order cancelled after payment",
                payment_token=payload.payment_token,
            ),
            idempotency_key=idempotency_key,
        )

    # ---------------- Gateway Call: Write Void Tombstone ----------------
    gateway_ref = f"chg_ord_{order_id}"
    already_settled_at_gateway = False
    with session_factory() as gw_db:
        try:
            voided_charge = gateway.void_charge(
                gw_db,
                clock,
                gateway_ref=gateway_ref,
                reason=payload.reason or "Order cancelled",
                create_tombstone_if_missing=True,
                tombstone_amount_minor=total_minor,
                currency=currency,
                commit=True,
            )
            voided_charge_id = voided_charge.id
        except AppError as exc:
            if exc.code != "GATEWAY_CHARGE_NOT_VOIDABLE":
                raise
            already_settled_at_gateway = True
            voided_charge_id = None

    if already_settled_at_gateway:
        reconciled = reconcile_order(session_factory, clock, gateway, order_id=order_id)
        if reconciled.order.status == OrderStatus.PAID.value:
            return refund_order(
                session_factory,
                settings,
                clock,
                gateway,
                order_id=order_id,
                payload=RefundOrderRequest(
                    reason=payload.reason or "Order cancelled after late settlement",
                    payment_token=payload.payment_token,
                ),
                idempotency_key=idempotency_key,
            )
        raise AppError(
            f"Order settled to '{reconciled.order.status}' and cannot be cancelled.",
            code="ORDER_NOT_CANCELLABLE",
            status_code=409,
        )

    # ---------------- Transaction 2: Conditional Cancel + Release ----------------
    with session_factory() as tx2:
        now = clock.now()
        cond = tx2.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == OrderStatus.PENDING_PAYMENT.value)
            .values(status=OrderStatus.CANCELLED.value, updated_at=now)
        )
        order = tx2.get(Order, order_id)
        assert order is not None

        if cond.rowcount != 1:
            if order.status == OrderStatus.CANCELLED.value:
                return ServiceOutcome(
                    status_code=200,
                    response_json=build_order_response(tx2, order).model_dump_json(),
                )
            raise AppError(
                f"Order in status '{order.status}' cannot be cancelled.",
                code="ORDER_NOT_CANCELLABLE",
                status_code=409,
            )

        if payment_id is not None:
            tx2.execute(
                update(Payment)
                .where(Payment.id == payment_id)
                .values(
                    status=PaymentStatus.VOIDED.value,
                    gateway_charge_id=voided_charge_id,
                    failure_code="ORDER_CANCELLED",
                    updated_at=now,
                )
            )

        for item in _load_sorted_order_items(tx2, order_id):
            release_stock(
                tx2,
                clock,
                product_id=item.product_id,
                quantity=item.quantity,
                order_id=order_id,
                note=f"Cancelled {order.order_number}",
                commit=False,
            )
        release_coupon(tx2, clock, order_id=order_id, commit=False)

        tx2.add(
            OrderStatusHistory(
                order_id=order_id,
                from_status=OrderStatus.PENDING_PAYMENT.value,
                to_status=OrderStatus.CANCELLED.value,
                reason=payload.reason or "Pending order cancelled",
                created_at=now,
            )
        )
        tx2.flush()
        tx2.refresh(order)
        resp_json = build_order_response(tx2, order).model_dump_json()
        tx2.commit()
        return ServiceOutcome(status_code=200, response_json=resp_json)


def reconcile_order(
    session_factory: sessionmaker[Session],
    clock: Clock,
    gateway: PaymentGateway,
    *,
    order_id: int,
) -> ReconcileOrderResponse:
    """Recover stuck ``pending_payment`` orders or indeterminate ``pending``/``unknown`` refunds."""
    # ---------------- Transaction 1: Read Current Snapshot ----------------
    with session_factory() as tx1:
        order = tx1.get(Order, order_id)
        if order is None:
            raise AppError("Order not found.", code="ORDER_NOT_FOUND", status_code=404)

        order_status = order.status
        payment = tx1.scalar(
            select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())
        )
        payment_id = payment.id if payment is not None else None
        pending_refund = tx1.scalar(
            select(Refund)
            .where(
                Refund.order_id == order.id,
                Refund.status.in_((RefundStatus.PENDING.value, RefundStatus.UNKNOWN.value)),
            )
            .order_by(Refund.attempt_number.desc())
        )
        pending_refund_id = pending_refund.id if pending_refund is not None else None
        pending_attempt = pending_refund.attempt_number if pending_refund is not None else None

        if order_status != OrderStatus.PENDING_PAYMENT.value and pending_refund_id is None:
            return ReconcileOrderResponse(
                order=build_order_response(tx1, order),
                action_taken="noop",
            )

    # ---------------- Case A: Reconcile Stuck pending_payment Order ----------------
    if order_status == OrderStatus.PENDING_PAYMENT.value:
        with session_factory() as gw_db:
            charge = gateway.get_charge(gw_db, gateway_ref=f"chg_ord_{order_id}")

        if charge is None or charge.status == GatewayChargeStatus.PENDING.value:
            with session_factory() as ro_db:
                cur_order = ro_db.get(Order, order_id)
                assert cur_order is not None
                return ReconcileOrderResponse(
                    order=build_order_response(ro_db, cur_order),
                    action_taken="charge_still_pending",
                )

        with session_factory() as tx2:
            now = clock.now()
            if charge.status == GatewayChargeStatus.SUCCEEDED.value:
                cond = tx2.execute(
                    update(Order)
                    .where(
                        Order.id == order_id,
                        Order.status == OrderStatus.PENDING_PAYMENT.value,
                    )
                    .values(status=OrderStatus.PAID.value, updated_at=now)
                )
                cur_order = tx2.get(Order, order_id)
                assert cur_order is not None
                if cond.rowcount != 1:
                    return ReconcileOrderResponse(
                        order=build_order_response(tx2, cur_order),
                        action_taken="already_settled",
                    )

                if payment_id is not None:
                    tx2.execute(
                        update(Payment)
                        .where(Payment.id == payment_id)
                        .values(
                            status=PaymentStatus.SUCCEEDED.value,
                            gateway_charge_id=charge.id,
                            failure_code=None,
                            updated_at=now,
                        )
                    )
                for item in _load_sorted_order_items(tx2, order_id):
                    commit_sale(
                        tx2,
                        clock,
                        product_id=item.product_id,
                        quantity=item.quantity,
                        order_id=order_id,
                        note=f"Reconciled sale {cur_order.order_number}",
                        commit=False,
                    )
                consume_coupon(tx2, clock, order_id=order_id, commit=False)

                if cur_order.cart_id is not None:
                    cart = tx2.get(Cart, cur_order.cart_id)
                    if cart is not None and cart.status == CartStatus.ACTIVE.value:
                        cart.status = CartStatus.CHECKED_OUT.value
                        cart.updated_at = now

                tx2.add(
                    OrderStatusHistory(
                        order_id=order_id,
                        from_status=OrderStatus.PENDING_PAYMENT.value,
                        to_status=OrderStatus.PAID.value,
                        reason="Reconciled succeeded gateway charge",
                        created_at=now,
                    )
                )
                tx2.flush()
                tx2.refresh(cur_order)
                order_resp = build_order_response(tx2, cur_order)
                idem = tx2.scalar(
                    select(IdempotencyKey).where(
                        IdempotencyKey.scope == f"checkout:user:{cur_order.user_id}",
                        IdempotencyKey.key == cur_order.idempotency_key,
                    )
                )
                if idem is not None and idem.response_body is None:
                    idem.response_status = 201
                    idem.response_body = order_resp.model_dump_json()
                tx2.commit()
                return ReconcileOrderResponse(order=order_resp, action_taken="settled_paid")

            # Gateway charge is 'failed' or 'voided'
            is_voided = charge.status == GatewayChargeStatus.VOIDED.value
            target_order_status = (
                OrderStatus.CANCELLED.value if is_voided else OrderStatus.PAYMENT_FAILED.value
            )
            cond = tx2.execute(
                update(Order)
                .where(
                    Order.id == order_id,
                    Order.status == OrderStatus.PENDING_PAYMENT.value,
                )
                .values(status=target_order_status, updated_at=now)
            )
            cur_order = tx2.get(Order, order_id)
            assert cur_order is not None
            if cond.rowcount != 1:
                return ReconcileOrderResponse(
                    order=build_order_response(tx2, cur_order),
                    action_taken="already_settled",
                )

            if payment_id is not None:
                tx2.execute(
                    update(Payment)
                    .where(Payment.id == payment_id)
                    .values(
                        status=(
                            PaymentStatus.VOIDED.value if is_voided else PaymentStatus.FAILED.value
                        ),
                        gateway_charge_id=charge.id,
                        failure_code=charge.failure_reason or "RECONCILED_FAILURE",
                        updated_at=now,
                    )
                )
            for item in _load_sorted_order_items(tx2, order_id):
                release_stock(
                    tx2,
                    clock,
                    product_id=item.product_id,
                    quantity=item.quantity,
                    order_id=order_id,
                    note=f"Reconciled release {cur_order.order_number}",
                    commit=False,
                )
            release_coupon(tx2, clock, order_id=order_id, commit=False)
            tx2.add(
                OrderStatusHistory(
                    order_id=order_id,
                    from_status=OrderStatus.PENDING_PAYMENT.value,
                    to_status=target_order_status,
                    reason=charge.failure_reason or "Reconciled failed/voided gateway charge",
                    created_at=now,
                )
            )
            tx2.flush()
            tx2.refresh(cur_order)
            order_resp = build_order_response(tx2, cur_order)
            tx2.commit()
            return ReconcileOrderResponse(
                order=order_resp,
                action_taken="settled_cancelled" if is_voided else "settled_payment_failed",
            )

    # ---------------- Case B: Reconcile Indeterminate Refund on Paid Order ----------------
    assert pending_refund_id is not None and pending_attempt is not None
    with session_factory() as gw_db:
        gw_refund = gateway.get_refund(
            gw_db,
            gateway_ref=f"ref_ord_{order_id}_att_{pending_attempt}",
        )

    if gw_refund is not None and gw_refund.status in (
        GatewayRefundStatus.PENDING.value,
        GatewayRefundStatus.UNKNOWN.value,
    ):
        with session_factory() as ro_db:
            cur_order = ro_db.get(Order, order_id)
            assert cur_order is not None
            return ReconcileOrderResponse(
                order=build_order_response(ro_db, cur_order),
                action_taken="refund_still_unknown",
            )

    with session_factory() as tx2:
        now = clock.now()
        waiting_idem = tx2.scalar(
            select(IdempotencyKey)
            .where(
                IdempotencyKey.scope == f"refund:order:{order_id}",
                IdempotencyKey.response_body.is_(None),
            )
            .order_by(IdempotencyKey.id.desc())
        )

        if gw_refund is None or gw_refund.status == GatewayRefundStatus.FAILED.value:
            ref_cond = tx2.execute(
                update(Refund)
                .where(
                    Refund.id == pending_refund_id,
                    Refund.status.in_((RefundStatus.PENDING.value, RefundStatus.UNKNOWN.value)),
                )
                .values(
                    status=RefundStatus.FAILED.value,
                    gateway_refund_id=gw_refund.id if gw_refund is not None else None,
                    updated_at=now,
                )
            )
            cur_order = tx2.get(Order, order_id)
            assert cur_order is not None
            if ref_cond.rowcount != 1:
                return ReconcileOrderResponse(
                    order=build_order_response(tx2, cur_order),
                    action_taken="already_settled",
                )
            if waiting_idem is not None:
                waiting_idem.response_status = 402
                waiting_idem.response_body = json.dumps(
                    {
                        "error": {
                            "code": "REFUND_FAILED",
                            "message": "Gateway refund was declined.",
                            "details": {
                                "order_id": order_id,
                                "attempt_number": pending_attempt,
                                "reason": (
                                    gw_refund.failure_reason
                                    if gw_refund is not None and gw_refund.failure_reason
                                    else "Gateway refund not found or failed"
                                ),
                            },
                        }
                    }
                )
            tx2.commit()
            return ReconcileOrderResponse(
                order=build_order_response(tx2, cur_order),
                action_taken="refund_marked_failed",
            )

        # Gateway refund succeeded: guard both Refund and Order with conditional UPDATEs.
        ref_cond = tx2.execute(
            update(Refund)
            .where(
                Refund.id == pending_refund_id,
                Refund.status.in_((RefundStatus.PENDING.value, RefundStatus.UNKNOWN.value)),
            )
            .values(
                status=RefundStatus.SUCCEEDED.value,
                gateway_refund_id=gw_refund.id,
                updated_at=now,
            )
        )
        ord_cond = tx2.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == OrderStatus.PAID.value)
            .values(status=OrderStatus.REFUNDED.value, updated_at=now)
        )
        cur_order = tx2.get(Order, order_id)
        assert cur_order is not None
        if ref_cond.rowcount != 1 or ord_cond.rowcount != 1:
            tx2.rollback()
            refreshed = tx2.get(Order, order_id)
            assert refreshed is not None
            return ReconcileOrderResponse(
                order=build_order_response(tx2, refreshed),
                action_taken="already_settled",
            )

        for item in _load_sorted_order_items(tx2, order_id):
            restore_return(
                tx2,
                clock,
                product_id=item.product_id,
                quantity=item.quantity,
                order_id=order_id,
                note=f"Reconciled refund {cur_order.order_number}",
                commit=False,
            )
        tx2.add(
            OrderStatusHistory(
                order_id=order_id,
                from_status=OrderStatus.PAID.value,
                to_status=OrderStatus.REFUNDED.value,
                reason="Reconciled succeeded gateway refund",
                created_at=now,
            )
        )
        tx2.flush()
        tx2.refresh(cur_order)
        order_resp = build_order_response(tx2, cur_order)
        if waiting_idem is not None:
            waiting_idem.response_status = 200
            waiting_idem.response_body = order_resp.model_dump_json()
        tx2.commit()
        return ReconcileOrderResponse(
            order=order_resp,
            action_taken="refund_settled_succeeded",
        )
