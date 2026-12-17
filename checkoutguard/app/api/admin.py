"""Admin API routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_clock, require_admin, require_csrf
from app.core.clock import Clock
from app.core.db import get_session
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.schemas.catalogue import CreateProductRequest, ProductResponse
from app.schemas.inventory import AdjustInventoryRequest, InventoryResponse
from app.services.catalogue_service import create_product_admin
from app.services.inventory_service import adjust_stock_admin

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def admin_create_product(
    payload: CreateProductRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> ProductResponse:
    return create_product_admin(db, clock, payload=payload)


@router.post("/inventory/{id}/adjust", response_model=InventoryResponse)
def admin_adjust_inventory(
    id: int,
    payload: AdjustInventoryRequest,
    db: Annotated[Session, Depends(get_session)],
    clock: Annotated[Clock, Depends(get_clock)],
    _admin: Annotated[User, Depends(require_admin)],
    _csrf: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> InventoryResponse:
    return adjust_stock_admin(
        db,
        clock,
        product_id=id,
        quantity_delta=payload.quantity_delta,
        note=payload.note,
    )
