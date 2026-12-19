from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.models import Coupon, Inventory, Product
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("cart"),
    pytest.mark.flow("cart"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


@pytest.fixture
def cart_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'cart.db').as_posix()}"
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


def _login_customer(client: TestClient) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "customer@checkoutguard.demo", "password": DEFAULT_DEMO_PASSWORD},
    )
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_cart_auth_csrf_crud_and_live_pricing(cart_env) -> None:
    client, app, _, settings = cart_env

    # Unauthenticated -> 401
    assert client.get("/api/v1/cart").status_code == 401

    csrf = _login_customer(client)
    headers = {settings.csrf_header_name: csrf}

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    # Missing CSRF on unsafe method -> 403
    no_csrf = client.post("/api/v1/cart/items", json={"product_id": cable_id, "quantity": 2})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # PATCH/DELETE before item exists -> 404 CART_ITEM_NOT_FOUND
    missing_patch = client.patch(
        f"/api/v1/cart/items/{cable_id}",
        json={"quantity": 1},
        headers=headers,
    )
    assert missing_patch.status_code == 404
    assert missing_patch.json()["error"]["code"] == "CART_ITEM_NOT_FOUND"

    missing_del = client.delete(f"/api/v1/cart/items/{cable_id}", headers=headers)
    assert missing_del.status_code == 404
    assert missing_del.json()["error"]["code"] == "CART_ITEM_NOT_FOUND"

    # Add item (price 79_900 paise * 2 = 159_800)
    added = client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 2},
        headers=headers,
    )
    assert added.status_code == 200
    body = added.json()
    assert body["item_count"] == 2
    assert body["subtotal_minor"] == 159_800

    # Increment existing item (+3 -> 5)
    inc = client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 3},
        headers=headers,
    )
    assert inc.status_code == 200
    assert inc.json()["item_count"] == 5

    # Change product price in DB; cart always reflects live price (no cached price)
    with app.state.session_factory() as db:
        prod = db.get(Product, cable_id)
        assert prod is not None
        prod.price_minor = 85_000
        db.commit()

    refreshed = client.get("/api/v1/cart")
    assert refreshed.status_code == 200
    assert refreshed.json()["items"][0]["unit_price_minor"] == 85_000
    assert refreshed.json()["subtotal_minor"] == 425_000

    # Update quantity to 4
    updated = client.patch(
        f"/api/v1/cart/items/{cable_id}",
        json={"quantity": 4},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["subtotal_minor"] == 340_000

    # Remove single item
    removed = client.delete(f"/api/v1/cart/items/{cable_id}", headers=headers)
    assert removed.status_code == 200
    assert removed.json()["items"] == []

    # Add again and clear cart
    client.post("/api/v1/cart/items", json={"product_id": cable_id, "quantity": 1}, headers=headers)
    cleared = client.delete("/api/v1/cart", headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["item_count"] == 0


def test_cart_quantity_bounds_stock_and_coupon_preview(cart_env) -> None:
    client, app, _, settings = cart_env
    csrf = _login_customer(client)
    headers = {settings.csrf_header_name: csrf}

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id
        inv = db.scalar(select(Inventory).where(Inventory.product_id == cable_id))
        assert inv is not None
        inv.on_hand = 120
        db.add(
            Coupon(
                code="WELCOME15",
                discount_type="percent_bp",
                discount_value=1_500,
                min_order_minor=100_000,
                max_discount_minor=25_000,
                starts_at=START_TIME - timedelta(hours=1),
                ends_at=START_TIME + timedelta(days=2),
                is_active=True,
                created_at=START_TIME,
                updated_at=START_TIME,
            )
        )
        db.commit()

    # Quantity 0 and 100 rejected by validation
    assert (
        client.post(
            "/api/v1/cart/items", json={"product_id": cable_id, "quantity": 0}, headers=headers
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/cart/items", json={"product_id": cable_id, "quantity": 100}, headers=headers
        ).status_code
        == 422
    )

    # Add 60 then try +40 (= 100 > 99) -> 422 CART_QUANTITY_LIMIT
    assert (
        client.post(
            "/api/v1/cart/items", json={"product_id": cable_id, "quantity": 60}, headers=headers
        ).status_code
        == 200
    )
    over_99 = client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 40},
        headers=headers,
    )
    assert over_99.status_code == 422
    assert over_99.json()["error"]["code"] == "CART_QUANTITY_LIMIT"

    # Coupon preview applies 15% capped at 25_000 on subtotal (60 * 79_900 = 4_794_000)
    preview = client.post(
        "/api/v1/cart/coupon/preview",
        json={"code": "  welcome15 "},
        headers=headers,
    )
    assert preview.status_code == 200
    pbody = preview.json()
    assert pbody["code"] == "WELCOME15"
    assert pbody["discount_minor"] == 25_000
    assert pbody["discounted_subtotal_minor"] == 4_794_000 - 25_000

    # Insufficient stock rejected when requesting more than available
    with app.state.session_factory() as db:
        headset = db.scalar(select(Product).where(Product.sku == "CG-ELEC-002"))
        assert headset is not None
        headset_id = headset.id

    too_many = client.post(
        "/api/v1/cart/items",
        json={"product_id": headset_id, "quantity": 20},
        headers=headers,
    )
    assert too_many.status_code == 409
    assert too_many.json()["error"]["code"] == "INSUFFICIENT_STOCK"
