"""Playwright E2E tests for storefront browsing, filtering, search, and authentication."""

import pytest
from playwright.sync_api import Page, expect

from app.seed.demo_data import DEFAULT_DEMO_PASSWORD

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("storefront"),
    pytest.mark.flow("browse"),
]


def test_ui_catalogue_browse_category_filter_search_and_product_detail(ui_page: Page) -> None:
    ui_page.goto("/")

    expect(ui_page.get_by_test_id("catalogue-count")).to_have_text("4 active product(s)")
    expect(ui_page.get_by_test_id("product-price-CG-ELEC-001")).to_have_text("₹4,999.00")
    expect(ui_page.get_by_test_id("product-card-CG-ELEC-999")).to_have_count(0)

    # Filter by electronics category
    ui_page.get_by_test_id("category-filter-electronics").click()
    expect(ui_page.get_by_test_id("catalogue-count")).to_have_text("2 active product(s)")
    expect(ui_page.get_by_test_id("product-card-CG-ELEC-001")).to_be_visible()
    expect(ui_page.get_by_test_id("product-card-CG-ACC-001")).to_have_count(0)

    # Search within category, then reset
    ui_page.get_by_test_id("search-input").fill("Headset")
    ui_page.get_by_test_id("search-submit").click()
    expect(ui_page.get_by_test_id("catalogue-count")).to_have_text("1 active product(s)")
    expect(ui_page.get_by_test_id("product-card-CG-ELEC-002")).to_be_visible()

    ui_page.get_by_test_id("search-reset").click()
    expect(ui_page.get_by_test_id("catalogue-count")).to_have_text("4 active product(s)")

    # Product detail navigation
    ui_page.get_by_test_id("product-link-CG-ELEC-001").click()
    expect(ui_page.get_by_test_id("product-title")).to_have_text("Wireless Mechanical Keyboard")
    expect(ui_page.get_by_test_id("product-price")).to_have_text("₹4,999.00")
    expect(ui_page.get_by_test_id("product-stock")).to_contain_text("25 in stock")


@pytest.mark.area("auth")
@pytest.mark.flow("auth")
def test_ui_register_logout_login_errors_and_safe_next_redirect(ui_page: Page) -> None:
    # Malicious ?next=//evil.example.com must sanitize back to "/"
    ui_page.goto("/register?next=//evil.example.com/phish")
    ui_page.get_by_test_id("register-name").fill("Neha Verma")
    ui_page.get_by_test_id("register-email").fill("  Neha.Verma@CheckoutGuard.demo  ")
    ui_page.get_by_test_id("register-password").fill("StrongShopper123!")
    ui_page.get_by_test_id("register-submit").click()

    ui_page.wait_for_url("**/")
    expect(ui_page.get_by_test_id("nav-user-email")).to_have_text("neha.verma@checkoutguard.demo")

    # Logout via CSRF-protected API call
    ui_page.get_by_test_id("nav-logout").click()
    ui_page.wait_for_url("**/login")
    expect(ui_page.get_by_test_id("nav-login")).to_be_visible()

    # Invalid credentials display non-enumerating error banner
    ui_page.get_by_test_id("login-email").fill("customer@checkoutguard.demo")
    ui_page.get_by_test_id("login-password").fill("WrongPassword123!")
    ui_page.get_by_test_id("login-submit").click()
    expect(ui_page.get_by_test_id("auth-error")).to_have_text("Invalid email or password.")

    # Navigating to protected /cart redirects to /login?next=/cart and returns after login
    ui_page.goto("/cart")
    ui_page.wait_for_url("**/login?next=/cart")
    ui_page.get_by_test_id("login-email").fill("customer@checkoutguard.demo")
    ui_page.get_by_test_id("login-password").fill(DEFAULT_DEMO_PASSWORD)
    ui_page.get_by_test_id("login-submit").click()

    ui_page.wait_for_url("**/cart")
    expect(ui_page.get_by_test_id("cart-empty")).to_be_visible()
