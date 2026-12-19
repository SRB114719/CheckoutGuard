from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.models import (
    Cart,
    Coupon,
    CouponRedemption,
    GatewayCharge,
    Inventory,
    Order,
    Payment,
    Product,
)
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data
from app.services.inventory_service import get_on_hand_ledger_sum

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("orders"),
    pytest.mark.flow("checkout"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 13, 0, tzinfo=UTC)

DEMO_ADDRESS = {
    "full_name": "Priya Sharma",
    "line1": "42 MG Road",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560001",
    "country": "in",
}


@pytest.fixture
def checkout_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'checkout.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    clock = FixedClock(START_TIME)
    settings = Settings(environment="test", database_url=db_url)
    app = create_app(settings=settings, clock=clock)
    with app.state.session_factory() as db:
        seed_demo_data(db, clock=clock)
        db.add_all(
            [
                Coupon(
                    code="SAVE10",
                    discount_type="percent_bp",
                    discount_value=1_000,
                    min_order_minor=50_000,
                    max_uses=5,
                    max_uses_per_user=2,
                    starts_at=START_TIME - timedelta(hours=1),
                    ends_at=START_TIME + timedelta(days=2),
                    is_active=True,
                    created_at=START_TIME,
                    updated_at=START_TIME,
                ),
                Coupon(
                    code="FREE100",
                    discount_type="percent_bp",
                    discount_value=10_000,
                    min_order_minor=0,
                    max_uses=5,
                    is_active=True,
                    created_at=START_TIME,
                    updated_at=START_TIME,
                ),
            ]
        )
        db.commit()

    with TestClient(app) as client:
        yield client, app, clock, settings


def _login(client: TestClient, email: str) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": DEFAULT_DEMO_PASSWORD},
    )
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_checkout_happy_path_idempotency_and_user_isolation(checkout_env) -> None:
    client, app, _, settings = checkout_env

    # Unauthenticated -> 401
    assert (
        client.post("/api/v1/checkout", json={"shipping_address": DEMO_ADDRESS}).status_code == 401
    )

    csrf = _login(client, "customer@checkoutguard.demo")
    csrf_headers = {settings.csrf_header_name: csrf}

    # Missing CSRF -> 403
    no_csrf = client.post("/api/v1/checkout", json={"shipping_address": DEMO_ADDRESS})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # Missing Idempotency-Key -> 400
    no_idem = client.post(
        "/api/v1/checkout",
        json={"shipping_address": DEMO_ADDRESS},
        headers=csrf_headers,
    )
    assert no_idem.status_code == 400
    assert no_idem.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

    # Empty cart -> 400
    empty = client.post(
        "/api/v1/checkout",
        json={"shipping_address": DEMO_ADDRESS},
        headers={**csrf_headers, "Idempotency-Key": "idem-empty"},
    )
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "EMPTY_CART"

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    # Add 2 cables (2 * 79_900 = 159_800 >= 100_000 threshold -> free shipping)
    assert (
        client.post(
            "/api/v1/cart/items",
            json={"product_id": cable_id, "quantity": 2},
            headers=csrf_headers,
        ).status_code
        == 200
    )

    req_body = {
        "shipping_address": DEMO_ADDRESS,
        "coupon_code": "save10",
        "payment_token": "tok_visa",
    }
    headers = {**csrf_headers, "Idempotency-Key": "idem-happy-1"}
    res = client.post("/api/v1/checkout", json=req_body, headers=headers)
    assert res.status_code == 201
    order_body = res.json()
    assert order_body["status"] == "paid"
    assert order_body["subtotal_minor"] == 159_800
    assert order_body["discount_minor"] == 15_980
    assert order_body["shipping_minor"] == 0
    assert order_body["payment"]["status"] == "succeeded"
    assert order_body["shipping_address"]["country"] == "IN"
    assert [h["to_status"] for h in order_body["status_history"]] == ["pending_payment", "paid"]

    # Exact idempotent replay returns identical stored 201 response without re-charging
    replay = client.post("/api/v1/checkout", json=req_body, headers=headers)
    assert replay.status_code == 201
    assert replay.json() == order_body

    # Reusing Idempotency-Key with different payload returns 409 IDEMPOTENCY_KEY_CONFLICT
    conflict = client.post(
        "/api/v1/checkout",
        json={**req_body, "payment_token": "tok_other"},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == cable_id))
        assert inv is not None
        assert inv.on_hand == 58
        assert inv.reserved == 0
        assert get_on_hand_ledger_sum(db, cable_id) == 58
        redemption = db.scalar(
            select(CouponRedemption).where(CouponRedemption.order_id == order_body["id"])
        )
        assert redemption is not None and redemption.status == "consumed"
        assert db.scalar(select(func.count(GatewayCharge.id))) == 1

    # Order list & detail visible to owner, 404 to another user
    listed = client.get("/api/v1/orders")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    detail = client.get(f"/api/v1/orders/{order_body['id']}")
    assert detail.status_code == 200

    client.cookies.clear()
    _login(client, "admin@checkoutguard.demo")
    other_user_get = client.get(f"/api/v1/orders/{order_body['id']}")
    assert other_user_get.status_code == 404
    assert other_user_get.json()["error"]["code"] == "ORDER_NOT_FOUND"


def test_checkout_declined_releases_stock_and_coupon_and_keeps_cart_active(checkout_env) -> None:
    client, app, _, settings = checkout_env
    csrf = _login(client, "customer@checkoutguard.demo")
    csrf_headers = {settings.csrf_header_name: csrf}

    with app.state.session_factory() as db:
        headset = db.scalar(select(Product).where(Product.sku == "CG-ELEC-002"))
        assert headset is not None
        headset_id = headset.id

    client.post(
        "/api/v1/cart/items",
        json={"product_id": headset_id, "quantity": 1},
        headers=csrf_headers,
    )

    decline_body = {
        "shipping_address": DEMO_ADDRESS,
        "coupon_code": "SAVE10",
        "payment_token": "tok_decline",
    }
    res = client.post(
        "/api/v1/checkout",
        json=decline_body,
        headers={**csrf_headers, "Idempotency-Key": "idem-decline-1"},
    )
    assert res.status_code == 402
    assert res.json()["error"]["code"] == "PAYMENT_FAILED"
    failed_order_id = res.json()["error"]["details"]["order_id"]

    # Replay returns stored 402 without creating another order
    replay = client.post(
        "/api/v1/checkout",
        json=decline_body,
        headers={**csrf_headers, "Idempotency-Key": "idem-decline-1"},
    )
    assert replay.status_code == 402
    assert replay.json() == res.json()

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == headset_id))
        coupon = db.scalar(select(Coupon).where(Coupon.code == "SAVE10"))
        order = db.get(Order, failed_order_id)
        cart = db.scalar(select(Cart).where(Cart.status == "active"))
        assert inv is not None and inv.on_hand == 15 and inv.reserved == 0
        assert coupon is not None and coupon.used_count == 0
        assert order is not None and order.status == "payment_failed"
        assert cart is not None

    # Customer can immediately retry with a new Idempotency-Key and valid card
    retry_ok = client.post(
        "/api/v1/checkout",
        json={**decline_body, "payment_token": "tok_visa"},
        headers={**csrf_headers, "Idempotency-Key": "idem-retry-ok"},
    )
    assert retry_ok.status_code == 201
    assert retry_ok.json()["status"] == "paid"


def test_checkout_timeout_and_idempotent_retry_after_gateway_settlement(checkout_env) -> None:
    client, app, clock, settings = checkout_env
    csrf = _login(client, "customer@checkoutguard.demo")
    csrf_headers = {settings.csrf_header_name: csrf}

    with app.state.session_factory() as db:
        stand = db.scalar(select(Product).where(Product.sku == "CG-OFF-001"))
        assert stand is not None
        stand_id = stand.id

    client.post(
        "/api/v1/cart/items",
        json={"product_id": stand_id, "quantity": 2},
        headers=csrf_headers,
    )

    timeout_body = {
        "shipping_address": DEMO_ADDRESS,
        "coupon_code": "SAVE10",
        "payment_token": "tok_timeout",
    }
    headers = {**csrf_headers, "Idempotency-Key": "idem-timeout-1"}
    timed_out = client.post("/api/v1/checkout", json=timeout_body, headers=headers)
    assert timed_out.status_code == 504
    assert timed_out.json()["error"]["code"] == "GATEWAY_TIMEOUT"
    gateway_ref = timed_out.json()["error"]["details"]["gateway_ref"]

    # Order stays pending_payment, payment is unknown, stock remains reserved
    with app.state.session_factory() as db:
        order = db.scalar(select(Order).where(Order.idempotency_key == "idem-timeout-1"))
        assert order is not None and order.status == "pending_payment"
        payment = db.scalar(select(Payment).where(Payment.order_id == order.id))
        assert payment is not None and payment.status == "unknown"
        inv = db.scalar(select(Inventory).where(Inventory.product_id == stand_id))
        assert inv is not None and inv.reserved == 2

        # Gateway settles the pending charge out-of-band
        app.state.gateway.settle_pending_charge(db, clock, gateway_ref=gateway_ref, succeed=True)

    # Retrying exact same request (even with tok_timeout!) sees settled charge and completes Tx 2
    settled = client.post("/api/v1/checkout", json=timeout_body, headers=headers)
    assert settled.status_code == 201
    assert settled.json()["status"] == "paid"

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == stand_id))
        assert inv is not None and inv.on_hand == 28 and inv.reserved == 0


def test_zero_total_checkout_skips_payment_and_gateway_in_tx1(checkout_env) -> None:
    client, app, _, settings = checkout_env
    csrf = _login(client, "customer@checkoutguard.demo")
    csrf_headers = {settings.csrf_header_name: csrf}

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 1},
        headers=csrf_headers,
    )

    res = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": DEMO_ADDRESS,
            "coupon_code": "FREE100",
            "payment_token": "tok_decline",
        },
        headers={**csrf_headers, "Idempotency-Key": "idem-zero-1"},
    )
    assert res.status_code == 201
    body = res.json()
    assert body["total_minor"] == 0
    assert body["status"] == "paid"
    assert body["payment"] is None

    with app.state.session_factory() as db:
        assert db.scalar(select(func.count(Payment.id))) == 0
        assert db.scalar(select(func.count(GatewayCharge.id))) == 0
        inv = db.scalar(select(Inventory).where(Inventory.product_id == cable_id))
        assert inv is not None and inv.on_hand == 59 and inv.reserved == 0
