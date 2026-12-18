"""Reproducible, idempotent demo data seeder.

All credentials, products, and prices here are fictional demo fixtures.
"""

import os
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.core.security import hash_password
from app.models.catalogue import Category, Inventory, Product, StockMovement
from app.models.coupons import Coupon
from app.models.enums import CouponDiscountType, StockMovementReason, UserRole
from app.models.identity import User

# Demo-only fallback password when CHECKOUTGUARD_DEMO_PASSWORD is not set.
DEFAULT_DEMO_PASSWORD = "DemoOnlyPass123!"


@dataclass(frozen=True)
class _DemoCategory:
    name: str
    slug: str
    is_active: bool = True


@dataclass(frozen=True)
class _DemoProduct:
    category_slug: str
    sku: str
    slug: str
    name: str
    description: str
    price_minor: int
    initial_stock: int
    is_active: bool = True


DEMO_CATEGORIES: tuple[_DemoCategory, ...] = (
    _DemoCategory(name="Electronics", slug="electronics", is_active=True),
    _DemoCategory(name="Accessories", slug="accessories", is_active=True),
    _DemoCategory(name="Home Office", slug="home-office", is_active=True),
    _DemoCategory(name="Archived Gear", slug="archived-gear", is_active=False),
)

DEMO_PRODUCTS: tuple[_DemoProduct, ...] = (
    _DemoProduct(
        category_slug="electronics",
        sku="CG-ELEC-001",
        slug="wireless-mechanical-keyboard",
        name="Wireless Mechanical Keyboard",
        description="Compact 75% hot-swappable mechanical keyboard with tactile switches.",
        price_minor=499_900,
        initial_stock=25,
    ),
    _DemoProduct(
        category_slug="electronics",
        sku="CG-ELEC-002",
        slug="usb-c-noise-cancelling-headset",
        name="USB-C Noise-Cancelling Headset",
        description="Lightweight wired headset with boom mic for clear calls.",
        price_minor=299_900,
        initial_stock=15,
    ),
    _DemoProduct(
        category_slug="accessories",
        sku="CG-ACC-001",
        slug="braided-usb-c-cable-2m",
        name="Braided USB-C Cable (2m)",
        description="100W PD braided nylon USB-C charging and data cable.",
        price_minor=79_900,
        initial_stock=60,
    ),
    _DemoProduct(
        category_slug="home-office",
        sku="CG-OFF-001",
        slug="ergonomic-aluminum-laptop-stand",
        name="Ergonomic Aluminum Laptop Stand",
        description="Foldable ventilated riser compatible with 13-16 inch laptops.",
        price_minor=189_900,
        initial_stock=30,
    ),
    _DemoProduct(
        category_slug="electronics",
        sku="CG-ELEC-999",
        slug="discontinued-usb-hub",
        name="Discontinued USB Hub",
        description="Legacy model retained as an inactive catalogue fixture.",
        price_minor=99_900,
        initial_stock=5,
        is_active=False,
    ),
)


@dataclass(frozen=True)
class _DemoCoupon:
    code: str
    discount_type: CouponDiscountType
    discount_value: int
    min_order_minor: int = 0
    max_discount_minor: int | None = None
    max_uses: int | None = None
    max_uses_per_user: int | None = None
    is_active: bool = True


DEMO_COUPONS: tuple[_DemoCoupon, ...] = (
    _DemoCoupon(
        code="DEMO10",
        discount_type=CouponDiscountType.PERCENT_BP,
        discount_value=1_000,
        min_order_minor=100_000,
        max_discount_minor=100_000,
        max_uses=100,
        max_uses_per_user=3,
    ),
    _DemoCoupon(
        code="FLAT500",
        discount_type=CouponDiscountType.FIXED_MINOR,
        discount_value=50_000,
        min_order_minor=200_000,
        max_uses=50,
        max_uses_per_user=1,
    ),
)


def _upsert_user(
    db: Session,
    *,
    email: str,
    full_name: str,
    role: UserRole,
    password_hash: str,
    now,
) -> None:
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        return
    db.add(
        User(
            email=email,
            password_hash=password_hash,
            full_name=full_name,
            role=role.value,
            is_active=True,
            failed_login_attempts=0,
            locked_until=None,
            created_at=now,
            updated_at=now,
        )
    )


def seed_demo_data(
    db: Session,
    clock: Clock | None = None,
    *,
    demo_password: str | None = None,
) -> None:
    """Idempotently seed demo users, categories, products, inventory, and restock ledger."""
    active_clock = clock or SystemClock()
    now = active_clock.now()
    password = (
        demo_password or os.environ.get("CHECKOUTGUARD_DEMO_PASSWORD") or DEFAULT_DEMO_PASSWORD
    )
    password_hash = hash_password(password)

    _upsert_user(
        db,
        email="admin@checkoutguard.demo",
        full_name="Demo Admin",
        role=UserRole.ADMIN,
        password_hash=password_hash,
        now=now,
    )
    _upsert_user(
        db,
        email="customer@checkoutguard.demo",
        full_name="Demo Customer",
        role=UserRole.CUSTOMER,
        password_hash=password_hash,
        now=now,
    )
    db.flush()

    categories_by_slug: dict[str, Category] = {}
    for spec in DEMO_CATEGORIES:
        category = db.scalar(select(Category).where(Category.slug == spec.slug))
        if category is None:
            category = Category(
                name=spec.name,
                slug=spec.slug,
                is_active=spec.is_active,
                created_at=now,
                updated_at=now,
            )
            db.add(category)
            db.flush()
        categories_by_slug[spec.slug] = category

    for prod_spec in DEMO_PRODUCTS:
        existing_product = db.scalar(select(Product).where(Product.sku == prod_spec.sku))
        if existing_product is not None:
            continue

        category = categories_by_slug[prod_spec.category_slug]
        product = Product(
            category_id=category.id,
            sku=prod_spec.sku,
            slug=prod_spec.slug,
            name=prod_spec.name,
            description=prod_spec.description,
            price_minor=prod_spec.price_minor,
            is_active=prod_spec.is_active,
            created_at=now,
            updated_at=now,
        )
        db.add(product)
        db.flush()

        db.add(
            Inventory(
                product_id=product.id,
                on_hand=prod_spec.initial_stock,
                reserved=0,
                updated_at=now,
            )
        )
        if prod_spec.initial_stock > 0:
            db.add(
                StockMovement(
                    product_id=product.id,
                    order_id=None,
                    reason=StockMovementReason.RESTOCK.value,
                    quantity_delta=prod_spec.initial_stock,
                    note="Demo seed initial stock",
                    created_at=now,
                )
            )

    for coupon_spec in DEMO_COUPONS:
        existing_coupon = db.scalar(select(Coupon).where(Coupon.code == coupon_spec.code))
        if existing_coupon is not None:
            continue
        db.add(
            Coupon(
                code=coupon_spec.code,
                discount_type=coupon_spec.discount_type.value,
                discount_value=coupon_spec.discount_value,
                min_order_minor=coupon_spec.min_order_minor,
                max_discount_minor=coupon_spec.max_discount_minor,
                max_uses=coupon_spec.max_uses,
                max_uses_per_user=coupon_spec.max_uses_per_user,
                used_count=0,
                starts_at=None,
                ends_at=None,
                is_active=coupon_spec.is_active,
                created_at=now,
                updated_at=now,
            )
        )

    db.commit()
