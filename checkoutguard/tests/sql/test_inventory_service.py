from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from alembic import command
from app.core.clock import FixedClock
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.models import Order, Product, StockMovement, User
from app.seed.demo_data import seed_demo_data
from app.services.inventory_service import (
    adjust_stock_admin,
    commit_sale,
    get_on_hand_ledger_sum,
    release_stock,
    reserve_stock,
    restore_return,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 13, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("inventory"),
    pytest.mark.flow("checkout"),
]


@pytest.fixture
def inv_db(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'inv.db').as_posix()}"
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


def _create_order(db: Session, user_id: int, order_number: str = "ORD-INV-1") -> Order:
    order = Order(
        order_number=order_number,
        user_id=user_id,
        idempotency_key=f"idem-{order_number}",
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
    db.add(order)
    db.commit()
    return order


def test_reserve_release_sale_return_and_ledger_invariant(inv_db) -> None:
    db, clock = inv_db
    product = db.scalar(select(Product).where(Product.sku == "CG-ELEC-002"))
    user = db.scalar(select(User).where(User.email == "customer@checkoutguard.demo"))
    assert product is not None and user is not None
    order = _create_order(db, user.id)

    # Initial seeded stock is 15
    assert get_on_hand_ledger_sum(db, product.id) == 15

    # Reserve 10
    inv = reserve_stock(db, clock, product_id=product.id, quantity=10, order_id=order.id)
    assert inv.on_hand == 15
    assert inv.reserved == 10
    assert get_on_hand_ledger_sum(db, product.id) == 15

    # Attempting to reserve 6 more fails with INSUFFICIENT_STOCK
    with pytest.raises(AppError) as exc_info:
        reserve_stock(db, clock, product_id=product.id, quantity=6, order_id=order.id)
    assert exc_info.value.code == "INSUFFICIENT_STOCK"
    assert exc_info.value.status_code == 409

    # Release 4 -> reserved=6
    inv = release_stock(db, clock, product_id=product.id, quantity=4, order_id=order.id)
    assert inv.reserved == 6
    assert get_on_hand_ledger_sum(db, product.id) == 15

    # Commit sale of 6 -> on_hand=9, reserved=0
    inv = commit_sale(db, clock, product_id=product.id, quantity=6, order_id=order.id)
    assert inv.on_hand == 9
    assert inv.reserved == 0
    assert get_on_hand_ledger_sum(db, product.id) == 9

    # Restore return of 6 -> on_hand=15
    inv = restore_return(db, clock, product_id=product.id, quantity=6, order_id=order.id)
    assert inv.on_hand == 15
    assert get_on_hand_ledger_sum(db, product.id) == 15

    # Duplicate return for same (order_id, product_id) fails without touching on_hand
    with pytest.raises(AppError) as dup_exc:
        restore_return(db, clock, product_id=product.id, quantity=6, order_id=order.id)
    assert dup_exc.value.code == "DUPLICATE_RETURN"
    assert dup_exc.value.status_code == 409

    # Caller transaction remains healthy and on_hand is still 15
    db.refresh(inv)
    assert inv.on_hand == 15
    assert get_on_hand_ledger_sum(db, product.id) == 15

    # Admin adjustment preserves invariant
    resp = adjust_stock_admin(db, clock, product_id=product.id, quantity_delta=-5, note="Damaged")
    assert resp.on_hand == 10
    assert get_on_hand_ledger_sum(db, product.id) == 10

    reasons = db.scalars(
        select(StockMovement.reason)
        .where(StockMovement.product_id == product.id)
        .order_by(StockMovement.id.asc())
    ).all()
    assert reasons == ["restock", "reserve", "release", "sale", "return", "adjustment"]


def test_quantity_must_be_positive(inv_db) -> None:
    db, clock = inv_db
    product = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
    assert product is not None

    for fn in (reserve_stock, release_stock):
        with pytest.raises(AppError) as exc_info:
            fn(db, clock, product_id=product.id, quantity=0)
        assert exc_info.value.code == "INVALID_QUANTITY"

    for fn in (commit_sale, restore_return):
        with pytest.raises(AppError) as exc_info:
            fn(db, clock, product_id=product.id, quantity=-2, order_id=1)
        assert exc_info.value.code == "INVALID_QUANTITY"
