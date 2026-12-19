import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.services.pricing_service import calculate_pricing

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("pricing"),
    pytest.mark.flow("checkout"),
]


def test_pricing_below_and_above_free_shipping_threshold() -> None:
    settings = Settings(
        demo_tax_rate_bp=1800,
        demo_shipping_minor=9_900,
        free_shipping_threshold_minor=100_000,
    )

    # Below threshold: shipping applied
    below = calculate_pricing(subtotal_minor=50_000, discount_minor=5_000, settings=settings)
    assert below.taxable_minor == 45_000
    assert below.tax_minor == 8_100
    assert below.shipping_minor == 9_900
    assert below.total_minor == 50_000 - 5_000 + 8_100 + 9_900

    # At threshold: free shipping
    at_threshold = calculate_pricing(
        subtotal_minor=120_000, discount_minor=20_000, settings=settings
    )
    assert at_threshold.taxable_minor == 100_000
    assert at_threshold.tax_minor == 18_000
    assert at_threshold.shipping_minor == 0
    assert at_threshold.total_minor == 118_000


def test_pricing_round_half_up_and_discount_clamping() -> None:
    settings = Settings(
        demo_tax_rate_bp=1800,
        demo_shipping_minor=0,
        free_shipping_threshold_minor=0,
    )
    # 125 * 1800 / 10000 = 22.5 -> rounds half up to 23
    rounded = calculate_pricing(subtotal_minor=125, settings=settings)
    assert rounded.tax_minor == 23
    assert rounded.total_minor == 148

    # Discount larger than subtotal is clamped to subtotal
    clamped = calculate_pricing(subtotal_minor=10_000, discount_minor=25_000, settings=settings)
    assert clamped.discount_minor == 10_000
    assert clamped.taxable_minor == 0
    assert clamped.tax_minor == 0
    assert clamped.shipping_minor == 0
    assert clamped.total_minor == 0


def test_pricing_rejects_negative_or_invalid_inputs() -> None:
    with pytest.raises(AppError) as exc:
        calculate_pricing(subtotal_minor=-1)
    assert exc.value.code == "INVALID_SUBTOTAL"

    with pytest.raises(AppError) as exc:
        calculate_pricing(subtotal_minor=1_000, discount_minor=-5)
    assert exc.value.code == "INVALID_DISCOUNT"

    with pytest.raises(AppError) as exc:
        calculate_pricing(subtotal_minor=1_000, shipping_minor_override=-1)
    assert exc.value.code == "INVALID_SHIPPING"
