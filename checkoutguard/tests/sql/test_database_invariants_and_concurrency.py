"""Deterministic two-session contention and 18-table SQL financial/inventory invariant tests."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.clock import FixedClock
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.models import (
    Coupon,
    CouponRedemption,
    GatewayCharge,
    GatewayRefund,
    Inventory,
    Order,
    OrderItem,
    Payment,
    Product,
    Refund,
    StockMovement,
    User,
)
from app.models.enums import CouponDiscountType, OrderStatus, PaymentStatus, RefundStatus
from app.payments import MockPaymentGateway
from app.schemas.order import (
    CancelOrderRequest,
    CheckoutRequest,
    RefundOrderRequest,
    ShippingAddressRequest,
)
from app.seed.demo_data import seed_demo_data
from app.services.cart_service import add_cart_item
from app.services.checkout_service import execute_checkout
from app.services.coupon_service import reserve_coupon
from app.services.inventory_service import get_on_hand_ledger_sum, reserve_stock
from app.services.refund_service import cancel_order, reconcile_order, refund_order
from tests.conftest import run_migrations
from tests.factories import (
    make_category,
    make_coupon,
    make_product_with_stock,
    make_user,
)

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("inventory"),
    pytest.mark.flow("checkout"),
]

SHIPPING = ShippingAddressRequest(
    full_name="Devika Menon",
    line1="5 Marine Drive",
    city="Kochi",
    state="Kerala",
    postal_code="682011",
    country="IN",
)


def test_deterministic_two_session_last_unit_stock_and_last_use_coupon_contention(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{(tmp_path / 'contention.db').as_posix()}"
    run_migrations(db_url)
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    clock = FixedClock(NOW)

    try:
        with session_factory() as setup_db:
            user_a = make_user(setup_db, clock, seq=1)
            user_b = make_user(setup_db, clock, seq=2)
            cat = make_category(setup_db, clock, seq=1)
            prod, _ = make_product_with_stock(
                setup_db,
                clock,
                category_id=cat.id,
                seq=1,
                price_minor=50_000,
                initial_stock=1,
            )
            coupon = make_coupon(
                setup_db,
                clock,
                code="LASTONE",
                discount_type=CouponDiscountType.FIXED_MINOR,
                discount_value=5_000,
                max_uses=1,
            )
            ord_a = Order(
                order_number="ORD-CONT-A",
                user_id=user_a.id,
                idempotency_key="cont-a",
                status="pending_payment",
                currency="INR",
                subtotal_minor=50_000,
                discount_minor=5_000,
                tax_minor=8_100,
                shipping_minor=0,
                total_minor=53_100,
                created_at=NOW,
                updated_at=NOW,
            )
            ord_b = Order(
                order_number="ORD-CONT-B",
                user_id=user_b.id,
                idempotency_key="cont-b",
                status="pending_payment",
                currency="INR",
                subtotal_minor=50_000,
                discount_minor=5_000,
                tax_minor=8_100,
                shipping_minor=0,
                total_minor=53_100,
                created_at=NOW,
                updated_at=NOW,
            )
            setup_db.add_all([ord_a, ord_b])
            setup_db.commit()
            product_id = prod.id
            coupon_id = coupon.id
            user_a_id, user_b_id = user_a.id, user_b.id
            ord_a_id, ord_b_id = ord_a.id, ord_b.id

        # 1) Deterministic two-session last-unit stock contention (no OS threads)
        with session_factory() as session_a, session_factory() as session_b:
            # Both sessions observe available == 1 before either reserves
            snap_a = session_a.scalar(select(Inventory).where(Inventory.product_id == product_id))
            snap_b = session_b.scalar(select(Inventory).where(Inventory.product_id == product_id))
            assert snap_a is not None and (snap_a.on_hand - snap_a.reserved) == 1
            assert snap_b is not None and (snap_b.on_hand - snap_b.reserved) == 1

            # Session A wins the last unit
            won_inv = reserve_stock(
                session_a, clock, product_id=product_id, quantity=1, order_id=ord_a_id
            )
            assert won_inv.reserved == 1

            # Session B (still holding its stale pre-read ORM snapshot) is blocked atomically
            with pytest.raises(AppError) as stock_err:
                reserve_stock(
                    session_b, clock, product_id=product_id, quantity=1, order_id=ord_b_id
                )
            assert stock_err.value.code == "INSUFFICIENT_STOCK"
            assert stock_err.value.status_code == 409

        # 2) Deterministic two-session last-use coupon contention (max_uses == 1)
        with session_factory() as session_a, session_factory() as session_b:
            cpn_a = session_a.get(Coupon, coupon_id)
            cpn_b = session_b.get(Coupon, coupon_id)
            assert cpn_a is not None and cpn_a.used_count == 0
            assert cpn_b is not None and cpn_b.used_count == 0

            red_a = reserve_coupon(
                session_a,
                clock,
                code="LASTONE",
                user_id=user_a_id,
                order_id=ord_a_id,
                subtotal_minor=50_000,
            )
            assert red_a.status == "reserved"

            with pytest.raises(AppError) as cpn_err:
                reserve_coupon(
                    session_b,
                    clock,
                    code="LASTONE",
                    user_id=user_b_id,
                    order_id=ord_b_id,
                    subtotal_minor=50_000,
                )
            assert cpn_err.value.code == "COUPON_USAGE_LIMIT_REACHED"
            assert cpn_err.value.status_code == 409

        with session_factory() as audit_db:
            inv = audit_db.scalar(select(Inventory).where(Inventory.product_id == product_id))
            cpn = audit_db.get(Coupon, coupon_id)
            red_count = audit_db.scalar(
                select(func.count(CouponRedemption.id)).where(
                    CouponRedemption.coupon_id == coupon_id
                )
            )
            assert inv is not None and inv.on_hand == 1 and inv.reserved == 1
            assert get_on_hand_ledger_sum(audit_db, product_id) == 1
            assert cpn is not None and cpn.used_count == 1
            assert red_count == 1
    finally:
        engine.dispose()


@pytest.mark.area("orders")
def test_mixed_order_lifecycles_satisfy_global_sql_invariants(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'invariants.db').as_posix()}"
    run_migrations(db_url)
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    clock = FixedClock(NOW)
    settings = Settings(environment="test", database_url=db_url)
    gateway = MockPaymentGateway()

    try:
        with session_factory() as db:
            seed_demo_data(db, clock=clock)
            make_coupon(
                db,
                clock,
                code="FREEALL",
                discount_type=CouponDiscountType.PERCENT_BP,
                discount_value=10_000,
            )
            user = db.scalar(select(User).where(User.email == "customer@checkoutguard.demo"))
            kbd = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
            cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
            stand = db.scalar(select(Product).where(Product.sku == "CG-OFF-001"))
            assert user is not None and kbd is not None and cable is not None and stand is not None
            user_id = user.id
            kbd_id, cable_id, stand_id = kbd.id, cable.id, stand.id
            db.commit()

        # Flow 1: Paid order (stays paid)
        with session_factory() as db:
            add_cart_item(db, clock, user_id=user_id, product_id=kbd_id, quantity=2)
        execute_checkout(
            session_factory,
            settings,
            clock,
            gateway,
            user_id=user_id,
            idempotency_key="inv-ord-paid",
            payload=CheckoutRequest(
                shipping_address=SHIPPING, coupon_code="DEMO10", payment_token="tok_visa"
            ),
        )

        # Flow 2: Declined order (payment_failed)
        with session_factory() as db:
            add_cart_item(db, clock, user_id=user_id, product_id=cable_id, quantity=3)
        declined = execute_checkout(
            session_factory,
            settings,
            clock,
            gateway,
            user_id=user_id,
            idempotency_key="inv-ord-declined",
            payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_decline"),
        )
        assert declined.status_code == 402

        # Flow 3: Timed-out checkout -> Cancelled (cart already holds 3 cables from Flow 2)
        with pytest.raises(AppError):
            execute_checkout(
                session_factory,
                settings,
                clock,
                gateway,
                user_id=user_id,
                idempotency_key="inv-ord-cancel",
                payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_timeout"),
            )
        with session_factory() as db:
            cancel_ord = db.scalar(select(Order).where(Order.idempotency_key == "inv-ord-cancel"))
            assert cancel_ord is not None
            cancel_ord_id = cancel_ord.id
        cancel_order(
            session_factory,
            settings,
            clock,
            gateway,
            order_id=cancel_ord_id,
            user_id=user_id,
            payload=CancelOrderRequest(reason="Audit cancel"),
            idempotency_key="inv-cancel-key",
        )

        # Flow 4: Paid order -> Failed refund attempt 1 -> Succeeded refund attempt 2 (refunded)
        execute_checkout(
            session_factory,
            settings,
            clock,
            gateway,
            user_id=user_id,
            idempotency_key="inv-ord-refund",
            payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_visa"),
        )
        with session_factory() as db:
            ref_ord = db.scalar(select(Order).where(Order.idempotency_key == "inv-ord-refund"))
            assert ref_ord is not None
            ref_ord_id = ref_ord.id
        assert (
            refund_order(
                session_factory,
                settings,
                clock,
                gateway,
                order_id=ref_ord_id,
                payload=RefundOrderRequest(payment_token="tok_refund_fail"),
            ).status_code
            == 402
        )
        assert (
            refund_order(
                session_factory,
                settings,
                clock,
                gateway,
                order_id=ref_ord_id,
                payload=RefundOrderRequest(payment_token="tok_refund_ok"),
            ).status_code
            == 200
        )

        # Flow 5: Zero-total paid order
        with session_factory() as db:
            add_cart_item(db, clock, user_id=user_id, product_id=stand_id, quantity=1)
        zero_out = execute_checkout(
            session_factory,
            settings,
            clock,
            gateway,
            user_id=user_id,
            idempotency_key="inv-ord-zero",
            payload=CheckoutRequest(
                shipping_address=SHIPPING, coupon_code="FREEALL", payment_token="tok_visa"
            ),
        )
        assert zero_out.status_code == 201

        # Flow 6: Timed-out checkout -> Settled out-of-band -> Reconciled to paid
        with session_factory() as db:
            add_cart_item(db, clock, user_id=user_id, product_id=stand_id, quantity=1)
        with pytest.raises(AppError):
            execute_checkout(
                session_factory,
                settings,
                clock,
                gateway,
                user_id=user_id,
                idempotency_key="inv-ord-reconcile",
                payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_timeout"),
            )
        with session_factory() as db:
            rec_ord = db.scalar(select(Order).where(Order.idempotency_key == "inv-ord-reconcile"))
            assert rec_ord is not None
            rec_ord_id = rec_ord.id
            gateway.settle_pending_charge(
                db, clock, gateway_ref=f"chg_ord_{rec_ord_id}", succeed=True
            )
        reconcile_order(session_factory, clock, gateway, order_id=rec_ord_id)

        # ---------------- SQL Invariant Audit Across Tables ----------------
        with session_factory() as audit:
            # 1) Inventory & ledger parity
            for inv in audit.scalars(select(Inventory)).all():
                assert 0 <= inv.reserved <= inv.on_hand
                assert inv.reserved == 0  # No orders left in pending_payment
                assert inv.on_hand == get_on_hand_ledger_sum(audit, inv.product_id)

            # 2) Order totals, items, payments, refunds, and gateway parity
            orders = audit.scalars(select(Order)).all()
            assert len(orders) == 6
            for order in orders:
                items = audit.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
                assert sum(i.quantity * i.unit_price_minor for i in items) == order.subtotal_minor
                assert all(i.line_total_minor == i.quantity * i.unit_price_minor for i in items)
                assert (
                    order.total_minor
                    == order.subtotal_minor
                    - order.discount_minor
                    + order.tax_minor
                    + order.shipping_minor
                )

                payments = audit.scalars(select(Payment).where(Payment.order_id == order.id)).all()
                if order.total_minor == 0:
                    assert payments == []
                elif order.status in (OrderStatus.PAID.value, OrderStatus.REFUNDED.value):
                    succeeded = [p for p in payments if p.status == PaymentStatus.SUCCEEDED.value]
                    assert len(succeeded) == 1
                    pay = succeeded[0]
                    assert pay.amount_minor == order.total_minor
                    assert pay.gateway_charge_id is not None
                    gw_chg = audit.get(GatewayCharge, pay.gateway_charge_id)
                    assert gw_chg is not None
                    assert gw_chg.status == "succeeded"
                    assert gw_chg.amount_minor == order.total_minor

                if order.status == OrderStatus.REFUNDED.value and order.total_minor > 0:
                    refunds = audit.scalars(select(Refund).where(Refund.order_id == order.id)).all()
                    ok_refs = [r for r in refunds if r.status == RefundStatus.SUCCEEDED.value]
                    assert len(ok_refs) == 1
                    assert ok_refs[0].amount_minor == order.total_minor
                    gw_ref = audit.get(GatewayRefund, ok_refs[0].gateway_refund_id)
                    assert gw_ref is not None and gw_ref.status == "succeeded"
                    # Every order item has exactly 1 'return' StockMovement
                    for item in items:
                        ret_count = audit.scalar(
                            select(func.count(StockMovement.id)).where(
                                StockMovement.order_id == order.id,
                                StockMovement.product_id == item.product_id,
                                StockMovement.reason == "return",
                            )
                        )
                        assert ret_count == 1

            # 3) Coupon used_count matches active (reserved + consumed) redemptions
            for coupon in audit.scalars(select(Coupon)).all():
                active_count = audit.scalar(
                    select(func.count(CouponRedemption.id)).where(
                        CouponRedemption.coupon_id == coupon.id,
                        CouponRedemption.status.in_(("reserved", "consumed")),
                    )
                )
                assert coupon.used_count == int(active_count or 0)
    finally:
        engine.dispose()
