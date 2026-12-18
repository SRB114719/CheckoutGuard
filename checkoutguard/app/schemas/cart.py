"""Shopping cart schemas."""

from pydantic import BaseModel, Field


class AddCartItemRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=99)


class UpdateCartItemRequest(BaseModel):
    quantity: int = Field(ge=1, le=99)


class CartItemResponse(BaseModel):
    id: int
    product_id: int
    sku: str
    product_name: str
    unit_price_minor: int
    quantity: int
    line_total_minor: int
    available_quantity: int


class CartResponse(BaseModel):
    id: int
    status: str
    currency: str
    items: list[CartItemResponse]
    item_count: int
    subtotal_minor: int
