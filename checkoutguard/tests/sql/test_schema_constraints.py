from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.db import create_db_engine, create_session_factory
from app.models import (
    Cart,
    CartItem,
    Category,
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

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("orders"),
    pytest.mark.flow("foundation"),
]


@pytest.fixture
def db_session(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'constraints.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_user(session: Session, email: str = "buyer@example.com") -> User:
    user = User(
        email=email,
        password_hash="hashed",
        full_name="Buyer",
        role="customer",
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(user)
    session.flush()
    return user


def _create_product(session: Session, sku: str = "SKU-1", price_minor: int = 10_000) -> Product:
    cat = Category(name=f"Cat-{sku}", slug=f"cat-{sku.lower()}", created_at=NOW, updated_at=NOW)
    session.add(cat)
    session.flush()
    product = Product(
        category_id=cat.id,
        sku=sku,
        slug=sku.lower(),
        name=f"Product {sku}",
        price_minor=price_minor,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(product)
    session.flush()
    return product


def _create_order(
    session: Session,
    user: User,
    *,
    order_number: str = "ORD-1",
    idempotency_key: str = "idem-1",
    status: str = "pending_payment",
    subtotal_minor: int = 10_000,
    discount_minor: int = 0,
    tax_minor: int = 1_800,
    shipping_minor: int = 500,
    total_minor: int = 12_300,
) -> Order:
    order = Order(
        order_number=order_number,
        user_id=user.id,
        idempotency_key=idempotency_key,
        status=status,
        currency="INR",
        subtotal_minor=subtotal_minor,
        discount_minor=discount_minor,
        tax_minor=tax_minor,
        shipping_minor=shipping_minor,
        total_minor=total_minor,
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(order)
    session.flush()
    return order


def test_inventory_checks(db_session: Session) -> None:
    product = _create_product(db_session)

    db_session.add(
        Inventory(product_id=product.id, on_hand=5, reserved=6, updated_at=NOW),
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_stock_movement_reasons_and_return_partial_unique_index(db_session: Session) -> None:
    user = _create_user(db_session)
    product = _create_product(db_session)
    order = _create_order(db_session, user)

    # Invalid reason rejected
    db_session.add(
        StockMovement(
            product_id=product.id,
            order_id=order.id,
            reason="refund_restore",
            quantity_delta=1,
            created_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _create_user(db_session)
    product = _create_product(db_session)
    order = _create_order(db_session, user)

    # First return for (order_id, product_id) succeeds; second is blocked by partial unique index
    db_session.add(
        StockMovement(
            product_id=product.id,
            order_id=order.id,
            reason="return",
            quantity_delta=1,
            created_at=NOW,
        )
    )
    db_session.flush()

    db_session.add(
        StockMovement(
            product_id=product.id,
            order_id=order.id,
            reason="return",
            quantity_delta=1,
            created_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_cart_active_partial_unique_and_item_quantity_bounds(db_session: Session) -> None:
    user = _create_user(db_session)
    product = _create_product(db_session)

    checked_out = Cart(user_id=user.id, status="checked_out", created_at=NOW, updated_at=NOW)
    active1 = Cart(user_id=user.id, status="active", created_at=NOW, updated_at=NOW)
    db_session.add_all([checked_out, active1])
    db_session.flush()

    # Quantity bounds 1..99
    db_session.add(
        CartItem(
            cart_id=active1.id, product_id=product.id, quantity=100, created_at=NOW, updated_at=NOW
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _create_user(db_session)
    db_session.add(Cart(user_id=user.id, status="active", created_at=NOW, updated_at=NOW))
    db_session.flush()
    db_session.add(Cart(user_id=user.id, status="active", created_at=NOW, updated_at=NOW))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_coupon_and_redemption_checks(db_session: Session) -> None:
    user = _create_user(db_session)
    order = _create_order(db_session, user)

    # percent_bp > 10000 rejected
    db_session.add(
        Coupon(
            code="BADPCT",
            discount_type="percent_bp",
            discount_value=10_001,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _create_user(db_session)
    order = _create_order(db_session, user)
    coupon = Coupon(
        code="SAVE10",
        discount_type="percent_bp",
        discount_value=1_000,
        max_uses=5,
        max_uses_per_user=1,
        starts_at=NOW,
        ends_at=NOW + timedelta(days=7),
        created_at=NOW,
        updated_at=NOW,
    )
    db_session.add(coupon)
    db_session.flush()

    # Invalid redemption status rejected
    db_session.add(
        CouponRedemption(
            coupon_id=coupon.id,
            user_id=user.id,
            order_id=order.id,
            status="invalid",
            discount_minor=1_000,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_order_totals_statuses_and_payment_partial_unique(db_session: Session) -> None:
    user = _create_user(db_session)
    product = _create_product(db_session)

    # Mismatched total_minor rejected (missing shipping_minor in total)
    db_session.add(
        Order(
            order_number="ORD-BAD",
            user_id=user.id,
            idempotency_key="bad-total",
            status="paid",
            subtotal_minor=10_000,
            discount_minor=0,
            tax_minor=1_800,
            shipping_minor=500,
            total_minor=11_800,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    user = _create_user(db_session)
    product = _create_product(db_session)
    order = _create_order(db_session, user, status="paid")
    db_session.add(
        OrderItem(
            order_id=order.id,
            product_id=product.id,
            product_name=product.name,
            sku=product.sku,
            quantity=2,
            unit_price_minor=5_000,
            line_total_minor=10_000,
            created_at=NOW,
        )
    )
    db_session.flush()

    # Multiple failed/voided payments allowed, but at most one succeeded payment per order
    db_session.add(
        Payment(
            order_id=order.id,
            status="failed",
            amount_minor=12_300,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    db_session.add(
        Payment(
            order_id=order.id,
            status="succeeded",
            amount_minor=12_300,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    db_session.flush()

    db_session.add(
        Payment(
            order_id=order.id,
            status="succeeded",
            amount_minor=12_300,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_refund_attempt_number_and_gateway_statuses(db_session: Session) -> None:
    user = _create_user(db_session)
    order = _create_order(db_session, user, status="paid")
    charge = GatewayCharge(
        gateway_ref="gw_chg_1",
        status="voided",
        amount_minor=12_300,
        created_at=NOW,
        updated_at=NOW,
    )
    db_session.add(charge)
    db_session.flush()

    gw_refund = GatewayRefund(
        gateway_charge_id=charge.id,
        gateway_ref="gw_ref_1",
        status="unknown",
        amount_minor=12_300,
        created_at=NOW,
        updated_at=NOW,
    )
    payment = Payment(
        order_id=order.id,
        status="succeeded",
        amount_minor=12_300,
        gateway_charge_id=charge.id,
        created_at=NOW,
        updated_at=NOW,
    )
    db_session.add_all([gw_refund, payment])
    db_session.flush()

    # attempt_number = 4 rejected
    db_session.add(
        Refund(
            order_id=order.id,
            payment_id=payment.id,
            attempt_number=4,
            status="pending",
            amount_minor=12_300,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()
