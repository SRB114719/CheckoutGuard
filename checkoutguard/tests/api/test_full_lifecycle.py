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
from app.models import CouponRedemption, IdempotencyKey
from app.models.identity import Session as AuthSession
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, DEMO_PRODUCTS, seed_demo_data

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("orders"),
    pytest.mark.flow("checkout"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)

ADDRESS = {
    "full_name": "Vikram Rao",
    "line1": "221B Koramangala 4th Block",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560034",
    "country": "IN",
}


def _assert_error_envelope(response, expected_status: int, expected_code: str) -> dict:
    assert response.status_code == expected_status
    body = response.json()
    assert set(body.keys()) == {"error"}
    assert set(body["error"].keys()) == {"code", "message", "details"}
    assert body["error"]["code"] == expected_code
    return body


@pytest.fixture
def lifecycle_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'lifecycle.db').as_posix()}"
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


def test_full_backend_lifecycle_and_global_invariants(lifecycle_env) -> None:
    client, app, clock, settings = lifecycle_env

    # Consistent error envelopes on unauthenticated, unknown route, wrong method, and validation
    _assert_error_envelope(client.get("/api/v1/does-not-exist"), 404, "NOT_FOUND")
    _assert_error_envelope(client.delete("/api/v1/health"), 405, "METHOD_NOT_ALLOWED")
    _assert_error_envelope(client.get("/api/v1/orders"), 401, "UNAUTHENTICATED")

    # Browse public catalogue
    products = client.get("/api/v1/products").json()["items"]
    by_sku = {p["sku"]: p for p in products}
    kbd_id = by_sku["CG-ELEC-001"]["id"]
    cable_id = by_sku["CG-ACC-001"]["id"]

    # ---------------- Order 1: Paid checkout -> Admin full-order refund ----------------
    cust_csrf = _login(client, "customer@checkoutguard.demo")
    cust_headers = {settings.csrf_header_name: cust_csrf}

    _assert_error_envelope(
        client.post(
            "/api/v1/cart/items", json={"product_id": kbd_id, "quantity": 0}, headers=cust_headers
        ),
        422,
        "VALIDATION_ERROR",
    )

    assert (
        client.post(
            "/api/v1/cart/items",
            json={"product_id": kbd_id, "quantity": 1},
            headers=cust_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/cart/items",
            json={"product_id": cable_id, "quantity": 2},
            headers=cust_headers,
        ).status_code
        == 200
    )

    preview = client.post(
        "/api/v1/cart/coupon/preview",
        json={"code": "demo10"},
        headers=cust_headers,
    )
    assert preview.status_code == 200
    assert preview.json()["discount_minor"] > 0

    ord1_res = client.post(
        "/api/v1/checkout",
        json={"shipping_address": ADDRESS, "coupon_code": "DEMO10", "payment_token": "tok_visa"},
        headers={**cust_headers, "Idempotency-Key": "e2e-ord-1"},
    )
    assert ord1_res.status_code == 201
    ord1_id = ord1_res.json()["id"]

    # --- Order 2: Timed-out checkout -> Customer cancel (frees FLAT500) ---
    client.post(
        "/api/v1/cart/items",
        json={"product_id": kbd_id, "quantity": 1},
        headers=cust_headers,
    )
    ord2_timeout = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": ADDRESS,
            "coupon_code": "FLAT500",
            "payment_token": "tok_timeout",
        },
        headers={**cust_headers, "Idempotency-Key": "e2e-ord-2"},
    )
    err2 = _assert_error_envelope(ord2_timeout, 504, "GATEWAY_TIMEOUT")
    ord2_id = int(err2["error"]["details"]["gateway_ref"].removeprefix("chg_ord_"))

    cancelled2 = client.post(
        f"/api/v1/orders/{ord2_id}/cancel",
        json={"reason": "Gateway hung"},
        headers=cust_headers,
    )
    assert cancelled2.status_code == 200
    assert cancelled2.json()["status"] == "cancelled"
    assert cancelled2.json()["payment"]["status"] == "voided"

    # --- Order 3: Re-use FLAT500 -> Timeout -> Reconcile paid -> Timeout refund -> Reconcile ---
    ord3_timeout = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": ADDRESS,
            "coupon_code": "FLAT500",
            "payment_token": "tok_timeout",
        },
        headers={**cust_headers, "Idempotency-Key": "e2e-ord-3"},
    )
    err3 = _assert_error_envelope(ord3_timeout, 504, "GATEWAY_TIMEOUT")
    ord3_chg_ref = err3["error"]["details"]["gateway_ref"]
    ord3_id = int(ord3_chg_ref.removeprefix("chg_ord_"))

    # Switch to admin for refunds, reconciliation, and global ledger audit
    client.cookies.clear()
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    admin_headers = {settings.csrf_header_name: admin_csrf}

    # Refund Order 1 directly
    ref1 = client.post(
        f"/api/v1/admin/orders/{ord1_id}/refund",
        json={"reason": "Customer return"},
        headers={**admin_headers, "Idempotency-Key": "e2e-ref-1"},
    )
    assert ref1.status_code == 200
    assert ref1.json()["status"] == "refunded"

    # Settle Order 3 charge out-of-band, reconcile to paid, then timeout & reconcile refund
    with app.state.session_factory() as db:
        app.state.gateway.settle_pending_charge(db, clock, gateway_ref=ord3_chg_ref, succeed=True)

    rec3_paid = client.post(f"/api/v1/admin/orders/{ord3_id}/reconcile", headers=admin_headers)
    assert rec3_paid.status_code == 200
    assert rec3_paid.json()["action_taken"] == "settled_paid"

    ref3_timeout = client.post(
        f"/api/v1/admin/orders/{ord3_id}/refund",
        json={"reason": "Order 3 return", "payment_token": "tok_refund_timeout"},
        headers={**admin_headers, "Idempotency-Key": "e2e-ref-3"},
    )
    ref3_err = _assert_error_envelope(ref3_timeout, 504, "GATEWAY_TIMEOUT")
    ref3_gw_ref = ref3_err["error"]["details"]["gateway_ref"]

    with app.state.session_factory() as db:
        app.state.gateway.settle_pending_refund(db, clock, gateway_ref=ref3_gw_ref, succeed=True)

    rec3_ref = client.post(f"/api/v1/admin/orders/{ord3_id}/reconcile", headers=admin_headers)
    assert rec3_ref.status_code == 200
    assert rec3_ref.json()["action_taken"] == "refund_settled_succeeded"
    assert rec3_ref.json()["order"]["status"] == "refunded"

    # ---------------- Global Ledger & Coupon Invariant Audit ----------------
    initial_by_sku = {spec.sku: spec.initial_stock for spec in DEMO_PRODUCTS}
    all_admin_prods = client.get("/api/v1/admin/products").json()["items"]
    assert len(all_admin_prods) == len(DEMO_PRODUCTS)

    for prod in all_admin_prods:
        ledger = client.get(f"/api/v1/admin/inventory/{prod['id']}/ledger").json()
        assert ledger["inventory"]["reserved"] == 0
        assert ledger["inventory"]["on_hand"] == ledger["on_hand_ledger_sum"]
        # Orders 1 & 3 were refunded and Order 2 was cancelled -> stock fully restored
        assert ledger["inventory"]["on_hand"] == initial_by_sku[prod["sku"]]

    coupons = client.get("/api/v1/admin/coupons").json()["items"]
    with app.state.session_factory() as db:
        for c in coupons:
            active_redemptions = db.scalar(
                select(func.count(CouponRedemption.id)).where(
                    CouponRedemption.coupon_id == c["id"],
                    CouponRedemption.status.in_(("reserved", "consumed")),
                )
            )
            assert c["used_count"] == int(active_redemptions or 0)


def test_admin_purge_expired_rbac_csrf_and_unsettled_idempotency_guardrail(lifecycle_env) -> None:
    client, app, clock, settings = lifecycle_env
    purge_url = "/api/v1/admin/maintenance/purge-expired"

    # RBAC & CSRF checks (401 unauthenticated, 403 customer, 403 admin missing CSRF)
    _assert_error_envelope(client.post(purge_url), 401, "UNAUTHENTICATED")

    cust_csrf = _login(client, "customer@checkoutguard.demo")
    cust_headers = {settings.csrf_header_name: cust_csrf}
    _assert_error_envelope(client.post(purge_url, headers=cust_headers), 403, "FORBIDDEN")

    # Create 1 settled checkout idempotency key and 1 unsettled (timed-out) idempotency key
    products = client.get("/api/v1/products").json()["items"]
    cable_id = next(p["id"] for p in products if p["sku"] == "CG-ACC-001")

    client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 1},
        headers=cust_headers,
    )
    ok_co = client.post(
        "/api/v1/checkout",
        json={"shipping_address": ADDRESS, "payment_token": "tok_visa"},
        headers={**cust_headers, "Idempotency-Key": "purge-settled-key"},
    )
    assert ok_co.status_code == 201

    client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 1},
        headers=cust_headers,
    )
    to_co = client.post(
        "/api/v1/checkout",
        json={"shipping_address": ADDRESS, "payment_token": "tok_timeout"},
        headers={**cust_headers, "Idempotency-Key": "purge-unsettled-key"},
    )
    assert to_co.status_code == 504

    # Logout customer (revoked session) and login another customer session that will go idle
    assert client.post("/api/v1/auth/logout", headers=cust_headers).status_code == 204
    _login(client, "customer@checkoutguard.demo")
    client.cookies.clear()

    # Advance clock 25 hours (past 24h idempotency TTL and 30m idle timeout)
    clock.advance(timedelta(hours=25))

    admin_csrf = _login(client, "admin@checkoutguard.demo")
    _assert_error_envelope(client.post(purge_url), 403, "CSRF_FAILED")

    purged = client.post(purge_url, headers={settings.csrf_header_name: admin_csrf})
    assert purged.status_code == 200
    assert purged.json() == {"purged_sessions": 2, "purged_idempotency_keys": 1}

    # Active admin session and unsettled idempotency row are both preserved
    assert client.get("/api/v1/auth/me").status_code == 200
    with app.state.session_factory() as db:
        assert db.scalar(select(func.count(AuthSession.id))) == 1
        remaining_keys = db.scalars(select(IdempotencyKey.key)).all()
        assert remaining_keys == ["purge-unsettled-key"]
