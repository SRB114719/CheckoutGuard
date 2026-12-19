from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import func, select

from alembic import command
from app.core.clock import FixedClock
from app.core.db import create_db_engine, create_session_factory
from app.core.security import verify_password
from app.models import Category, Coupon, Inventory, Product, StockMovement, User
from app.seed.demo_data import DEMO_CATEGORIES, DEMO_COUPONS, DEMO_PRODUCTS, seed_demo_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("catalogue"),
    pytest.mark.flow("foundation"),
]


def test_seed_demo_data_is_idempotent_and_records_restock_ledger(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'seed.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    clock = FixedClock(NOW)
    try:
        with session_factory() as db:
            seed_demo_data(db, clock=clock, demo_password="CustomDemoPassword123!")
            seed_demo_data(db, clock=clock, demo_password="CustomDemoPassword123!")

            assert db.scalar(select(func.count(User.id))) == 2
            assert db.scalar(select(func.count(Category.id))) == len(DEMO_CATEGORIES)
            assert db.scalar(select(func.count(Product.id))) == len(DEMO_PRODUCTS)
            assert db.scalar(select(func.count(Inventory.id))) == len(DEMO_PRODUCTS)
            assert db.scalar(select(func.count(StockMovement.id))) == len(DEMO_PRODUCTS)
            assert db.scalar(select(func.count(Coupon.id))) == len(DEMO_COUPONS)

            admin = db.scalar(select(User).where(User.email == "admin@checkoutguard.demo"))
            assert admin is not None
            assert admin.role == "admin"
            assert verify_password("CustomDemoPassword123!", admin.password_hash)

            for prod_spec in DEMO_PRODUCTS:
                product = db.scalar(select(Product).where(Product.sku == prod_spec.sku))
                assert product is not None
                inv = db.scalar(select(Inventory).where(Inventory.product_id == product.id))
                assert inv is not None
                assert inv.on_hand == prod_spec.initial_stock
                assert inv.reserved == 0
                mv = db.scalar(select(StockMovement).where(StockMovement.product_id == product.id))
                assert mv is not None
                assert mv.reason == "restock"
                assert mv.quantity_delta == prod_spec.initial_stock
    finally:
        engine.dispose()
