from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.clock import Clock, FixedClock
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.models import IdempotencyKey, Inventory, Order, Payment, Product, User
from app.models.gateway import GatewayCharge
from app.payments import MockPaymentGateway
from app.schemas.order import CheckoutRequest, ShippingAddressRequest
from app.seed.demo_data import seed_demo_data
from app.services.cart_service import add_cart_item
from app.services.checkout_service import execute_checkout

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("orders"),
    pytest.mark.flow("checkout"),
]

SHIPPING = ShippingAddressRequest(
    full_name="Test Buyer",
    line1="10 Park Street",
    city="Kolkata",
    state="West Bengal",
    postal_code="700016",
    country="IN",
)


class _SpyGateway(MockPaymentGateway):
    """Spy gateway verifying Tx 1 is committed and closed before charge() runs."""

    def __init__(self, independent_factory: sessionmaker[Session]) -> None:
        self._independent_factory = independent_factory
        self.observed_order_status: str | None = None
        self.observed_payment_status: str | None = None
        self.observed_reserved: int | None = None

    def charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayCharge:
        order_id = int(gateway_ref.removeprefix("chg_ord_"))
        # Read from a brand-new connection: if Tx 1 were uncommitted, this would not see the rows
        # (and on SQLite a write inside super().charge would deadlock if Tx 1 held a write lock).
        with self._independent_factory() as probe:
            order = probe.get(Order, order_id)
            payment = probe.scalar(select(Payment).where(Payment.order_id == order_id))
            inv = probe.scalar(select(Inventory).where(Inventory.reserved > 0))
            assert order is not None
            assert payment is not None
            assert inv is not None
            self.observed_order_status = order.status
            self.observed_payment_status = payment.status
            self.observed_reserved = inv.reserved

        return super().charge(
            db,
            clock,
            gateway_ref=gateway_ref,
            amount_minor=amount_minor,
            currency=currency,
            outcome=outcome,
            failure_reason=failure_reason,
            commit=commit,
        )


def test_tx1_commits_before_gateway_charge_is_called(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'two_tx.db').as_posix()}"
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
            add_cart_item(db, clock, user_id=user_id, product_id=product.id, quantity=3)

        spy = _SpyGateway(probe_factory)
        outcome = execute_checkout(
            session_factory,
            settings,
            clock,
            spy,
            user_id=user_id,
            idempotency_key="idem-two-tx",
            payload=CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_visa"),
        )
        assert outcome.status_code == 201
        assert spy.observed_order_status == "pending_payment"
        assert spy.observed_payment_status == "pending"
        assert spy.observed_reserved == 3
    finally:
        probe_engine.dispose()
        engine.dispose()


def test_concurrent_idempotency_integrity_error_never_returns_500(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'race_tx.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    other_engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    other_factory = create_session_factory(other_engine)
    clock = FixedClock(NOW)
    settings = Settings(environment="test", database_url=db_url)

    try:
        with session_factory() as db:
            seed_demo_data(db, clock=clock)
            user = db.scalar(select(User).where(User.email == "customer@checkoutguard.demo"))
            product = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
            assert user is not None and product is not None
            user_id = user.id
            add_cart_item(db, clock, user_id=user_id, product_id=product.id, quantity=1)

        payload = CheckoutRequest(shipping_address=SHIPPING, payment_token="tok_visa")

        # Simulate a concurrent writer committing the same (scope, key) right before tx1 flushes.
        injected = {"done": False}

        @event.listens_for(Session, "before_flush")
        def _inject_concurrent_idem(session: Session, _flush_context, _instances) -> None:
            if injected["done"]:
                return
            if any(isinstance(obj, IdempotencyKey) for obj in session.new):
                injected["done"] = True
                with other_factory() as winner:
                    winner.add(
                        IdempotencyKey(
                            scope=f"checkout:user:{user_id}",
                            key="idem-race-1",
                            request_hash="different-payload-hash",
                            response_status=None,
                            response_body=None,
                            expires_at=NOW + timedelta(hours=24),
                            created_at=NOW,
                        )
                    )
                    winner.commit()

        try:
            with pytest.raises(AppError) as exc_info:
                execute_checkout(
                    session_factory,
                    settings,
                    clock,
                    MockPaymentGateway(),
                    user_id=user_id,
                    idempotency_key="idem-race-1",
                    payload=payload,
                )
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "IDEMPOTENCY_KEY_CONFLICT"
        finally:
            event.remove(Session, "before_flush", _inject_concurrent_idem)

        # Also verify an in-progress matching request_hash returns 409 CHECKOUT_IN_PROGRESS
        from app.services.checkout_service import _compute_request_hash

        with other_factory() as winner:
            winner.add(
                IdempotencyKey(
                    scope=f"checkout:user:{user_id}",
                    key="idem-in-progress",
                    request_hash=_compute_request_hash(payload),
                    response_status=None,
                    response_body=None,
                    expires_at=NOW + timedelta(hours=24),
                    created_at=NOW,
                )
            )
            winner.commit()

        with pytest.raises(AppError) as in_prog:
            execute_checkout(
                session_factory,
                settings,
                clock,
                MockPaymentGateway(),
                user_id=user_id,
                idempotency_key="idem-in-progress",
                payload=payload,
            )
        assert in_prog.value.status_code == 409
        assert in_prog.value.code == "CHECKOUT_IN_PROGRESS"
    finally:
        other_engine.dispose()
        engine.dispose()
