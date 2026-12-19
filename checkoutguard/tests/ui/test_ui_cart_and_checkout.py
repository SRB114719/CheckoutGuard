"""Playwright E2E tests for shopping cart, coupon preview, happy-path checkout, and 402 retry."""

import re

import pytest
from playwright.sync_api import Page, expect

from app.seed.demo_data import DEFAULT_DEMO_PASSWORD

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("orders"),
    pytest.mark.flow("checkout"),
]


def _ui_login_customer(page: Page) -> None:
    page.goto("/login")
    page.get_by_test_id("login-email").fill("customer@checkoutguard.demo")
    page.get_by_test_id("login-password").fill(DEFAULT_DEMO_PASSWORD)
    page.get_by_test_id("login-submit").click()
    page.wait_for_url("**/")


def _fill_shipping_address(page: Page) -> None:
    page.get_by_test_id("shipping-full-name").fill("Kiran Deshmukh")
    page.get_by_test_id("shipping-line1").fill("18 Law College Road")
    page.get_by_test_id("shipping-city").fill("Pune")
    page.get_by_test_id("shipping-state").fill("Maharashtra")
    page.get_by_test_id("shipping-postal-code").fill("411004")
    page.get_by_test_id("shipping-country").fill("IN")


def test_ui_cart_lifecycle_coupon_preview_and_happy_path_checkout(ui_page: Page) -> None:
    _ui_login_customer(ui_page)

    # Quick-add cable from catalogue -> cart badge updates to 1
    ui_page.get_by_test_id("add-to-cart-CG-ACC-001").click()
    expect(ui_page.get_by_test_id("nav-cart-count")).to_have_text("1")

    # Add 2 laptop stands from product detail -> cart badge updates to 3
    ui_page.get_by_test_id("product-link-CG-OFF-001").click()
    ui_page.get_by_test_id("qty-input").fill("2")
    ui_page.get_by_test_id("add-to-cart-btn").click()
    expect(ui_page.get_by_test_id("nav-cart-count")).to_have_text("3")

    # Manage items on /cart
    ui_page.get_by_test_id("nav-cart").click()
    expect(ui_page.get_by_test_id("cart-item-CG-ACC-001")).to_be_visible()
    expect(ui_page.get_by_test_id("cart-item-CG-OFF-001")).to_be_visible()

    ui_page.get_by_test_id("cart-qty-CG-ACC-001").fill("2")
    ui_page.get_by_test_id("cart-update-CG-ACC-001").click()
    expect(ui_page.get_by_test_id("cart-line-total-CG-ACC-001")).to_have_text("₹1,598.00")

    ui_page.get_by_test_id("cart-remove-CG-ACC-001").click()
    expect(ui_page.get_by_test_id("cart-item-CG-ACC-001")).to_have_count(0)
    expect(ui_page.get_by_test_id("cart-subtotal")).to_have_text("₹3,798.00")

    # Preview DEMO10 coupon (10% of ₹3,798.00 = ₹379.80)
    ui_page.get_by_test_id("coupon-input").fill("demo10")
    ui_page.get_by_test_id("coupon-apply-btn").click()
    expect(ui_page.get_by_test_id("coupon-feedback")).to_contain_text("Coupon DEMO10 saves ₹379.80")
    expect(ui_page.get_by_test_id("proceed-to-checkout")).to_have_attribute(
        "href", "/checkout?coupon=DEMO10"
    )

    # Complete happy-path checkout
    ui_page.get_by_test_id("proceed-to-checkout").click()
    ui_page.wait_for_url("**/checkout?coupon=DEMO10")
    expect(ui_page.get_by_test_id("summary-discount")).to_have_text("-₹379.80")

    _fill_shipping_address(ui_page)
    ui_page.get_by_test_id("payment-token-select").select_option("tok_visa")
    ui_page.get_by_test_id("place-order-btn").click()

    ui_page.wait_for_url(re.compile(r".*/orders/\d+$"))
    expect(ui_page.get_by_test_id("order-status")).to_have_text("paid")
    order_heading = ui_page.get_by_test_id("order-number").inner_text()
    order_number = order_heading.removeprefix("Order ").strip()

    ui_page.get_by_test_id("nav-orders").click()
    expect(ui_page.get_by_test_id(f"order-status-{order_number}")).to_have_text("paid")


def test_ui_checkout_declined_402_rotates_idempotency_key_and_retries_cleanly(
    ui_page: Page,
) -> None:
    _ui_login_customer(ui_page)
    ui_page.get_by_test_id("add-to-cart-CG-ELEC-002").click()
    expect(ui_page.get_by_test_id("nav-cart-count")).to_have_text("1")

    ui_page.goto("/checkout")
    initial_key = ui_page.get_by_test_id("idempotency-key").input_value()
    assert initial_key

    _fill_shipping_address(ui_page)
    ui_page.get_by_test_id("payment-token-select").select_option("tok_decline")
    ui_page.get_by_test_id("place-order-btn").click()

    expect(ui_page.get_by_test_id("checkout-error")).to_contain_text("PAYMENT_FAILED")
    rotated_key = ui_page.get_by_test_id("idempotency-key").input_value()
    assert rotated_key and rotated_key != initial_key

    # Switch to valid card and submit again with the rotated Idempotency-Key
    ui_page.get_by_test_id("payment-token-select").select_option("tok_visa")
    ui_page.get_by_test_id("place-order-btn").click()

    ui_page.wait_for_url(re.compile(r".*/orders/\d+$"))
    expect(ui_page.get_by_test_id("order-status")).to_have_text("paid")
