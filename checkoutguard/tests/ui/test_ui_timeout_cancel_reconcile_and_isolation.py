"""Playwright E2E tests for 504 timeout recovery, cancel, admin refund, and isolation."""

import re
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect
from sqlalchemy import select

from app.models import Order, Product
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD
from tests.ui.conftest import LiveServerHandle

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("payment"),
    pytest.mark.flow("reconcile"),
]


def _login(page: Page, email: str) -> None:
    page.goto("/login")
    page.get_by_test_id("login-email").fill(email)
    page.get_by_test_id("login-password").fill(DEFAULT_DEMO_PASSWORD)
    page.get_by_test_id("login-submit").click()
    page.wait_for_url("**/")


def _fill_shipping(page: Page) -> None:
    page.get_by_test_id("shipping-full-name").fill("Sanjay Kulkarni")
    page.get_by_test_id("shipping-line1").fill("91 MG Road")
    page.get_by_test_id("shipping-city").fill("Bengaluru")
    page.get_by_test_id("shipping-state").fill("Karnataka")
    page.get_by_test_id("shipping-postal-code").fill("560001")
    page.get_by_test_id("shipping-country").fill("IN")


def test_ui_timeout_504_preserves_idempotency_key_and_recovers_after_settlement(
    ui_page: Page,
    live_server: LiveServerHandle,
) -> None:
    _login(ui_page, "customer@checkoutguard.demo")
    ui_page.get_by_test_id("add-to-cart-CG-ELEC-001").click()
    expect(ui_page.get_by_test_id("nav-cart-count")).to_have_text("1")

    ui_page.goto("/checkout")
    idem_key = ui_page.get_by_test_id("idempotency-key").input_value()
    _fill_shipping(ui_page)
    ui_page.get_by_test_id("payment-token-select").select_option("tok_timeout")
    ui_page.get_by_test_id("place-order-btn").click()

    expect(ui_page.get_by_test_id("checkout-error")).to_contain_text("GATEWAY_TIMEOUT")
    # Key must NOT rotate on 504 so retrying exercises idempotent timeout recovery
    expect(ui_page.get_by_test_id("idempotency-key")).to_have_value(idem_key)

    with live_server.app.state.session_factory() as db:
        order = db.scalar(select(Order).where(Order.idempotency_key == idem_key))
        assert order is not None and order.status == "pending_payment"
        live_server.gateway.settle_pending_charge(
            db,
            live_server.clock,
            gateway_ref=f"chg_ord_{order.id}",
            succeed=True,
        )

    # Clicking Place Order again replays the same Idempotency-Key and settles Tx 2
    ui_page.get_by_test_id("place-order-btn").click()
    ui_page.wait_for_url(re.compile(r".*/orders/\d+$"))
    expect(ui_page.get_by_test_id("order-status")).to_have_text("paid")


@pytest.mark.flow("cancel")
def test_ui_cancel_order_admin_refund_ledger_and_cross_user_isolation(
    ui_page: Page,
    ui_page_factory: Callable[[], Page],
    live_server: LiveServerHandle,
) -> None:
    _login(ui_page, "customer@checkoutguard.demo")

    # 1) Create a pending_payment order via tok_timeout and cancel it through the UI
    ui_page.get_by_test_id("add-to-cart-CG-ACC-001").click()
    expect(ui_page.get_by_test_id("nav-cart-count")).to_have_text("1")

    ui_page.goto("/checkout")
    timeout_idem = ui_page.get_by_test_id("idempotency-key").input_value()
    _fill_shipping(ui_page)
    ui_page.get_by_test_id("payment-token-select").select_option("tok_timeout")
    ui_page.get_by_test_id("place-order-btn").click()
    expect(ui_page.get_by_test_id("checkout-error")).to_contain_text("GATEWAY_TIMEOUT")

    with live_server.app.state.session_factory() as db:
        pending_order = db.scalar(select(Order).where(Order.idempotency_key == timeout_idem))
        assert pending_order is not None
        pending_order_id = pending_order.id
        pending_order_num = pending_order.order_number

    ui_page.get_by_test_id("nav-orders").click()
    expect(ui_page.get_by_test_id(f"order-status-{pending_order_num}")).to_have_text(
        "pending_payment"
    )
    ui_page.get_by_test_id(f"order-link-{pending_order_num}").click()

    ui_page.get_by_test_id("cancel-reason-input").fill("Gateway timed out")
    ui_page.get_by_test_id("cancel-order-btn").click()

    expect(ui_page.get_by_test_id("order-status")).to_have_text("cancelled")
    expect(ui_page.get_by_test_id("order-payment-status")).to_contain_text("voided")
    expect(ui_page.get_by_test_id("cancel-order-btn")).to_have_count(0)
    _ = pending_order_id

    # 2) Place a paid order (cart is still active with 1 cable after the timed-out order)
    ui_page.goto("/checkout")
    _fill_shipping(ui_page)
    ui_page.get_by_test_id("payment-token-select").select_option("tok_visa")
    ui_page.get_by_test_id("place-order-btn").click()
    ui_page.wait_for_url(re.compile(r".*/orders/\d+$"))
    expect(ui_page.get_by_test_id("order-status")).to_have_text("paid")
    paid_order_path = ui_page.url.split(live_server.base_url)[-1]
    paid_order_id = int(paid_order_path.rsplit("/", 1)[-1])

    # 3) Second shopper in an isolated BrowserContext gets 404 HTML error page on paid_order_path
    other_page = ui_page_factory()
    other_page.goto("/register")
    other_page.get_by_test_id("register-name").fill("Other Buyer")
    other_page.get_by_test_id("register-email").fill("other.buyer@checkoutguard.demo")
    other_page.get_by_test_id("register-password").fill("OtherBuyerPass123!")
    other_page.get_by_test_id("register-submit").click()
    other_page.wait_for_url("**/")

    other_res = other_page.goto(paid_order_path)
    assert other_res is not None and other_res.status == 404
    expect(other_page.get_by_test_id("error-page")).to_be_visible()

    # 4) Admin logs into an isolated BrowserContext and issues refund + ledger check with CSRF
    admin_page = ui_page_factory()
    _login(admin_page, "admin@checkoutguard.demo")

    with live_server.app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    admin_result = admin_page.evaluate(
        """async ({ orderId, productId }) => {
            const cookiePart = document.cookie
                .split(';')
                .map((c) => c.trim())
                .find((c) => c.startsWith('cg_csrf='));
            const csrf = cookiePart ? decodeURIComponent(cookiePart.slice('cg_csrf='.length)) : '';
            const refRes = await fetch(`/api/v1/admin/orders/${orderId}/refund`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': csrf,
                    'Idempotency-Key': `ui-admin-ref-${orderId}`,
                },
                body: JSON.stringify({ reason: 'Admin UI refund' }),
            });
            const ledgerRes = await fetch(`/api/v1/admin/inventory/${productId}/ledger`);
            return {
                refundStatus: refRes.status,
                refundOrder: await refRes.json(),
                ledger: await ledgerRes.json(),
            };
        }""",
        {"orderId": paid_order_id, "productId": cable_id},
    )
    assert admin_result["refundStatus"] == 200
    assert admin_result["refundOrder"]["status"] == "refunded"
    assert admin_result["ledger"]["inventory"]["on_hand"] == 60
    assert admin_result["ledger"]["on_hand_ledger_sum"] == 60

    # Reloading Customer A's order page reflects 'refunded'
    ui_page.reload()
    expect(ui_page.get_by_test_id("order-status")).to_have_text("refunded")
