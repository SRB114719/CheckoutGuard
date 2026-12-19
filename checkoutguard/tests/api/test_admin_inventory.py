from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.models import Product
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data
from app.services.inventory_service import get_on_hand_ledger_sum, reserve_stock

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("inventory"),
    pytest.mark.flow("admin"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)


@pytest.fixture
def admin_inv_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'admin_inv.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    clock = FixedClock(START_TIME)
    settings = Settings(environment="test", database_url=db_url)
    app = create_app(settings=settings, clock=clock)
    with app.state.session_factory() as db:
        seed_demo_data(db, clock=clock)

    with TestClient(app) as client:
        yield client, app, clock, settings


def test_admin_adjust_inventory_rbac_csrf_and_bounds(admin_inv_env) -> None:
    client, app, clock, settings = admin_inv_env
    with app.state.session_factory() as db:
        product = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
        assert product is not None
        product_id = product.id

    url = f"/api/v1/admin/inventory/{product_id}/adjust"

    # Unauthenticated -> 401
    assert client.post(url, json={"quantity_delta": 5}).status_code == 401

    # Customer -> 403 FORBIDDEN
    cust = client.post(
        "/api/v1/auth/login",
        json={"email": "customer@checkoutguard.demo", "password": DEFAULT_DEMO_PASSWORD},
    )
    cust_csrf = cust.json()["csrf_token"]
    forbidden = client.post(
        url,
        json={"quantity_delta": 5},
        headers={settings.csrf_header_name: cust_csrf},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"

    # Admin without CSRF -> 403 CSRF_FAILED
    client.cookies.clear()
    admin = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@checkoutguard.demo", "password": DEFAULT_DEMO_PASSWORD},
    )
    admin_csrf = admin.json()["csrf_token"]
    no_csrf = client.post(url, json={"quantity_delta": 5})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # Zero delta -> 422 VALIDATION_ERROR
    zero_res = client.post(
        url,
        json={"quantity_delta": 0},
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert zero_res.status_code == 422

    # Positive adjustment (25 -> 30)
    inc = client.post(
        url,
        json={"quantity_delta": 5, "note": "Cycle count +5"},
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert inc.status_code == 200
    assert inc.json()["on_hand"] == 30
    assert inc.json()["available_quantity"] == 30

    # Reserve 20, then negative adjustment of -11 (30 - 11 = 19 < 20 reserved) -> 409
    with app.state.session_factory() as db:
        reserve_stock(db, clock, product_id=product_id, quantity=20)

    below_reserved = client.post(
        url,
        json={"quantity_delta": -11, "note": "Too low"},
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert below_reserved.status_code == 409
    assert below_reserved.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    # Valid negative adjustment of -5 (30 -> 25, reserved=20, available=5)
    dec = client.post(
        url,
        json={"quantity_delta": -5, "note": "Shrinkage"},
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert dec.status_code == 200
    assert dec.json()["on_hand"] == 25
    assert dec.json()["reserved"] == 20
    assert dec.json()["available_quantity"] == 5

    with app.state.session_factory() as db:
        assert get_on_hand_ledger_sum(db, product_id) == 25

    # Unknown product -> 404
    missing = client.post(
        "/api/v1/admin/inventory/99999/adjust",
        json={"quantity_delta": 1},
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "PRODUCT_NOT_FOUND"
