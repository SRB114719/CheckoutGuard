"""Catalogue and admin category/product schemas."""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    is_active: bool


class CreateCategoryRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=120)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("name must not be blank")
        return trimmed

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str) -> str:
        trimmed = value.strip().lower()
        if not trimmed:
            raise ValueError("slug must not be blank")
        return trimmed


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


class UpdateProductRequest(BaseModel):
    category_id: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_minor: int | None = Field(default=None, ge=0)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _strip_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("name must not be blank")
        return trimmed

    @model_validator(mode="after")
    def _reject_null_on_non_nullable(self) -> "UpdateProductRequest":
        for non_nullable in ("category_id", "name", "price_minor", "is_active"):
            if non_nullable in self.model_fields_set and getattr(self, non_nullable) is None:
                raise ValueError(f"{non_nullable} cannot be null")
        return self
