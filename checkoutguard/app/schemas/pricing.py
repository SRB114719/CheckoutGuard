"""Pricing breakdown schema."""

from pydantic import BaseModel


class PricingBreakdown(BaseModel):
    currency: str
    subtotal_minor: int
    discount_minor: int
    taxable_minor: int
    tax_minor: int
    shipping_minor: int
    total_minor: int
