"""Storefront HTML data-testid contracts, INR paise formatting, and XSS escaping audit."""

import re

import pytest
from sqlalchemy import select

from app.models import Product
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD
from tests.factories import login_as, make_address_payload

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("storefront"),
    pytest.mark.flow("browse"),
]

_TESTID_PATTERN = re.compile(r'data-testid="([^"]+)"')


def _extract_testids(html: str) -> set[str]:
    return set(_TESTID_PATTERN.findall(html))


def test_public_and_auth_pages_expose_required_data_testids_and_inr_format(seeded_env) -> None:
    client, app, _, _ = seeded_env

    # Catalogue page contract
    cat_html = client.get("/").text
    cat_ids = _extract_testids(cat_html)
    assert {
        "nav-brand",
        "nav-catalogue",
        "nav-login",
        "nav-register",
        "flash-alert",
        "page-heading",
        "search-form",
        "search-input",
        "search-submit",
        "category-filter-all",
        "category-filter-electronics",
        "product-grid",
        "product-card-CG-ELEC-001",
        "product-price-CG-ELEC-001",
        "product-stock-CG-ELEC-001",
        "add-to-cart-CG-ELEC-001",
    }.issubset(cat_ids)
    assert "₹4,999.00" in cat_html
    assert "₹799.00" in cat_html

    # Product detail page contract
    with app.state.session_factory() as db:
        kbd = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
        assert kbd is not None
        kbd_id = kbd.id

    detail_ids = _extract_testids(client.get(f"/products/{kbd_id}").text)
    assert {
        "back-to-catalogue",
        "product-detail",
        "product-category",
        "product-title",
        "product-sku",
        "product-price",
        "product-description",
        "product-stock",
        "qty-input",
        "add-to-cart-btn",
    }.issubset(detail_ids)

    # Login & Register page contracts
    login_ids = _extract_testids(client.get("/login").text)
    assert {
        "login-form",
        "login-email",
        "login-password",
        "login-submit",
        "auth-error",
        "switch-to-register",
    }.issubset(login_ids)

    reg_ids = _extract_testids(client.get("/register").text)
    assert {
        "register-form",
        "register-name",
        "register-email",
        "register-password",
        "register-submit",
        "auth-error",
        "switch-to-login",
    }.issubset(reg_ids)

    # 404 Error page contract
    err_res = client.get("/products/999999")
    assert err_res.status_code == 404
    assert {
        "error-page",
        "error-status",
        "error-title",
        "error-message",
        "error-home-link",
    }.issubset(_extract_testids(err_res.text))


@pytest.mark.flow("checkout")
def test_authenticated_cart_checkout_order_contracts_and_xss_escaping(seeded_env) -> None:
    client, app, _, settings = seeded_env
    auth = login_as(
        client,
        email="customer@checkoutguard.demo",
        password=DEFAULT_DEMO_PASSWORD,
        csrf_header_name=settings.csrf_header_name,
    )

    # Empty cart contract
    empty_cart_ids = _extract_testids(client.get("/cart").text)
    assert {"nav-cart", "nav-cart-count", "nav-orders", "nav-logout", "cart-empty"}.issubset(
        empty_cart_ids
    )

    with app.state.session_factory() as db:
        stand = db.scalar(select(Product).where(Product.sku == "CG-OFF-001"))
        assert stand is not None
        stand_id = stand.id

    # Add 2 laptop stands (2 * 189_900 = 379_800 paise -> ₹3,798.00)
    client.post(
        "/api/v1/cart/items",
        json={"product_id": stand_id, "quantity": 2},
        headers=auth.csrf_headers(),
    )
    cart_html = client.get("/cart").text
    assert "₹3,798.00" in cart_html
    assert {
        "cart-clear-btn",
        "cart-table",
        "cart-item-CG-OFF-001",
        "cart-unit-price-CG-OFF-001",
        "cart-qty-CG-OFF-001",
        "cart-update-CG-OFF-001",
        "cart-line-total-CG-OFF-001",
        "cart-remove-CG-OFF-001",
        "coupon-preview-form",
        "coupon-input",
        "coupon-apply-btn",
        "coupon-feedback",
        "cart-subtotal",
        "proceed-to-checkout",
    }.issubset(_extract_testids(cart_html))

    # Checkout contract with FLAT500 (-₹500.00 discount, ₹0.00 free shipping)
    co_html = client.get("/checkout", params={"coupon": "FLAT500"}).text
    assert "-₹500.00" in co_html
    assert "₹0.00" in co_html
    assert {
        "checkout-form",
        "shipping-full-name",
        "shipping-line1",
        "shipping-city",
        "shipping-state",
        "shipping-postal-code",
        "shipping-country",
        "checkout-coupon",
        "payment-token-select",
        "idempotency-key",
        "place-order-btn",
        "checkout-error",
        "summary-subtotal",
        "summary-discount",
        "summary-tax",
        "summary-shipping",
        "summary-total",
    }.issubset(_extract_testids(co_html))

    # Place order with XSS strings in shipping address & cancel reason; verify HTML escaping
    xss_address = make_address_payload(
        full_name='<script>alert("name")</script>',
        line1='<img src=x onerror=alert("line1")>',
        city="Bengaluru",
    )
    placed = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": xss_address,
            "coupon_code": "FLAT500",
            "payment_token": "tok_visa",
        },
        headers=auth.csrf_headers({"Idempotency-Key": "contract-ord-1"}),
    )
    assert placed.status_code == 201
    ord_body = placed.json()
    ord_id = ord_body["id"]
    ord_num = ord_body["order_number"]

    orders_html = client.get("/orders").text
    assert {
        "orders-list",
        f"order-row-{ord_num}",
        f"order-status-{ord_num}",
        f"order-total-{ord_num}",
        f"order-link-{ord_num}",
    }.issubset(_extract_testids(orders_html))

    detail_before_cancel = client.get(f"/orders/{ord_id}").text
    assert '<script>alert("name")</script>' not in detail_before_cancel
    assert "&lt;script&gt;alert(" in detail_before_cancel
    assert '<img src=x onerror=alert("line1")>' not in detail_before_cancel
    assert {
        "order-number",
        "order-status",
        "order-items-table",
        "order-item-CG-OFF-001",
        "status-history-list",
        "order-total",
        "order-payment-status",
        "order-shipping-address",
        "cancel-order-form",
        "cancel-reason-input",
        "cancel-idempotency-key",
        "cancel-order-btn",
    }.issubset(_extract_testids(detail_before_cancel))

    # Cancel with XSS reason -> verify cancel form disappears and XSS reason is escaped in timeline
    cancelled = client.post(
        f"/api/v1/orders/{ord_id}/cancel",
        json={"reason": "<svg onload=alert(9)>"},
        headers=auth.csrf_headers({"Idempotency-Key": "contract-cancel-1"}),
    )
    assert cancelled.status_code == 200

    detail_after_cancel = client.get(f"/orders/{ord_id}").text
    assert "<svg onload=alert(9)>" not in detail_after_cancel
    assert "&lt;svg onload=alert(9)&gt;" in detail_after_cancel
    assert "cancel-order-btn" not in _extract_testids(detail_after_cancel)
