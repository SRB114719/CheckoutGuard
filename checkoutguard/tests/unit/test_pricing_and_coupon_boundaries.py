"""Boundary and rounding tests for integer minor-unit pricing and coupon validation."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.clock import FixedClock
from app.core.config import Settings
from app.core.errors import AppError
from app.models.coupons import Coupon
from app.models.enums import CouponDiscountType
from app.services.coupon_service import calculate_discount_minor, validate_coupon
from app.services.pricing_service import calculate_pricing
from tests.factories import make_coupon, make_user

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("pricing"),
    pytest.mark.flow("checkout"),
]


@pytest.mark.parametrize(
    ("taxable_minor", "tax_rate_bp", "expected_tax_minor"),
    [
        (0, 1800, 0),
        (25, 1800, 5),  # 4.5 -> 5 (ROUND_HALF_UP)
        (24, 1800, 4),  # 4.32 -> 4
        (75, 1800, 14),  # 13.5 -> 14
        (125, 1800, 23),  # 22.5 -> 23
        (10, 500, 1),  # 0.5 -> 1
        (30, 500, 2),  # 1.5 -> 2
        (99_999, 1800, 18_000),  # 17999.82 -> 18000
    ],
)
def test_tax_round_half_up_exact_boundaries(
    taxable_minor: int,
    tax_rate_bp: int,
    expected_tax_minor: int,
) -> None:
    settings = Settings(
        demo_tax_rate_bp=tax_rate_bp,
        demo_shipping_minor=0,
        free_shipping_threshold_minor=0,
    )
    breakdown = calculate_pricing(subtotal_minor=taxable_minor, settings=settings)
    assert breakdown.tax_minor == expected_tax_minor
    assert breakdown.total_minor == taxable_minor + expected_tax_minor


def test_tax_and_free_shipping_apply_to_discounted_subtotal() -> None:
    settings = Settings(
        demo_tax_rate_bp=1800,
        demo_shipping_minor=9_900,
        free_shipping_threshold_minor=100_000,
    )

    # Raw subtotal is 110_000 (>= 100_000), but 10_001 discount drops taxable to 99_999:
    # must charge shipping (9_900) and compute tax on 99_999 (not 110_000).
    just_below = calculate_pricing(
        subtotal_minor=110_000,
        discount_minor=10_001,
        settings=settings,
    )
    assert just_below.taxable_minor == 99_999
    assert just_below.tax_minor == 18_000
    assert just_below.shipping_minor == 9_900
    assert just_below.total_minor == 110_000 - 10_001 + 18_000 + 9_900

    # Discount of 10_000 leaves taxable at exact 100_000 threshold -> free shipping (0)
    at_threshold = calculate_pricing(
        subtotal_minor=110_000,
        discount_minor=10_000,
        settings=settings,
    )
    assert at_threshold.taxable_minor == 100_000
    assert at_threshold.tax_minor == 18_000
    assert at_threshold.shipping_minor == 0
    assert at_threshold.total_minor == 118_000


@pytest.mark.area("coupons")
@pytest.mark.parametrize(
    ("discount_type", "discount_value", "max_cap", "subtotal", "expected_discount"),
    [
        ("percent_bp", 0, None, 50_000, 0),
        ("percent_bp", 1, None, 50_000, 5),  # 0.01% of 50_000 = 5
        ("percent_bp", 1_250, None, 100, 13),  # 12.5 -> 13 (ROUND_HALF_UP)
        ("percent_bp", 2_000, 15_000, 100_000, 15_000),  # capped at max_discount_minor
        ("percent_bp", 2_000, 20_000, 100_000, 20_000),  # exact tie with cap
        ("percent_bp", 10_000, None, 79_900, 79_900),  # 100% off
        ("fixed_minor", 25_000, None, 80_000, 25_000),
        ("fixed_minor", 25_000, None, 25_000, 25_000),  # exact tie with subtotal
        ("fixed_minor", 25_000, None, 12_000, 12_000),  # clamped to subtotal
    ],
)
def test_coupon_discount_minor_boundary_matrix(
    discount_type: str,
    discount_value: int,
    max_cap: int | None,
    subtotal: int,
    expected_discount: int,
) -> None:
    coupon = Coupon(
        code="MATRIX",
        discount_type=discount_type,
        discount_value=discount_value,
        max_discount_minor=max_cap,
    )
    assert calculate_discount_minor(coupon, subtotal) == expected_discount


@pytest.mark.area("coupons")
def test_coupon_clock_and_min_order_exact_boundaries(migrated_env) -> None:
    _, app, _, _ = migrated_env
    t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
    starts = t0 + timedelta(minutes=10)
    ends = t0 + timedelta(minutes=30)
    clock = FixedClock(starts - timedelta(microseconds=1))

    with app.state.session_factory() as db:
        user = make_user(db, clock, seq=1)
        make_coupon(
            db,
            clock,
            code="WINDOW10",
            discount_type=CouponDiscountType.PERCENT_BP,
            discount_value=1_000,
            min_order_minor=50_000,
            starts_at=starts,
            ends_at=ends,
        )
        db.commit()

        # 1 microsecond before starts_at -> COUPON_NOT_STARTED
        with pytest.raises(AppError) as early:
            validate_coupon(db, clock, code="WINDOW10", user_id=user.id, subtotal_minor=50_000)
        assert early.value.code == "COUPON_NOT_STARTED"

        # Exact starts_at -> valid; 1 paise below min_order_minor -> COUPON_MIN_ORDER_NOT_MET
        clock.advance(timedelta(microseconds=1))
        with pytest.raises(AppError) as low_sub:
            validate_coupon(db, clock, code="WINDOW10", user_id=user.id, subtotal_minor=49_999)
        assert low_sub.value.code == "COUPON_MIN_ORDER_NOT_MET"

        _, discount = validate_coupon(
            db, clock, code="WINDOW10", user_id=user.id, subtotal_minor=50_000
        )
        assert discount == 5_000

        # 1 microsecond before ends_at -> still valid
        clock.advance((ends - starts) - timedelta(microseconds=1))
        _, discount_before_end = validate_coupon(
            db, clock, code="WINDOW10", user_id=user.id, subtotal_minor=50_000
        )
        assert discount_before_end == 5_000

        # Exact ends_at (now == ends_at) -> COUPON_EXPIRED
        clock.advance(timedelta(microseconds=1))
        with pytest.raises(AppError) as expired:
            validate_coupon(db, clock, code="WINDOW10", user_id=user.id, subtotal_minor=50_000)
        assert expired.value.code == "COUPON_EXPIRED"
