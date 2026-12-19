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
    pytest.mark.severity("critical"),
    pytest.mark.area("storefront"),
    pytest.mark.flow("browse"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 19, 30, tzinfo=UTC)

DEMO_ADDRESS = {
    "full_name": "Meera Nair",
    "line1": "77 Church Street",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560001",
    "country": "IN",
}


@pytest.fixture
def storefront_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'storefront.db').as_posix()}"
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
        yield client, app, settings


def _login(client: TestClient, email: str) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": DEFAULT_DEMO_PASSWORD},
    )
    assert res.status_code == 200
    return res.json()["csrf_token"]


def test_static_assets_catalogue_filtering_autoescape_and_detail(storefront_env) -> None:
    client, app, _ = storefront_env

    css = client.get("/static/styles.css")
    js = client.get("/static/storefront.js")
    assert css.status_code == 200
    assert js.status_code == 200
    assert '"Idempotency-Key"' in js.text

    home = client.get("/")
    assert home.status_code == 200
    assert 'data-testid="product-card-CG-ELEC-001"' in home.text
    assert "₹4,999.00" in home.text
    # Inactive product hidden
    assert "CG-ELEC-999" not in home.text

    # Category filter & XSS-safe search reflection
    filtered = client.get("/", params={"category": "accessories"})
    assert filtered.status_code == 200
    assert 'data-testid="product-card-CG-ACC-001"' in filtered.text
    assert 'data-testid="product-card-CG-ELEC-001"' not in filtered.text

    xss = client.get("/", params={"q": "<img src=x onerror=alert(1)>"})
    assert xss.status_code == 200
    assert "<img src=x onerror=alert(1)>" not in xss.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in xss.text

    with app.state.session_factory() as db:
        active_prod = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
        inactive_prod = db.scalar(select(Product).where(Product.sku == "CG-ELEC-999"))
        assert active_prod is not None and inactive_prod is not None
        active_id = active_prod.id
        inactive_id = inactive_prod.id

    detail = client.get(f"/products/{active_id}")
    assert detail.status_code == 200
    assert 'data-testid="add-to-cart-btn"' in detail.text
    assert "₹4,999.00" in detail.text

    missing = client.get(f"/products/{inactive_id}")
    assert missing.status_code == 404
    assert 'data-testid="error-page"' in missing.text


def test_auth_redirects_safe_next_guardrail_and_authenticated_shopper_views(storefront_env) -> None:
    client, app, settings = storefront_env

    # Open-redirect guardrail on /login and /register
    bad_login = client.get("/login", params={"next": "//evil.example.com/steal"})
    assert bad_login.status_code == 200
    assert 'data-next="/"' in bad_login.text

    bad_reg = client.get("/register", params={"next": "https://evil.example.com"})
    assert bad_reg.status_code == 200
    assert 'data-next="/"' in bad_reg.text

    good_login = client.get("/login", params={"next": "/cart"})
    assert 'data-next="/cart"' in good_login.text

    # Protected routes redirect unauthenticated callers to /login?next=...
    for path in ("/cart", "/checkout", "/orders", "/orders/1"):
        redir = client.get(path, follow_redirects=False)
        assert redir.status_code == 303
        assert redir.headers["location"].startswith("/login?next=")

    # Authenticated flow
    csrf = _login(client, "customer@checkoutguard.demo")
    csrf_headers = {settings.csrf_header_name: csrf}

    # Authenticated /login redirects safely even if malicious ?next= is passed
    authed_login = client.get(
        "/login", params={"next": "//evil.example.com"}, follow_redirects=False
    )
    assert authed_login.status_code == 303
    assert authed_login.headers["location"] == "/"

    # Empty cart redirects /checkout -> /cart
    empty_co = client.get("/checkout", follow_redirects=False)
    assert empty_co.status_code == 303
    assert empty_co.headers["location"] == "/cart"

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    client.post(
        "/api/v1/cart/items",
        json={"product_id": cable_id, "quantity": 2},
        headers=csrf_headers,
    )

    cart_page = client.get("/cart")
    assert cart_page.status_code == 200
    assert 'data-testid="cart-item-CG-ACC-001"' in cart_page.text
    assert "₹1,598.00" in cart_page.text
    assert 'data-testid="proceed-to-checkout"' in cart_page.text

    checkout_page = client.get("/checkout", params={"coupon": "DEMO10"})
    assert checkout_page.status_code == 200
    assert 'data-testid="payment-token-select"' in checkout_page.text
    assert "tok_decline" in checkout_page.text
    assert "tok_timeout" in checkout_page.text
    assert 'data-testid="idempotency-key"' in checkout_page.text
    assert "-₹159.80" in checkout_page.text

    placed = client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": DEMO_ADDRESS,
            "coupon_code": "DEMO10",
            "payment_token": "tok_visa",
        },
        headers={**csrf_headers, "Idempotency-Key": "ui-order-1"},
    )
    assert placed.status_code == 201
    order_id = placed.json()["id"]
    order_number = placed.json()["order_number"]

    orders_page = client.get("/orders")
    assert orders_page.status_code == 200
    assert f'data-testid="order-row-{order_number}"' in orders_page.text

    detail_page = client.get(f"/orders/{order_id}")
    assert detail_page.status_code == 200
    assert order_number in detail_page.text
    assert 'data-testid="cancel-order-btn"' in detail_page.text
    assert 'data-testid="cancel-idempotency-key"' in detail_page.text

    # Cross-user order detail renders 404 HTML error page
    client.cookies.clear()
    _login(client, "admin@checkoutguard.demo")
    other_detail = client.get(f"/orders/{order_id}")
    assert other_detail.status_code == 404
    assert 'data-testid="error-page"' in other_detail.text
