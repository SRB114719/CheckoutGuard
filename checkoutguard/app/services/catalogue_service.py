"""Catalogue browsing, search, and admin product creation service."""

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.models.catalogue import Category, Inventory, Product, StockMovement
from app.models.enums import StockMovementReason
from app.schemas.catalogue import (
    CategoryResponse,
    CreateCategoryRequest,
    CreateProductRequest,
    ProductListResponse,
    ProductResponse,
    UpdateProductRequest,
)


def _to_product_response(
    product: Product,
    category: Category,
    inventory: Inventory,
) -> ProductResponse:
    return ProductResponse(
        id=product.id,
        category_id=product.category_id,
        category_name=category.name,
        category_slug=category.slug,
        sku=product.sku,
        slug=product.slug,
        name=product.name,
        description=product.description,
        price_minor=product.price_minor,
        is_active=product.is_active,
        available_quantity=inventory.on_hand - inventory.reserved,
    )


def list_categories(db: Session, *, include_inactive: bool = False) -> list[CategoryResponse]:
    """Return categories ordered by name."""
    stmt = select(Category).order_by(Category.name.asc())
    if not include_inactive:
        stmt = stmt.where(Category.is_active.is_(True))
    categories = db.scalars(stmt).all()
    return [CategoryResponse.model_validate(cat) for cat in categories]


def list_products(
    db: Session,
    *,
    q: str | None = None,
    category_slug: str | None = None,
    include_inactive: bool = False,
) -> ProductListResponse:
    """List products with optional search, category filter, and live availability."""
    stmt = (
        select(Product, Category, Inventory)
        .join(Category, Product.category_id == Category.id)
        .join(Inventory, Inventory.product_id == Product.id)
        .order_by(Product.id.asc())
    )
    if not include_inactive:
        stmt = stmt.where(Product.is_active.is_(True), Category.is_active.is_(True))

    if category_slug:
        stmt = stmt.where(Category.slug == category_slug.strip().lower())

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Product.name.ilike(pattern),
                Product.description.ilike(pattern),
                Product.sku.ilike(pattern),
            )
        )

    rows = db.execute(stmt).all()
    items = [
        _to_product_response(product, category, inventory) for product, category, inventory in rows
    ]
    return ProductListResponse(items=items, total=len(items))


def get_product(
    db: Session,
    *,
    product_id: int,
    include_inactive: bool = False,
) -> ProductResponse:
    """Fetch a single product with live availability."""
    stmt = (
        select(Product, Category, Inventory)
        .join(Category, Product.category_id == Category.id)
        .join(Inventory, Inventory.product_id == Product.id)
        .where(Product.id == product_id)
    )
    if not include_inactive:
        stmt = stmt.where(Product.is_active.is_(True), Category.is_active.is_(True))

    row = db.execute(stmt).first()
    if row is None:
        raise AppError(
            "Product not found.",
            code="PRODUCT_NOT_FOUND",
            status_code=404,
        )
    product, category, inventory = row
    return _to_product_response(product, category, inventory)


def create_product_admin(
    db: Session,
    clock: Clock,
    *,
    payload: CreateProductRequest,
) -> ProductResponse:
    """Create a product, its inventory row, and an initial restock ledger entry."""
    category = db.get(Category, payload.category_id)
    if category is None:
        raise AppError(
            "Category not found.",
            code="CATEGORY_NOT_FOUND",
            status_code=404,
        )

    sku = payload.sku.strip()
    slug = payload.slug.strip().lower()
    existing = db.scalar(select(Product).where(or_(Product.sku == sku, Product.slug == slug)))
    if existing is not None:
        raise AppError(
            "A product with this SKU or slug already exists.",
            code="PRODUCT_CONFLICT",
            status_code=409,
        )

    now = clock.now()
    product = Product(
        category_id=category.id,
        sku=sku,
        slug=slug,
        name=payload.name.strip(),
        description=payload.description.strip(),
        price_minor=payload.price_minor,
        is_active=payload.is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(product)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "A product with this SKU or slug already exists.",
            code="PRODUCT_CONFLICT",
            status_code=409,
        ) from exc

    inventory = Inventory(
        product_id=product.id,
        on_hand=payload.initial_stock,
        reserved=0,
        updated_at=now,
    )
    db.add(inventory)

    if payload.initial_stock > 0:
        db.add(
            StockMovement(
                product_id=product.id,
                order_id=None,
                reason=StockMovementReason.RESTOCK.value,
                quantity_delta=payload.initial_stock,
                note="Initial stock",
                created_at=now,
            )
        )

    db.commit()
    return _to_product_response(product, category, inventory)


def create_category_admin(
    db: Session,
    clock: Clock,
    *,
    payload: CreateCategoryRequest,
) -> CategoryResponse:
    """Create a category enforcing unique name and slug."""
    existing = db.scalar(
        select(Category).where(or_(Category.name == payload.name, Category.slug == payload.slug))
    )
    if existing is not None:
        raise AppError(
            "A category with this name or slug already exists.",
            code="CATEGORY_CONFLICT",
            status_code=409,
        )

    now = clock.now()
    category = Category(
        name=payload.name,
        slug=payload.slug,
        is_active=payload.is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(category)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "A category with this name or slug already exists.",
            code="CATEGORY_CONFLICT",
            status_code=409,
        ) from exc

    db.commit()
    db.refresh(category)
    return CategoryResponse.model_validate(category)


def update_product_admin(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    payload: UpdateProductRequest,
) -> ProductResponse:
    """Partially update a product using ``model_fields_set``."""
    product = db.get(Product, product_id)
    if product is None:
        raise AppError("Product not found.", code="PRODUCT_NOT_FOUND", status_code=404)

    fields_set = payload.model_fields_set
    if "category_id" in fields_set:
        assert payload.category_id is not None
        category = db.get(Category, payload.category_id)
        if category is None:
            raise AppError("Category not found.", code="CATEGORY_NOT_FOUND", status_code=404)
        product.category_id = category.id
    else:
        category = db.get(Category, product.category_id)
        assert category is not None

    if "name" in fields_set:
        assert payload.name is not None
        product.name = payload.name
    if "description" in fields_set:
        product.description = "" if payload.description is None else payload.description.strip()
    if "price_minor" in fields_set:
        assert payload.price_minor is not None
        product.price_minor = payload.price_minor
    if "is_active" in fields_set:
        assert payload.is_active is not None
        product.is_active = payload.is_active

    product.updated_at = clock.now()
    db.commit()
    db.refresh(product)

    inventory = db.scalar(select(Inventory).where(Inventory.product_id == product.id))
    assert inventory is not None
    return _to_product_response(product, category, inventory)
