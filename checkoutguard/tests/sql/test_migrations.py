from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import inspect

from alembic import command
from app.core.db import create_db_engine

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]

EXPECTED_TABLES = {
    "users",
    "sessions",
    "categories",
    "products",
    "inventory",
    "stock_movements",
    "carts",
    "cart_items",
    "coupons",
    "coupon_redemptions",
    "orders",
    "order_items",
    "order_status_history",
    "payments",
    "refunds",
    "idempotency_keys",
    "gateway_charges",
    "gateway_refunds",
}

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_alembic_upgrade_downgrade_round_trip(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'migrations.db').as_posix()}"
    cfg = _alembic_config(db_url)

    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert EXPECTED_TABLES.issubset(tables)
        assert "alembic_version" in tables

        user_cols = {col["name"] for col in inspector.get_columns("users")}
        assert {"failed_login_attempts", "locked_until"}.issubset(user_cols)

        session_cols = {col["name"] for col in inspector.get_columns("sessions")}
        assert {"csrf_token", "last_seen_at"}.issubset(session_cols)

        order_cols = {col["name"] for col in inspector.get_columns("orders")}
        assert {
            "shipping_full_name",
            "shipping_line1",
            "shipping_city",
            "shipping_state",
            "shipping_postal_code",
            "shipping_country",
        }.issubset(order_cols)
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")
    engine = create_db_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.isdisjoint(tables)
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert EXPECTED_TABLES.issubset(tables)
    finally:
        engine.dispose()
