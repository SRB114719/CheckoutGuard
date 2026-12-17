"""Public catalogue routes: categories and products."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.db import get_session
from app.schemas.catalogue import CategoryResponse, ProductListResponse, ProductResponse
from app.services.catalogue_service import get_product, list_categories, list_products

router = APIRouter(tags=["catalogue"])


@router.get("/categories", response_model=list[CategoryResponse])
def get_categories(db: Annotated[Session, Depends(get_session)]) -> list[CategoryResponse]:
    return list_categories(db, include_inactive=False)


@router.get("/products", response_model=ProductListResponse)
def get_products(
    db: Annotated[Session, Depends(get_session)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[str | None, Query(max_length=120)] = None,
) -> ProductListResponse:
    return list_products(db, q=q, category_slug=category, include_inactive=False)


@router.get("/products/{product_id}", response_model=ProductResponse)
def get_product_detail(
    product_id: int,
    db: Annotated[Session, Depends(get_session)],
) -> ProductResponse:
    return get_product(db, product_id=product_id, include_inactive=False)
