"""Pricing and order totals calculation in integer minor units (INR paise)."""

from app.core.config import Settings
from app.core.errors import AppError
from app.core.money import apply_basis_points
from app.schemas.pricing import PricingBreakdown


def calculate_shipping_minor(
    discounted_subtotal_minor: int,
    *,
    demo_shipping_minor: int,
    free_shipping_threshold_minor: int,
) -> int:
    """Compute shipping fee in minor units (free at or above threshold, or for zero subtotal)."""
    if discounted_subtotal_minor <= 0:
        return 0
    if discounted_subtotal_minor >= free_shipping_threshold_minor:
        return 0
    return demo_shipping_minor


def calculate_pricing(
    *,
    subtotal_minor: int,
    discount_minor: int = 0,
    settings: Settings | None = None,
    shipping_minor_override: int | None = None,
) -> PricingBreakdown:
    """Compute order totals satisfying ``total = subtotal - discount + tax + shipping``."""
    if (
        isinstance(subtotal_minor, bool)
        or not isinstance(subtotal_minor, int)
        or subtotal_minor < 0
    ):
        raise AppError(
            "Subtotal must be a non-negative integer.",
            code="INVALID_SUBTOTAL",
            status_code=422,
        )
    if (
        isinstance(discount_minor, bool)
        or not isinstance(discount_minor, int)
        or discount_minor < 0
    ):
        raise AppError(
            "Discount must be a non-negative integer.",
            code="INVALID_DISCOUNT",
            status_code=422,
        )

    active_settings = settings or Settings()
    clamped_discount = min(discount_minor, subtotal_minor)
    taxable_minor = subtotal_minor - clamped_discount
    tax_minor = apply_basis_points(taxable_minor, active_settings.demo_tax_rate_bp)

    if shipping_minor_override is not None:
        if (
            isinstance(shipping_minor_override, bool)
            or not isinstance(shipping_minor_override, int)
            or shipping_minor_override < 0
        ):
            raise AppError(
                "Shipping must be a non-negative integer.",
                code="INVALID_SHIPPING",
                status_code=422,
            )
        shipping_minor = shipping_minor_override
    else:
        shipping_minor = calculate_shipping_minor(
            taxable_minor,
            demo_shipping_minor=active_settings.demo_shipping_minor,
            free_shipping_threshold_minor=active_settings.free_shipping_threshold_minor,
        )

    total_minor = subtotal_minor - clamped_discount + tax_minor + shipping_minor
    return PricingBreakdown(
        currency=active_settings.currency,
        subtotal_minor=subtotal_minor,
        discount_minor=clamped_discount,
        taxable_minor=taxable_minor,
        tax_minor=tax_minor,
        shipping_minor=shipping_minor,
        total_minor=total_minor,
    )
