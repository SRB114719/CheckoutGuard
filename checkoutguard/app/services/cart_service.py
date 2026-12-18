"""Shopping cart service (authenticated users only, live product prices)."""

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.models.cart import Cart, CartItem
from app.models.catalogue import Category, Inventory, Product
from app.models.enums import CartStatus
from app.schemas.cart import CartItemResponse, CartResponse

MAX_CART_ITEM_QUANTITY = 99


def _get_active_cart(db: Session, *, user_id: int) -> Cart | None:
    return db.scalar(
        select(Cart).where(
            Cart.user_id == user_id,
            Cart.status == CartStatus.ACTIVE.value,
        )
    )


def get_or_create_active_cart(db: Session, clock: Clock, *, user_id: int) -> Cart:
    """Return the user's single active cart, creating one if needed."""
    cart = _get_active_cart(db, user_id=user_id)
    if cart is not None:
        return cart

    now = clock.now()
    cart = Cart(
        user_id=user_id,
        status=CartStatus.ACTIVE.value,
        created_at=now,
        updated_at=now,
    )
    try:
        with db.begin_nested():
            db.add(cart)
            db.flush()
    except IntegrityError:
        cart = _get_active_cart(db, user_id=user_id)
        assert cart is not None
    return cart


def _build_cart_response(db: Session, cart: Cart, *, currency: str = "INR") -> CartResponse:
    rows = db.execute(
        select(CartItem, Product, Inventory)
        .join(Product, CartItem.product_id == Product.id)
        .join(Inventory, Inventory.product_id == Product.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.id.asc())
    ).all()

    items: list[CartItemResponse] = []
    item_count = 0
    subtotal_minor = 0
    for cart_item, product, inventory in rows:
        unit_price = product.price_minor
        line_total = unit_price * cart_item.quantity
        items.append(
            CartItemResponse(
                id=cart_item.id,
                product_id=product.id,
                sku=product.sku,
                product_name=product.name,
                unit_price_minor=unit_price,
                quantity=cart_item.quantity,
                line_total_minor=line_total,
                available_quantity=inventory.on_hand - inventory.reserved,
            )
        )
        item_count += cart_item.quantity
        subtotal_minor += line_total

    return CartResponse(
        id=cart.id,
        status=cart.status,
        currency=currency,
        items=items,
        item_count=item_count,
        subtotal_minor=subtotal_minor,
    )


def _load_active_product(db: Session, product_id: int) -> tuple[Product, Inventory]:
    row = db.execute(
        select(Product, Inventory)
        .join(Category, Product.category_id == Category.id)
        .join(Inventory, Inventory.product_id == Product.id)
        .where(
            Product.id == product_id,
            Product.is_active.is_(True),
            Category.is_active.is_(True),
        )
    ).first()
    if row is None:
        raise AppError(
            "Product not found.",
            code="PRODUCT_NOT_FOUND",
            status_code=404,
        )
    return row[0], row[1]


def get_cart(db: Session, clock: Clock, *, user_id: int, currency: str = "INR") -> CartResponse:
    """Return the user's active cart with live prices and live stock availability."""
    cart = get_or_create_active_cart(db, clock, user_id=user_id)
    db.commit()
    return _build_cart_response(db, cart, currency=currency)


def add_cart_item(
    db: Session,
    clock: Clock,
    *,
    user_id: int,
    product_id: int,
    quantity: int,
    currency: str = "INR",
) -> CartResponse:
    """Add or increment a product in the user's active cart."""
    if not 1 <= quantity <= MAX_CART_ITEM_QUANTITY:
        raise AppError(
            "Quantity must be between 1 and 99.",
            code="CART_QUANTITY_LIMIT",
            status_code=422,
        )

    _, inventory = _load_active_product(db, product_id)
    cart = get_or_create_active_cart(db, clock, user_id=user_id)
    existing = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.product_id == product_id,
        )
    )
    new_quantity = (existing.quantity + quantity) if existing is not None else quantity
    if new_quantity > MAX_CART_ITEM_QUANTITY:
        raise AppError(
            "Cart item quantity cannot exceed 99.",
            code="CART_QUANTITY_LIMIT",
            status_code=422,
        )

    available = inventory.on_hand - inventory.reserved
    if new_quantity > available:
        raise AppError(
            "Insufficient available stock.",
            code="INSUFFICIENT_STOCK",
            status_code=409,
        )

    now = clock.now()
    if existing is not None:
        existing.quantity = new_quantity
        existing.updated_at = now
    else:
        db.add(
            CartItem(
                cart_id=cart.id,
                product_id=product_id,
                quantity=new_quantity,
                created_at=now,
                updated_at=now,
            )
        )
    cart.updated_at = now
    db.commit()
    return _build_cart_response(db, cart, currency=currency)


def update_cart_item(
    db: Session,
    clock: Clock,
    *,
    user_id: int,
    product_id: int,
    quantity: int,
    currency: str = "INR",
) -> CartResponse:
    """Set the quantity of an existing item in the user's active cart."""
    if not 1 <= quantity <= MAX_CART_ITEM_QUANTITY:
        raise AppError(
            "Quantity must be between 1 and 99.",
            code="CART_QUANTITY_LIMIT",
            status_code=422,
        )

    cart = _get_active_cart(db, user_id=user_id)
    if cart is None:
        raise AppError(
            "Cart item not found.",
            code="CART_ITEM_NOT_FOUND",
            status_code=404,
        )

    item = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.product_id == product_id,
        )
    )
    if item is None:
        raise AppError(
            "Cart item not found.",
            code="CART_ITEM_NOT_FOUND",
            status_code=404,
        )

    _, inventory = _load_active_product(db, product_id)
    available = inventory.on_hand - inventory.reserved
    if quantity > available:
        raise AppError(
            "Insufficient available stock.",
            code="INSUFFICIENT_STOCK",
            status_code=409,
        )

    now = clock.now()
    item.quantity = quantity
    item.updated_at = now
    cart.updated_at = now
    db.commit()
    return _build_cart_response(db, cart, currency=currency)


def remove_cart_item(
    db: Session,
    clock: Clock,
    *,
    user_id: int,
    product_id: int,
    currency: str = "INR",
) -> CartResponse:
    """Remove a single product from the user's active cart."""
    cart = _get_active_cart(db, user_id=user_id)
    if cart is None:
        raise AppError(
            "Cart item not found.",
            code="CART_ITEM_NOT_FOUND",
            status_code=404,
        )

    item = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.product_id == product_id,
        )
    )
    if item is None:
        raise AppError(
            "Cart item not found.",
            code="CART_ITEM_NOT_FOUND",
            status_code=404,
        )

    db.delete(item)
    cart.updated_at = clock.now()
    db.commit()
    return _build_cart_response(db, cart, currency=currency)


def clear_cart(db: Session, clock: Clock, *, user_id: int, currency: str = "INR") -> CartResponse:
    """Remove all items from the user's active cart."""
    cart = get_or_create_active_cart(db, clock, user_id=user_id)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.updated_at = clock.now()
    db.commit()
    return _build_cart_response(db, cart, currency=currency)
