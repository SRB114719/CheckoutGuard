"""Inventory service with atomic conditional updates and append-only stock ledger."""

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.models.catalogue import Inventory, StockMovement
from app.models.enums import StockMovementReason
from app.schemas.inventory import (
    InventoryLedgerResponse,
    InventoryResponse,
    StockMovementResponse,
)

ON_HAND_LEDGER_REASONS: tuple[str, ...] = (
    StockMovementReason.RESTOCK.value,
    StockMovementReason.ADJUSTMENT.value,
    StockMovementReason.SALE.value,
    StockMovementReason.RETURN.value,
)


def _require_positive_quantity(quantity: int) -> None:
    if quantity <= 0:
        raise AppError(
            "Quantity must be greater than zero.",
            code="INVALID_QUANTITY",
            status_code=422,
        )


def _to_inventory_response(inventory: Inventory) -> InventoryResponse:
    return InventoryResponse(
        product_id=inventory.product_id,
        on_hand=inventory.on_hand,
        reserved=inventory.reserved,
        available_quantity=inventory.on_hand - inventory.reserved,
        updated_at=inventory.updated_at,
    )


def _ensure_inventory_exists(db: Session, product_id: int) -> Inventory:
    inventory = db.scalar(select(Inventory).where(Inventory.product_id == product_id))
    if inventory is None:
        raise AppError(
            "Product inventory not found.",
            code="PRODUCT_NOT_FOUND",
            status_code=404,
        )
    return inventory


def reserve_stock(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    quantity: int,
    order_id: int | None = None,
    note: str | None = None,
    commit: bool = True,
) -> Inventory:
    """Atomically reserve available stock and record a ``reserve`` ledger entry."""
    _require_positive_quantity(quantity)
    now = clock.now()
    result = db.execute(
        update(Inventory)
        .where(
            Inventory.product_id == product_id,
            (Inventory.on_hand - Inventory.reserved) >= quantity,
        )
        .values(reserved=Inventory.reserved + quantity, updated_at=now)
    )
    if result.rowcount == 0:
        _ensure_inventory_exists(db, product_id)
        raise AppError(
            "Insufficient available stock.",
            code="INSUFFICIENT_STOCK",
            status_code=409,
        )

    db.add(
        StockMovement(
            product_id=product_id,
            order_id=order_id,
            reason=StockMovementReason.RESERVE.value,
            quantity_delta=-quantity,
            note=note,
            created_at=now,
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    inventory = _ensure_inventory_exists(db, product_id)
    db.refresh(inventory)
    return inventory


def release_stock(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    quantity: int,
    order_id: int | None = None,
    note: str | None = None,
    commit: bool = True,
) -> Inventory:
    """Atomically release reserved stock and record a ``release`` ledger entry."""
    _require_positive_quantity(quantity)
    now = clock.now()
    result = db.execute(
        update(Inventory)
        .where(
            Inventory.product_id == product_id,
            Inventory.reserved >= quantity,
        )
        .values(reserved=Inventory.reserved - quantity, updated_at=now)
    )
    if result.rowcount == 0:
        _ensure_inventory_exists(db, product_id)
        raise AppError(
            "Cannot release more stock than is currently reserved.",
            code="INVALID_INVENTORY_STATE",
            status_code=409,
        )

    db.add(
        StockMovement(
            product_id=product_id,
            order_id=order_id,
            reason=StockMovementReason.RELEASE.value,
            quantity_delta=quantity,
            note=note,
            created_at=now,
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    inventory = _ensure_inventory_exists(db, product_id)
    db.refresh(inventory)
    return inventory


def commit_sale(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    quantity: int,
    order_id: int,
    note: str | None = None,
    commit: bool = True,
) -> Inventory:
    """Deduct reserved and on-hand stock for a confirmed sale and record ``sale``."""
    _require_positive_quantity(quantity)
    now = clock.now()
    result = db.execute(
        update(Inventory)
        .where(
            Inventory.product_id == product_id,
            Inventory.reserved >= quantity,
            Inventory.on_hand >= quantity,
        )
        .values(
            on_hand=Inventory.on_hand - quantity,
            reserved=Inventory.reserved - quantity,
            updated_at=now,
        )
    )
    if result.rowcount == 0:
        _ensure_inventory_exists(db, product_id)
        raise AppError(
            "Insufficient reserved stock to complete sale.",
            code="INVALID_INVENTORY_STATE",
            status_code=409,
        )

    db.add(
        StockMovement(
            product_id=product_id,
            order_id=order_id,
            reason=StockMovementReason.SALE.value,
            quantity_delta=-quantity,
            note=note,
            created_at=now,
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    inventory = _ensure_inventory_exists(db, product_id)
    db.refresh(inventory)
    return inventory


def restore_return(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    quantity: int,
    order_id: int,
    note: str | None = None,
    commit: bool = True,
) -> Inventory:
    """Record a ``return`` movement first (savepoint-guarded) then restore ``on_hand``."""
    _require_positive_quantity(quantity)
    _ensure_inventory_exists(db, product_id)
    now = clock.now()

    movement = StockMovement(
        product_id=product_id,
        order_id=order_id,
        reason=StockMovementReason.RETURN.value,
        quantity_delta=quantity,
        note=note,
        created_at=now,
    )
    try:
        with db.begin_nested():
            db.add(movement)
            db.flush()
    except IntegrityError as exc:
        raise AppError(
            "Stock return already recorded for this order and product.",
            code="DUPLICATE_RETURN",
            status_code=409,
        ) from exc

    db.execute(
        update(Inventory)
        .where(Inventory.product_id == product_id)
        .values(on_hand=Inventory.on_hand + quantity, updated_at=now)
    )
    if commit:
        db.commit()
    else:
        db.flush()
    inventory = _ensure_inventory_exists(db, product_id)
    db.refresh(inventory)
    return inventory


def adjust_stock_admin(
    db: Session,
    clock: Clock,
    *,
    product_id: int,
    quantity_delta: int,
    note: str | None = None,
) -> InventoryResponse:
    """Atomically adjust ``on_hand`` without allowing negative available stock."""
    if quantity_delta == 0:
        raise AppError(
            "quantity_delta must not be zero.",
            code="INVALID_QUANTITY",
            status_code=422,
        )

    now = clock.now()
    result = db.execute(
        update(Inventory)
        .where(
            Inventory.product_id == product_id,
            (Inventory.on_hand + quantity_delta) >= Inventory.reserved,
        )
        .values(on_hand=Inventory.on_hand + quantity_delta, updated_at=now)
    )
    if result.rowcount == 0:
        _ensure_inventory_exists(db, product_id)
        raise AppError(
            "Cannot adjust on_hand below reserved stock.",
            code="INSUFFICIENT_STOCK",
            status_code=409,
        )

    db.add(
        StockMovement(
            product_id=product_id,
            order_id=None,
            reason=StockMovementReason.ADJUSTMENT.value,
            quantity_delta=quantity_delta,
            note=note,
            created_at=now,
        )
    )
    db.commit()
    inventory = _ensure_inventory_exists(db, product_id)
    db.refresh(inventory)
    return _to_inventory_response(inventory)


def get_on_hand_ledger_sum(db: Session, product_id: int) -> int:
    """Return the sum of on-hand ledger movements for a product."""
    total = db.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity_delta), 0)).where(
            StockMovement.product_id == product_id,
            StockMovement.reason.in_(ON_HAND_LEDGER_REASONS),
        )
    )
    return int(total or 0)


def get_inventory_ledger_admin(db: Session, *, product_id: int) -> InventoryLedgerResponse:
    """Return current inventory, computed on-hand ledger sum, and movement history."""
    inventory = _ensure_inventory_exists(db, product_id)
    movements = db.scalars(
        select(StockMovement)
        .where(StockMovement.product_id == product_id)
        .order_by(StockMovement.id.asc())
    ).all()
    return InventoryLedgerResponse(
        inventory=_to_inventory_response(inventory),
        on_hand_ledger_sum=get_on_hand_ledger_sum(db, product_id),
        movements=[StockMovementResponse.model_validate(mv) for mv in movements],
    )
