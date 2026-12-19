from decimal import Decimal

import pytest

from app.core.money import apply_basis_points, decimal_to_minor, minor_to_decimal

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("pricing"),
    pytest.mark.flow("checkout"),
]


class TestMinorToDecimal:
    @pytest.mark.parametrize(
        ("minor", "expected"),
        [
            (0, Decimal("0.00")),
            (1, Decimal("0.01")),
            (12345, Decimal("123.45")),
            (-5, Decimal("-0.05")),
        ],
    )
    def test_converts(self, minor, expected):
        assert minor_to_decimal(minor) == expected

    @pytest.mark.parametrize("bad", [1.5, "100", True, None, Decimal("1")])
    def test_rejects_non_int(self, bad):
        with pytest.raises(TypeError):
            minor_to_decimal(bad)


class TestDecimalToMinor:
    @pytest.mark.parametrize(
        ("amount", "expected"),
        [
            (Decimal("0"), 0),
            (Decimal("123.45"), 12345),
            (Decimal("0.004"), 0),
            (Decimal("0.005"), 1),  # exact half rounds up
            (Decimal("0.015"), 2),
            (Decimal("1.005"), 101),  # a float would give 100: why floats are banned
            (Decimal("-0.005"), -1),  # half-up rounds away from zero
        ],
    )
    def test_rounds_half_up(self, amount, expected):
        assert decimal_to_minor(amount) == expected

    @pytest.mark.parametrize("bad", [1.5, 100, "1.00", None])
    def test_rejects_non_decimal(self, bad):
        with pytest.raises(TypeError):
            decimal_to_minor(bad)

    @pytest.mark.parametrize("bad", [Decimal("NaN"), Decimal("Infinity")])
    def test_rejects_non_finite(self, bad):
        with pytest.raises(ValueError):
            decimal_to_minor(bad)

    @pytest.mark.parametrize("minor", [0, 1, 99, 100, 101, 999_999_999_999])
    def test_round_trips_with_minor_to_decimal(self, minor):
        assert decimal_to_minor(minor_to_decimal(minor)) == minor


class TestApplyBasisPoints:
    @pytest.mark.parametrize(
        ("amount", "bp", "expected"),
        [
            (10_000, 1800, 1800),
            (999, 1800, 180),  # 179.82 rounds to 180
            (5, 1800, 1),  # 0.9 rounds to 1
            (25, 200, 1),  # exactly 0.5 rounds half up
            (24, 200, 0),  # 0.48 rounds down
            (12_345, 0, 0),
            (12_345, 10_000, 12_345),
            (0, 1800, 0),
        ],
    )
    def test_calculates(self, amount, bp, expected):
        assert apply_basis_points(amount, bp) == expected

    def test_rejects_negative_amount(self):
        with pytest.raises(ValueError):
            apply_basis_points(-1, 1800)

    @pytest.mark.parametrize("bp", [-1, 10_001])
    def test_rejects_out_of_range_basis_points(self, bp):
        with pytest.raises(ValueError):
            apply_basis_points(100, bp)

    @pytest.mark.parametrize(("amount", "bp"), [(1.5, 100), (100, 1.5), (True, 100), (100, True)])
    def test_rejects_non_int(self, amount, bp):
        with pytest.raises(TypeError):
            apply_basis_points(amount, bp)
