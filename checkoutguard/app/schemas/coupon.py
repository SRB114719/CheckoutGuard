"""Coupon preview schemas."""

from pydantic import BaseModel, Field


class CouponPreviewRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class CouponPreviewResponse(BaseModel):
    code: str
    discount_type: str
    discount_value: int
    subtotal_minor: int
    discount_minor: int
    discounted_subtotal_minor: int
