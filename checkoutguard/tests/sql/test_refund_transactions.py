from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.clock import Clock, FixedClock
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models import Order, Payment, Product, Refund, User
from app.models.gateway import GatewayRefund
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
from app.services.inventory_service import get_on_hand_ledger_sum
from app.services.refund_service import cancel_order, reconcile_order, refund_order

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("payment"),
    pytest.mark.flow("refund"),
]

SHIPPING = ShippingAddressRequest(
    full_name="Test Buyer",
    line1="88 Anna Salai",
    city="Chennai",
    state="Tamil Nadu",
    postal_code="600002",
    country="IN",
)


class _SpyRefundGateway(MockPaymentGateway):
    """Spy gateway verifying Tx 1 commits Refund(status='pending') before refund_charge() runs."""

    def __init__(self, independent_factory: sessionmaker[Session]) -> None:
        self._independent_factory = independent_factory
        self.observed_refund_status: str | None = None
        self.observed_order_status: str | None = None

    def refund_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_charge_id: int,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayRefund:
        order_id = int(gateway_ref.split("_")[2])
        with self._independent_factory() as probe:
            order = probe.get(Order, order_id)
            refund = probe.scalar(
                select(Refund)
                .where(Refund.order_id == order_id)
                .order_by(Refund.attempt_number.desc())
            )
            assert order is not None and refund is not None
            self.observed_order_status = order.status
            self.observed_refund_status = refund.status

        return super().refund_charge(
            db,
            clock,
            gateway_charge_id=gateway_charge_id,
            gateway_ref=gateway_ref,
            amount_minor=amount_minor,
            currency=currency,
            outcome=outcome,
            failure_reason=failure_reason,
            commit=commit,
        )


def test_refund_tx1_commits_before_gateway_and_tombstone_blocks_late_charge(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'ref_tx.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    probe_engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    probe_factory = create_session_factory(probe_engine)
    clock = FixedClock(NOW)
    settings = Settings(environment="test", database_url=db_url)

    try:
        with session_factory() as db:
            seed_demo_data(db, clock=clock)
            user = db.scalar(select(User).where(User.email == "customer@checkoutguard.demo"))
            product = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
            assert user is not None and product is not None
            user_id = user.id
            product_id = product.id
            add_cart_item(db, clock, user_id=user_id, product_id=product_id, quantity=2)

        spy = _SpyRefundGateway(probe_factory)
        co = execute_checkout(
            session_factory,
            settings,
            clock,
            spy,
            user_id=user_id,
            idempotency_key="idem-paid-1",
            payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_visa"),
        )
        assert co.status_code == 201

        with session_factory() as db:
            order = db.scalar(select(Order).where(Order.idempotency_key == "idem-paid-1"))
            assert order is not None
            order_id = order.id

        ref_out = refund_order(
            session_factory,
            settings,
            clock,
            spy,
            order_id=order_id,
            payload=RefundOrderRequest(reason="Two-tx check"),
            idempotency_key="ref-two-tx-1",
        )
        assert ref_out.status_code == 200
        assert spy.observed_order_status == "paid"
        assert spy.observed_refund_status == "pending"

        # Repeated reconcile on an already-refunded order is a safe noop
        rec = reconcile_order(session_factory, clock, spy, order_id=order_id)
        assert rec.action_taken == "noop"

        # Simulate a pending_payment order with no gateway charge yet; cancel writes tombstone
        with session_factory() as db:
            orphan_order = Order(
                order_number="ORD-ORPHAN-1",
                user_id=user_id,
                idempotency_key="idem-orphan-1",
                status="pending_payment",
                currency="INR",
                subtotal_minor=10_000,
                discount_minor=0,
                tax_minor=1_800,
                shipping_minor=0,
                total_minor=11_800,
                created_at=NOW,
                updated_at=NOW,
            )
            db.add(orphan_order)
            db.flush()
            db.add(
                Payment(
                    order_id=orphan_order.id,
                    status="unknown",
                    amount_minor=11_800,
                    currency="INR",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            orphan_id = orphan_order.id
            db.commit()

        cancel_out = cancel_order(
            session_factory,
            settings,
            clock,
            spy,
            order_id=orphan_id,
            user_id=user_id,
            payload=CancelOrderRequest(reason="Never arrived at gateway"),
        )
        assert cancel_out.status_code == 200

        with session_factory() as db:
            tombstone = spy.get_charge(db, gateway_ref=f"chg_ord_{orphan_id}")
            assert tombstone is not None and tombstone.status == "voided"
            # Even if a delayed charge() arrives with the same gateway_ref, it returns 'voided'!
            late = spy.charge(
                db,
                clock,
                gateway_ref=f"chg_ord_{orphan_id}",
                amount_minor=11_800,
                outcome="succeeded",
            )
            assert late.status == "voided"
            assert get_on_hand_ledger_sum(db, product_id) == 25
    finally:
        probe_engine.dispose()
        engine.dispose()
