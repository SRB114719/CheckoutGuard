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

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("catalogue"),
    pytest.mark.flow("admin"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 18, 0, tzinfo=UTC)

DEMO_ADDRESS = {
    "full_name": "Ananya Iyer",
    "line1": "12 Indiranagar 100ft Rd",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560038",
    "country": "IN",
}


@pytest.fixture
def admin_mgmt_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'admin_mgmt.db').as_posix()}"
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


def _login(client: TestClient, email: str) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": DEFAULT_DEMO_PASSWORD},
    )
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_admin_categories_and_products_patch_semantics_and_rbac(admin_mgmt_env) -> None:
    client, app, _, settings = admin_mgmt_env

    # Unauthenticated -> 401
    assert client.get("/api/v1/admin/products").status_code == 401

    # Customer -> 403 FORBIDDEN
    cust_csrf = _login(client, "customer@checkoutguard.demo")
    assert client.get("/api/v1/admin/products").status_code == 403
    assert (
        client.post(
            "/api/v1/admin/categories",
            json={"name": "Monitors", "slug": "monitors"},
            headers={settings.csrf_header_name: cust_csrf},
        ).status_code
        == 403
    )

    client.cookies.clear()
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    headers = {settings.csrf_header_name: admin_csrf}

    # Admin sees inactive categories and products
    cats = client.get("/api/v1/admin/categories")
    assert cats.status_code == 200
    assert "archived-gear" in {c["slug"] for c in cats.json()}

    prods = client.get("/api/v1/admin/products")
    assert prods.status_code == 200
    assert prods.json()["total"] == 5

    # Missing CSRF -> 403 CSRF_FAILED
    assert (
        client.post(
            "/api/v1/admin/categories", json={"name": "Monitors", "slug": "monitors"}
        ).json()["error"]["code"]
        == "CSRF_FAILED"
    )

    # Create category + duplicate conflict
    cat_res = client.post(
        "/api/v1/admin/categories",
        json={"name": "Monitors", "slug": "MONITORS"},
        headers=headers,
    )
    assert cat_res.status_code == 201
    assert cat_res.json()["slug"] == "monitors"

    dup_cat = client.post(
        "/api/v1/admin/categories",
        json={"name": "Monitors", "slug": "monitors"},
        headers=headers,
    )
    assert dup_cat.status_code == 409
    assert dup_cat.json()["error"]["code"] == "CATEGORY_CONFLICT"

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    # Guardrail 1: omitted fields untouched, explicit description=None clears to "",
    # explicit price_minor=None rejected with 422
    null_price = client.patch(
        f"/api/v1/admin/products/{cable_id}",
        json={"price_minor": None},
        headers=headers,
    )
    assert null_price.status_code == 422

    patched = client.patch(
        f"/api/v1/admin/products/{cable_id}",
        json={"price_minor": 89_900, "description": None},
        headers=headers,
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Braided USB-C Cable (2m)"
    assert patched.json()["price_minor"] == 89_900
    assert patched.json()["description"] == ""

    # Deactivate product -> hidden from public /products, visible in /admin/products
    deact = client.patch(
        f"/api/v1/admin/products/{cable_id}",
        json={"is_active": False},
        headers=headers,
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    public_skus = {p["sku"] for p in client.get("/api/v1/products").json()["items"]}
    assert "CG-ACC-001" not in public_skus


def test_admin_coupons_tz_guardrail_orders_filter_and_ledger(admin_mgmt_env) -> None:
    client, app, _, settings = admin_mgmt_env
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    admin_headers = {settings.csrf_header_name: admin_csrf}

    # Guardrail 2: timezone-naive starts_at rejected with 422
    naive = client.post(
        "/api/v1/admin/coupons",
        json={
            "code": "NAIVE",
            "discount_type": "percent_bp",
            "discount_value": 1_000,
            "starts_at": "2026-12-18T10:00:00",
        },
        headers=admin_headers,
    )
    assert naive.status_code == 422

    # percent_bp > 10000 rejected with 422
    bad_bp = client.post(
        "/api/v1/admin/coupons",
        json={
            "code": "OVER100",
            "discount_type": "percent_bp",
            "discount_value": 10_001,
        },
        headers=admin_headers,
    )
    assert bad_bp.status_code == 422

    # Aware IST timestamp (+05:30) converted to UTC and persisted
    created = client.post(
        "/api/v1/admin/coupons",
        json={
            "code": "  festive20  ",
            "discount_type": "percent_bp",
            "discount_value": 2_000,
            "min_order_minor": 100_000,
            "max_uses": 5,
            "max_uses_per_user": 2,
            "starts_at": "2026-12-18T22:30:00+05:30",
            "ends_at": "2026-12-20T22:30:00+05:30",
        },
        headers=admin_headers,
    )
    assert created.status_code == 201
    coupon_body = created.json()
    coupon_id = coupon_body["id"]
    assert coupon_body["code"] == "FESTIVE20"
    assert coupon_body["starts_at"].startswith("2026-12-18T17:00:00")

    # Duplicate code -> 409 COUPON_CONFLICT
    dup = client.post(
        "/api/v1/admin/coupons",
        json={"code": "FESTIVE20", "discount_type": "fixed_minor", "discount_value": 5_000},
        headers=admin_headers,
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "COUPON_CONFLICT"

    # Guardrail 1 on PATCH coupon: explicit null clears max_uses_per_user, omitted max_uses kept;
    # explicit is_active=None rejected with 422
    assert (
        client.patch(
            f"/api/v1/admin/coupons/{coupon_id}",
            json={"is_active": None},
            headers=admin_headers,
        ).status_code
        == 422
    )
    patched = client.patch(
        f"/api/v1/admin/coupons/{coupon_id}",
        json={"max_uses_per_user": None},
        headers=admin_headers,
    )
    assert patched.status_code == 200
    assert patched.json()["max_uses"] == 5
    assert patched.json()["max_uses_per_user"] is None

    # Customer places an order using FESTIVE20
    with app.state.session_factory() as db:
        kbd = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
        assert kbd is not None
        kbd_id = kbd.id

    client.cookies.clear()
    cust_csrf = _login(client, "customer@checkoutguard.demo")
    cust_headers = {settings.csrf_header_name: cust_csrf}
    client.post(
        "/api/v1/cart/items",
        json={"product_id": kbd_id, "quantity": 1},
        headers=cust_headers,
    )
    co = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": DEMO_ADDRESS,
            "coupon_code": "FESTIVE20",
            "payment_token": "tok_visa",
        },
        headers={**cust_headers, "Idempotency-Key": "idem-m210-1"},
    )
    assert co.status_code == 201
    order_id = co.json()["id"]

    # Switch back to admin to inspect coupons, orders filter, and inventory ledger
    client.cookies.clear()
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    admin_headers = {settings.csrf_header_name: admin_csrf}

    listed_coupons = client.get("/api/v1/admin/coupons")
    assert listed_coupons.status_code == 200
    assert listed_coupons.json()["total"] == 3  # 2 seeded + FESTIVE20

    # Guardrail 3: invalid status query parameter -> 422
    bad_status = client.get("/api/v1/admin/orders", params={"status": "not_a_status"})
    assert bad_status.status_code == 422

    paid_orders = client.get("/api/v1/admin/orders", params={"status": "paid"})
    assert paid_orders.status_code == 200
    assert paid_orders.json()["total"] == 1
    assert paid_orders.json()["items"][0]["id"] == order_id

    admin_order_detail = client.get(f"/api/v1/admin/orders/{order_id}")
    assert admin_order_detail.status_code == 200
    assert admin_order_detail.json()["id"] == order_id

    ledger = client.get(f"/api/v1/admin/inventory/{kbd_id}/ledger")
    assert ledger.status_code == 200
    lbody = ledger.json()
    assert lbody["inventory"]["on_hand"] == 24
    assert lbody["on_hand_ledger_sum"] == 24
    assert [m["reason"] for m in lbody["movements"]] == ["restock", "reserve", "sale"]
