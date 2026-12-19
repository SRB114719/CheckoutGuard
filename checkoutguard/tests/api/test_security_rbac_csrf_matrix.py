"""Dynamic FastAPI security, RBAC, CSRF, horizontal isolation, and lockout matrix."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI

from app.models.enums import UserRole
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD
from tests.factories import (
    login_as,
    make_address_payload,
    make_user,
)
from tests.factories.builders import DEFAULT_FACTORY_PASSWORD

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("security"),
    pytest.mark.flow("auth"),
]

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Explicitly public unsafe endpoints (authentication bootstrap only).
PUBLIC_UNSAFE_ALLOWLIST = frozenset(
    {
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/login"),
    }
)

# Concrete path + syntactically valid sample JSON body for every protected unsafe /api/v1/* route
# so FastAPI reaches authentication, RBAC, and CSRF dependencies without short-circuiting on 422.
PROTECTED_UNSAFE_ROUTE_SAMPLES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/api/v1/auth/logout"): ("/api/v1/auth/logout", None),
    ("POST", "/api/v1/cart/items"): ("/api/v1/cart/items", {"product_id": 1, "quantity": 1}),
    ("PATCH", "/api/v1/cart/items/{product_id}"): (
        "/api/v1/cart/items/1",
        {"quantity": 1},
    ),
    ("DELETE", "/api/v1/cart/items/{product_id}"): ("/api/v1/cart/items/1", None),
    ("DELETE", "/api/v1/cart"): ("/api/v1/cart", None),
    ("POST", "/api/v1/cart/coupon/preview"): (
        "/api/v1/cart/coupon/preview",
        {"code": "DEMO10"},
    ),
    ("POST", "/api/v1/checkout"): (
        "/api/v1/checkout",
        {"shipping_address": make_address_payload(), "payment_token": "tok_visa"},
    ),
    ("POST", "/api/v1/orders/{order_id}/cancel"): (
        "/api/v1/orders/1/cancel",
        {"reason": "matrix"},
    ),
    ("POST", "/api/v1/admin/categories"): (
        "/api/v1/admin/categories",
        {"name": "Matrix Cat", "slug": "matrix-cat"},
    ),
    ("POST", "/api/v1/admin/products"): (
        "/api/v1/admin/products",
        {
            "category_id": 1,
            "sku": "MTX-001",
            "slug": "mtx-001",
            "name": "Matrix Product",
            "price_minor": 10_000,
            "initial_stock": 5,
        },
    ),
    ("PATCH", "/api/v1/admin/products/{product_id}"): (
        "/api/v1/admin/products/1",
        {"price_minor": 12_000},
    ),
    ("POST", "/api/v1/admin/coupons"): (
        "/api/v1/admin/coupons",
        {"code": "MTX10", "discount_type": "fixed_minor", "discount_value": 1_000},
    ),
    ("PATCH", "/api/v1/admin/coupons/{coupon_id}"): (
        "/api/v1/admin/coupons/1",
        {"is_active": True},
    ),
    ("POST", "/api/v1/admin/inventory/{id}/adjust"): (
        "/api/v1/admin/inventory/1/adjust",
        {"quantity_delta": 1},
    ),
    ("POST", "/api/v1/admin/orders/{order_id}/refund"): (
        "/api/v1/admin/orders/1/refund",
        {"reason": "matrix"},
    ),
    ("POST", "/api/v1/admin/orders/{order_id}/reconcile"): (
        "/api/v1/admin/orders/1/reconcile",
        None,
    ),
    ("POST", "/api/v1/admin/maintenance/purge-expired"): (
        "/api/v1/admin/maintenance/purge-expired",
        None,
    ),
}

ADMIN_READ_ROUTE_SAMPLES: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/admin/categories"): "/api/v1/admin/categories",
    ("GET", "/api/v1/admin/products"): "/api/v1/admin/products",
    ("GET", "/api/v1/admin/coupons"): "/api/v1/admin/coupons",
    ("GET", "/api/v1/admin/inventory/{id}/ledger"): "/api/v1/admin/inventory/1/ledger",
    ("GET", "/api/v1/admin/orders"): "/api/v1/admin/orders",
    ("GET", "/api/v1/admin/orders/{order_id}"): "/api/v1/admin/orders/1",
}


def _discover_api_routes(app: FastAPI) -> set[tuple[str, str]]:
    discovered: set[tuple[str, str]] = set()
    for path, methods_map in app.openapi().get("paths", {}).items():
        if not path.startswith("/api/v1"):
            continue
        for method in methods_map:
            upper = method.upper()
            if upper not in {"HEAD", "OPTIONS"}:
                discovered.add((upper, path))
    for entry in app.routes:
        contexts_fn = getattr(entry, "effective_route_contexts", None)
        if callable(contexts_fn):
            for ctx in contexts_fn():
                ctx_path = getattr(ctx, "path", "")
                if ctx_path.startswith("/api/v1"):
                    ctx_methods = getattr(ctx, "methods", None) or getattr(
                        getattr(ctx, "route", None), "methods", None
                    )
                    for method in ctx_methods or ():
                        if method not in {"HEAD", "OPTIONS"}:
                            discovered.add((method.upper(), ctx_path))
    return discovered


def test_dynamic_unsafe_routes_enforce_authentication_and_csrf(seeded_env) -> None:
    client, app, _, settings = seeded_env
    all_api_routes = _discover_api_routes(app)
    discovered_unsafe = {
        (method, path) for method, path in all_api_routes if method in UNSAFE_METHODS
    }

    # Fail loudly if any new unsafe /api/v1/* endpoint was added without matrix coverage.
    assert discovered_unsafe - PUBLIC_UNSAFE_ALLOWLIST == set(PROTECTED_UNSAFE_ROUTE_SAMPLES.keys())

    # 1) Every protected unsafe endpoint rejects unauthenticated callers with 401 UNAUTHENTICATED
    client.cookies.clear()
    for (method, route_pattern), (concrete_path, body) in sorted(
        PROTECTED_UNSAFE_ROUTE_SAMPLES.items()
    ):
        res = client.request(method, concrete_path, json=body)
        assert res.status_code == 401, f"{method} {route_pattern} -> {res.status_code}: {res.text}"
        assert res.json()["error"]["code"] == "UNAUTHENTICATED"

    # 2) Logged in as admin, missing or forged CSRF token is rejected with 403 CSRF_FAILED
    admin_auth = login_as(
        client,
        email="admin@checkoutguard.demo",
        password=DEFAULT_DEMO_PASSWORD,
        csrf_header_name=settings.csrf_header_name,
    )
    for (method, route_pattern), (concrete_path, body) in sorted(
        PROTECTED_UNSAFE_ROUTE_SAMPLES.items()
    ):
        missing_hdr = client.request(method, concrete_path, json=body)
        assert missing_hdr.status_code == 403, f"missing CSRF on {method} {route_pattern}"
        assert missing_hdr.json()["error"]["code"] == "CSRF_FAILED"

        wrong_hdr = client.request(
            method,
            concrete_path,
            json=body,
            headers={settings.csrf_header_name: "forged-token"},
        )
        assert wrong_hdr.status_code == 403, f"forged CSRF header on {method} {route_pattern}"
        assert wrong_hdr.json()["error"]["code"] == "CSRF_FAILED"

    # 3) Double-submit forgery (cookie == header, but != server-side session.csrf_token) -> 403
    client.cookies.set(settings.csrf_cookie_name, "attacker-double-submit")
    forged_both = client.post(
        "/api/v1/cart/items",
        json={"product_id": 1, "quantity": 1},
        headers={settings.csrf_header_name: "attacker-double-submit"},
    )
    assert forged_both.status_code == 403
    assert forged_both.json()["error"]["code"] == "CSRF_FAILED"
    _ = admin_auth


@pytest.mark.flow("admin")
def test_dynamic_admin_routes_reject_authenticated_customer_with_403_forbidden(seeded_env) -> None:
    client, app, _, settings = seeded_env
    all_api_routes = _discover_api_routes(app)
    discovered_admin = {(method, path) for method, path in all_api_routes if "/admin/" in path}

    expected_admin = set(ADMIN_READ_ROUTE_SAMPLES.keys()) | {
        k for k in PROTECTED_UNSAFE_ROUTE_SAMPLES if "/admin/" in k[1]
    }
    assert discovered_admin == expected_admin

    cust_auth = login_as(
        client,
        email="customer@checkoutguard.demo",
        password=DEFAULT_DEMO_PASSWORD,
        csrf_header_name=settings.csrf_header_name,
    )

    for (method, route_pattern), concrete_path in sorted(ADMIN_READ_ROUTE_SAMPLES.items()):
        res = client.request(method, concrete_path)
        assert res.status_code == 403, f"customer allowed on {method} {route_pattern}"
        assert res.json()["error"]["code"] == "FORBIDDEN"

    for (method, route_pattern), (concrete_path, body) in sorted(
        PROTECTED_UNSAFE_ROUTE_SAMPLES.items()
    ):
        if "/admin/" not in route_pattern:
            continue
        res = client.request(
            method,
            concrete_path,
            json=body,
            headers=cust_auth.csrf_headers({"Idempotency-Key": "rbac-check"}),
        )
        assert res.status_code == 403, f"customer allowed on {method} {route_pattern}"
        assert res.json()["error"]["code"] == "FORBIDDEN"


def test_horizontal_order_isolation_and_exact_lockout_boundary(seeded_env) -> None:
    client, app, clock, settings = seeded_env
    with app.state.session_factory() as db:
        buyer_b = make_user(
            db, clock, seq=2, email="buyerb@checkoutguard.demo", role=UserRole.CUSTOMER
        )
        buyer_b_email = buyer_b.email
        db.commit()

    # Buyer A places an order
    buyer_a = login_as(
        client,
        email="customer@checkoutguard.demo",
        password=DEFAULT_DEMO_PASSWORD,
        csrf_header_name=settings.csrf_header_name,
    )
    client.post(
        "/api/v1/cart/items",
        json={"product_id": 1, "quantity": 1},
        headers=buyer_a.csrf_headers(),
    )
    placed = client.post(
        "/api/v1/checkout",
        json={"shipping_address": make_address_payload(), "payment_token": "tok_visa"},
        headers=buyer_a.csrf_headers({"Idempotency-Key": "iso-ord-1"}),
    )
    assert placed.status_code == 201
    order_id = placed.json()["id"]

    # Buyer B cannot view or cancel Buyer A's order via API or Storefront HTML
    buyer_b_auth = login_as(
        client,
        email=buyer_b_email,
        password=DEFAULT_FACTORY_PASSWORD,
        csrf_header_name=settings.csrf_header_name,
    )
    assert client.get(f"/api/v1/orders/{order_id}").status_code == 404
    assert (
        client.post(
            f"/api/v1/orders/{order_id}/cancel",
            json={"reason": "hijack"},
            headers=buyer_b_auth.csrf_headers({"Idempotency-Key": "hijack-1"}),
        ).status_code
        == 404
    )
    assert client.get(f"/orders/{order_id}").status_code == 404
    assert client.get("/api/v1/orders").json()["total"] == 0

    # Lockout boundary: 4 failures do NOT lock; valid login on 5th try resets counter
    client.cookies.clear()
    for _ in range(4):
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": buyer_b_email, "password": "WrongPassword!"},
        )
        assert bad.status_code == 401
    ok_on_fifth = client.post(
        "/api/v1/auth/login",
        json={"email": buyer_b_email, "password": DEFAULT_FACTORY_PASSWORD},
    )
    assert ok_on_fifth.status_code == 200

    # Now 5 consecutive failures lock for exact 15m00s
    client.cookies.clear()
    for _ in range(5):
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": buyer_b_email, "password": "WrongPassword!"},
            ).status_code
            == 401
        )

    clock.advance(timedelta(minutes=14, seconds=59))
    still_locked = client.post(
        "/api/v1/auth/login",
        json={"email": buyer_b_email, "password": DEFAULT_FACTORY_PASSWORD},
    )
    assert still_locked.status_code == 401
    assert still_locked.json()["error"]["code"] == "INVALID_CREDENTIALS"

    clock.advance(timedelta(seconds=1))
    unlocked = client.post(
        "/api/v1/auth/login",
        json={"email": buyer_b_email, "password": DEFAULT_FACTORY_PASSWORD},
    )
    assert unlocked.status_code == 200
