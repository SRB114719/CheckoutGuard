"""Deterministic, zero-randomness builders for unit, API, and SQL tests."""

from dataclasses import dataclass
from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.security import hash_password
from app.models import Category, Coupon, Inventory, Product, StockMovement, User
from app.models.enums import CouponDiscountType, StockMovementReason, UserRole

DEFAULT_FACTORY_PASSWORD = "FactoryUserPass123!"
_DEFAULT_PASSWORD_HASH = hash_password(DEFAULT_FACTORY_PASSWORD)


class FactorySequence:
    """Monotonic counter so generated emails/SKUs/codes are deterministic per test."""

    def __init__(self, start: int = 1) -> None:
        self._current = start

    def next(self) -> int:
        val = self._current
        self._current += 1
        return val


def make_user(
    db: Session,
    clock: Clock,
    *,
    seq: int = 1,
    email: str | None = None,
    full_name: str | None = None,
    role: UserRole = UserRole.CUSTOMER,
    is_active: bool = True,
    password: str | None = None,
) -> User:
    now = clock.now()
    pwd_hash = hash_password(password) if password is not None else _DEFAULT_PASSWORD_HASH
    user = User(
        email=(email or f"user{seq}@checkoutguard.test").strip().lower(),
        password_hash=pwd_hash,
        full_name=full_name or f"Test User {seq}",
        role=role.value,
        is_active=is_active,
        failed_login_attempts=0,
        locked_until=None,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    db.flush()
    return user


def make_category(
    db: Session,
    clock: Clock,
    *,
    seq: int = 1,
    name: str | None = None,
    slug: str | None = None,
    is_active: bool = True,
) -> Category:
    now = clock.now()
    cat = Category(
        name=name or f"Category {seq}",
        slug=(slug or f"category-{seq}").lower(),
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(cat)
    db.flush()
    return cat


def make_product_with_stock(
    db: Session,
    clock: Clock,
    *,
    category_id: int,
    seq: int = 1,
    sku: str | None = None,
    slug: str | None = None,
    name: str | None = None,
    description: str = "Deterministic test fixture product.",
    price_minor: int = 100_000,
    initial_stock: int = 10,
    is_active: bool = True,
) -> tuple[Product, Inventory]:
    now = clock.now()
    resolved_sku = sku or f"TST-SKU-{seq:03d}"
    product = Product(
        category_id=category_id,
        sku=resolved_sku,
        slug=(slug or f"test-product-{seq:03d}").lower(),
        name=name or f"Test Product {seq}",
        description=description,
        price_minor=price_minor,
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(product)
    db.flush()

    inventory = Inventory(
        product_id=product.id,
        on_hand=initial_stock,
        reserved=0,
        updated_at=now,
    )
    db.add(inventory)
    if initial_stock > 0:
        db.add(
            StockMovement(
                product_id=product.id,
                order_id=None,
                reason=StockMovementReason.RESTOCK.value,
                quantity_delta=initial_stock,
                note="Factory initial restock",
                created_at=now,
            )
        )
    db.flush()
    return product, inventory


def make_coupon(
    db: Session,
    clock: Clock,
    *,
    code: str = "TEST10",
    discount_type: CouponDiscountType = CouponDiscountType.PERCENT_BP,
    discount_value: int = 1_000,
    min_order_minor: int = 0,
    max_discount_minor: int | None = None,
    max_uses: int | None = None,
    max_uses_per_user: int | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    is_active: bool = True,
) -> Coupon:
    now = clock.now()
    coupon = Coupon(
        code=code.strip().upper(),
        discount_type=discount_type.value,
        discount_value=discount_value,
        min_order_minor=min_order_minor,
        max_discount_minor=max_discount_minor,
        max_uses=max_uses,
        max_uses_per_user=max_uses_per_user,
        used_count=0,
        starts_at=starts_at,
        ends_at=ends_at,
        is_active=is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(coupon)
    db.flush()
    return coupon


def make_address_payload(
    *,
    full_name: str = "Aarav Kulkarni",
    line1: str = "100 FC Road",
    city: str = "Pune",
    state: str = "Maharashtra",
    postal_code: str = "411004",
    country: str = "IN",
) -> dict[str, str]:
    return {
        "full_name": full_name,
        "line1": line1,
        "city": city,
        "state": state,
        "postal_code": postal_code,
        "country": country,
    }


@dataclass(frozen=True)
class AuthSessionHelper:
    csrf_header_name: str
    csrf_token: str
    user_id: int
    email: str

    def csrf_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {self.csrf_header_name: self.csrf_token}
        if extra:
            base.update(extra)
        return base


def login_as(
    client: TestClient,
    *,
    email: str,
    password: str = DEFAULT_FACTORY_PASSWORD,
    csrf_header_name: str = "X-CSRF-Token",
) -> AuthSessionHelper:
    client.cookies.clear()
    res = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    body = res.json()
    return AuthSessionHelper(
        csrf_header_name=csrf_header_name,
        csrf_token=body["csrf_token"],
        user_id=body["user"]["id"],
        email=body["user"]["email"],
    )
