"""Coupon preview and admin management schemas."""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import CouponDiscountType


def _require_aware_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    return value.astimezone(UTC)


class CouponPreviewRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class CouponPreviewResponse(BaseModel):
    code: str
    discount_type: str
    discount_value: int
    subtotal_minor: int
    discount_minor: int
    discounted_subtotal_minor: int


class CreateCouponRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    discount_type: CouponDiscountType
    discount_value: int = Field(gt=0)
    min_order_minor: int = Field(default=0, ge=0)
    max_discount_minor: int | None = Field(default=None, ge=0)
    max_uses: int | None = Field(default=None, gt=0)
    max_uses_per_user: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    is_active: bool = True

    @field_validator("code")
    @classmethod
    def _normalize_code(cls, value: str) -> str:
        trimmed = value.strip().upper()
        if not trimmed:
            raise ValueError("code must not be blank")
        return trimmed

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _validate_tz(cls, value: datetime | None) -> datetime | None:
        return _require_aware_utc(value)

    @model_validator(mode="after")
    def _validate_coupon_invariants(self) -> "CreateCouponRequest":
        if self.discount_type == CouponDiscountType.PERCENT_BP and self.discount_value > 10_000:
            raise ValueError("percent_bp discount_value must be <= 10000")
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and self.starts_at >= self.ends_at
        ):
            raise ValueError("starts_at must be earlier than ends_at")
        return self


class UpdateCouponRequest(BaseModel):
    is_active: bool | None = None
    max_discount_minor: int | None = Field(default=None, ge=0)
    max_uses: int | None = Field(default=None, gt=0)
    max_uses_per_user: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _validate_tz(cls, value: datetime | None) -> datetime | None:
        return _require_aware_utc(value)

    @model_validator(mode="after")
    def _reject_null_on_non_nullable(self) -> "UpdateCouponRequest":
        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null")
        return self


class CouponResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    discount_type: str
    discount_value: int
    min_order_minor: int
    max_discount_minor: int | None
    max_uses: int | None
    max_uses_per_user: int | None
    used_count: int
    starts_at: datetime | None
    ends_at: datetime | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CouponListResponse(BaseModel):
    items: list[CouponResponse]
    total: int
