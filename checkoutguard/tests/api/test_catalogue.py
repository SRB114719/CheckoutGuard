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
from app.models.catalogue import Category, Inventory, Product, StockMovement
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("catalogue"),
    pytest.mark.flow("browse"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)


@pytest.fixture
def catalogue_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'catalogue.db').as_posix()}"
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


def test_public_categories_and_products_hide_inactive(catalogue_env) -> None:
    client, _, _ = catalogue_env

    cats_res = client.get("/api/v1/categories")
    assert cats_res.status_code == 200
    cat_slugs = {c["slug"] for c in cats_res.json()}
    assert cat_slugs == {"electronics", "accessories", "home-office"}

    prods_res = client.get("/api/v1/products")
    assert prods_res.status_code == 200
    body = prods_res.json()
    assert body["total"] == 4
    skus = {p["sku"] for p in body["items"]}
    assert "CG-ELEC-999" not in skus

    # Direct lookup of inactive product returns 404
    inactive = client.get("/api/v1/products/5")
    assert inactive.status_code == 404
    assert inactive.json()["error"]["code"] == "PRODUCT_NOT_FOUND"


def test_search_category_filter_and_live_availability(catalogue_env) -> None:
    client, app, _ = catalogue_env

    # Category filter
    elec = client.get("/api/v1/products", params={"category": "electronics"})
    assert elec.status_code == 200
    assert elec.json()["total"] == 2

    # Search by SKU or name
    search = client.get("/api/v1/products", params={"q": "keyboard"})
    assert search.status_code == 200
    assert search.json()["total"] == 1
    keyboard = search.json()["items"][0]
    assert keyboard["sku"] == "CG-ELEC-001"
    assert keyboard["available_quantity"] == 25

    # Simulate stock reservation and verify live availability drops
    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == keyboard["id"]))
        assert inv is not None
        inv.reserved = 4
        db.commit()

    detail = client.get(f"/api/v1/products/{keyboard['id']}")
    assert detail.status_code == 200
    assert detail.json()["available_quantity"] == 21


def test_admin_create_product_rbac_csrf_and_ledger(catalogue_env) -> None:
    client, app, settings = catalogue_env
    with app.state.session_factory() as db:
        elec_cat = db.scalar(select(Category).where(Category.slug == "electronics"))
        assert elec_cat is not None
        elec_id = elec_cat.id

    payload = {
        "category_id": elec_id,
        "sku": "CG-ELEC-NEW",
        "slug": "portable-ssd-1tb",
        "name": "Portable SSD 1TB",
        "description": "USB 3.2 Gen 2 NVMe external SSD.",
        "price_minor": 799_900,
        "initial_stock": 12,
    }

    # Unauthenticated -> 401
    unauth = client.post("/api/v1/admin/products", json=payload)
    assert unauth.status_code == 401

    # Customer -> 403 FORBIDDEN
    cust_login = client.post(
        "/api/v1/auth/login",
        json={"email": "customer@checkoutguard.demo", "password": DEFAULT_DEMO_PASSWORD},
    )
    assert cust_login.status_code == 200
    cust_csrf = cust_login.json()["csrf_token"]
    forbidden = client.post(
        "/api/v1/admin/products",
        json=payload,
        headers={settings.csrf_header_name: cust_csrf},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"

    # Admin without CSRF -> 403 CSRF_FAILED
    client.cookies.clear()
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@checkoutguard.demo", "password": DEFAULT_DEMO_PASSWORD},
    )
    assert admin_login.status_code == 200
    admin_csrf = admin_login.json()["csrf_token"]

    no_csrf = client.post("/api/v1/admin/products", json=payload)
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # Admin with CSRF -> 201 + inventory + restock ledger entry
    created = client.post(
        "/api/v1/admin/products",
        json=payload,
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert created.status_code == 201
    created_body = created.json()
    assert created_body["sku"] == "CG-ELEC-NEW"
    assert created_body["available_quantity"] == 12

    with app.state.session_factory() as db:
        product = db.scalar(select(Product).where(Product.sku == "CG-ELEC-NEW"))
        assert product is not None
        movement = db.scalar(select(StockMovement).where(StockMovement.product_id == product.id))
        assert movement is not None
        assert movement.reason == "restock"
        assert movement.quantity_delta == 12

    # Duplicate SKU -> 409 PRODUCT_CONFLICT
    dup = client.post(
        "/api/v1/admin/products",
        json=payload,
        headers={settings.csrf_header_name: admin_csrf},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "PRODUCT_CONFLICT"
