"""Order and checkout request/response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ShippingAddressRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=120)
    line1: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=100)
    postal_code: str = Field(min_length=4, max_length=20)
    country: str = Field(default="IN", min_length=2, max_length=2)

    @field_validator("full_name", "line1", "city", "state", "postal_code")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field must not be blank")
        return trimmed

    @field_validator("country")
    @classmethod
    def _normalize_country(cls, value: str) -> str:
        trimmed = value.strip().upper()
        if len(trimmed) != 2 or not trimmed.isalpha():
            raise ValueError("country must be a 2-letter ISO code")
        return trimmed


class ShippingAddressResponse(BaseModel):
    full_name: str
    line1: str
    city: str
    state: str
    postal_code: str
    country: str


class CheckoutRequest(BaseModel):
    shipping_address: ShippingAddressRequest
    coupon_code: str | None = Field(default=None, max_length=64)
    payment_token: str = Field(default="tok_visa", min_length=1, max_length=64)

    @field_validator("coupon_code")
    @classmethod
    def _normalize_optional_coupon(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip().upper()
        return trimmed or None

    @field_validator("payment_token")
    @classmethod
    def _strip_token(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("payment_token must not be blank")
        return trimmed


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    product_name: str
    sku: str
    quantity: int
    unit_price_minor: int
    line_total_minor: int


class PaymentSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    amount_minor: int
    currency: str
    gateway_charge_id: int | None
    failure_code: str | None
    created_at: datetime
    updated_at: datetime


class OrderStatusHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    from_status: str | None
    to_status: str
    reason: str | None
    created_at: datetime


class RefundSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    payment_id: int
    attempt_number: int
    status: str
    amount_minor: int
    currency: str
    gateway_refund_id: int | None
    reason: str | None
    created_at: datetime
    updated_at: datetime


class CancelOrderRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=255)
    payment_token: str = Field(default="tok_refund_ok", min_length=1, max_length=64)


class RefundOrderRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=255)
    payment_token: str = Field(default="tok_refund_ok", min_length=1, max_length=64)

    @field_validator("payment_token")
    @classmethod
    def _strip_refund_token(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("payment_token must not be blank")
        return trimmed


class OrderResponse(BaseModel):
    id: int
    order_number: str
    user_id: int
    status: str
    currency: str
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    shipping_minor: int
    total_minor: int
    shipping_address: ShippingAddressResponse
    items: list[OrderItemResponse]
    payment: PaymentSummaryResponse | None
    refunds: list[RefundSummaryResponse] = Field(default_factory=list)
    status_history: list[OrderStatusHistoryResponse]
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    items: list[OrderResponse]
    total: int


class ReconcileOrderResponse(BaseModel):
    order: OrderResponse
    action_taken: str
