from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from alembic import command
from app.core.clock import FixedClock
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.models import Coupon, Order, User
from app.seed.demo_data import seed_demo_data
from app.services.coupon_service import (
    calculate_discount_minor,
    consume_coupon,
    release_coupon,
    reserve_coupon,
    validate_coupon,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("coupons"),
    pytest.mark.flow("checkout"),
]


@pytest.fixture
def coupon_db(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'coupons.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    clock = FixedClock(NOW)
    with session_factory() as db:
        seed_demo_data(db, clock=clock)
        yield db, clock
    engine.dispose()


def _create_order(db: Session, user_id: int, order_number: str) -> Order:
    order = Order(
        order_number=order_number,
        user_id=user_id,
        idempotency_key=f"idem-{order_number}",
        status="pending_payment",
        currency="INR",
        subtotal_minor=50_000,
        discount_minor=0,
        tax_minor=9_000,
        shipping_minor=0,
        total_minor=59_000,
        created_at=NOW,
        updated_at=NOW,
    )
    db.add(order)
    db.commit()
    return order


def test_calculate_discount_percent_fixed_and_bounds() -> None:
    # 12.5% of 1005 paise = 125.625 -> 126 paise (ROUND_HALF_UP)
    pct = Coupon(
        code="PCT",
        discount_type="percent_bp",
        discount_value=1_250,
        max_discount_minor=None,
    )
    assert calculate_discount_minor(pct, 1_005) == 126

    # Capped by max_discount_minor
    pct.max_discount_minor = 100
    assert calculate_discount_minor(pct, 1_005) == 100

    # Invalid percent_bp > 10000 rejected
    bad_pct = Coupon(code="BAD", discount_type="percent_bp", discount_value=10_001)
    with pytest.raises(AppError) as exc_info:
        calculate_discount_minor(bad_pct, 10_000)
    assert exc_info.value.code == "INVALID_COUPON_CONFIG"

    # Fixed discount clamped to subtotal_minor
    fixed = Coupon(code="FIX", discount_type="fixed_minor", discount_value=50_000)
    assert calculate_discount_minor(fixed, 20_000) == 20_000


def test_coupon_time_window_min_order_and_limits(coupon_db) -> None:
    db, clock = coupon_db
    customer = db.scalar(select(User).where(User.email == "customer@checkoutguard.demo"))
    admin = db.scalar(select(User).where(User.email == "admin@checkoutguard.demo"))
    assert customer is not None and admin is not None

    coupon = Coupon(
        code="FLASH20",
        discount_type="percent_bp",
        discount_value=2_000,
        min_order_minor=30_000,
        max_uses=2,
        max_uses_per_user=1,
        starts_at=NOW + timedelta(hours=1),
        ends_at=NOW + timedelta(hours=3),
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )
    db.add(coupon)
    db.commit()

    # Before starts_at
    with pytest.raises(AppError) as exc:
        validate_coupon(db, clock, code="flash20", user_id=customer.id, subtotal_minor=50_000)
    assert exc.value.code == "COUPON_NOT_STARTED"

    # Inside window, below min_order_minor
    clock.advance(timedelta(hours=1))
    with pytest.raises(AppError) as exc:
        validate_coupon(db, clock, code="FLASH20", user_id=customer.id, subtotal_minor=29_999)
    assert exc.value.code == "COUPON_MIN_ORDER_NOT_MET"

    # Reserve for customer on order 1 -> used_count=1
    ord1 = _create_order(db, customer.id, "ORD-C1")
    red1 = reserve_coupon(
        db, clock, code="FLASH20", user_id=customer.id, order_id=ord1.id, subtotal_minor=50_000
    )
    assert red1.status == "reserved"
    assert red1.discount_minor == 10_000
    db.refresh(coupon)
    assert coupon.used_count == 1

    # Same user hits max_uses_per_user=1
    ord2 = _create_order(db, customer.id, "ORD-C2")
    with pytest.raises(AppError) as exc:
        reserve_coupon(
            db, clock, code="FLASH20", user_id=customer.id, order_id=ord2.id, subtotal_minor=50_000
        )
    assert exc.value.code == "COUPON_USER_LIMIT_REACHED"

    # Consume order 1; double-consume is a safe no-op
    consumed = consume_coupon(db, clock, order_id=ord1.id)
    assert consumed is not None and consumed.status == "consumed"
    assert consume_coupon(db, clock, order_id=ord1.id) is None

    # Release on a reserved order decrements used_count once; double-release never double-decrements
    ord3 = _create_order(db, admin.id, "ORD-C3")
    reserve_coupon(
        db, clock, code="FLASH20", user_id=admin.id, order_id=ord3.id, subtotal_minor=50_000
    )
    db.refresh(coupon)
    assert coupon.used_count == 2

    released = release_coupon(db, clock, order_id=ord3.id)
    assert released is not None and released.status == "released"
    db.refresh(coupon)
    assert coupon.used_count == 1

    # Second release returns None and keeps used_count == 1
    assert release_coupon(db, clock, order_id=ord3.id) is None
    db.refresh(coupon)
    assert coupon.used_count == 1

    # Past ends_at -> expired
    clock.advance(timedelta(hours=2))
    with pytest.raises(AppError) as exc:
        validate_coupon(db, clock, code="FLASH20", user_id=admin.id, subtotal_minor=50_000)
    assert exc.value.code == "COUPON_EXPIRED"
