"""Catalogue and admin product schemas."""

from pydantic import BaseModel, ConfigDict, Field


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    is_active: bool


class ProductResponse(BaseModel):
    id: int
    category_id: int
    category_name: str
    category_slug: str
    sku: str
    slug: str
    name: str
    description: str
    price_minor: int
    is_active: bool
    available_quantity: int


class ProductListResponse(BaseModel):
    items: list[ProductResponse]
    total: int


class CreateProductRequest(BaseModel):
    category_id: int = Field(gt=0)
    sku: str = Field(min_length=1, max_length=64)
    slug: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    price_minor: int = Field(ge=0)
    initial_stock: int = Field(default=0, ge=0)
    is_active: bool = True
