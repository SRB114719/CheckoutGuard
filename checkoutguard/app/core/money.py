"""Money helpers.

Rule of the codebase: money is stored and passed around as integer minor units (paise for
INR). ``Decimal`` is used for calculations. ``float`` is never accepted.

Rounding is ROUND_HALF_UP: exact halves round away from zero.
"""

from decimal import ROUND_HALF_UP, Context, Decimal

MINOR_UNIT_EXPONENT = 2  # INR: 100 paise = 1 rupee

_CONTEXT = Context(prec=38)
_MAJOR_QUANTUM = Decimal(1).scaleb(-MINOR_UNIT_EXPONENT)  # Decimal("0.01")
_WHOLE = Decimal(1)
_BASIS_POINTS_DENOMINATOR = Decimal(10_000)


def _require_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    return value


def minor_to_decimal(minor: int) -> Decimal:
    """Convert integer minor units (paise) to a Decimal amount in major units (rupees)."""
    return Decimal(_require_int(minor, "minor")).scaleb(-MINOR_UNIT_EXPONENT)


def decimal_to_minor(amount: Decimal) -> int:
    """Convert a Decimal amount in major units to integer minor units, rounding half up."""
    if not isinstance(amount, Decimal):
        raise TypeError(f"amount must be a Decimal, got {type(amount).__name__}")
    if not amount.is_finite():
        raise ValueError("amount must be finite")
    rounded = amount.quantize(_MAJOR_QUANTUM, rounding=ROUND_HALF_UP, context=_CONTEXT)
    return int(rounded.scaleb(MINOR_UNIT_EXPONENT))


def apply_basis_points(amount_minor: int, basis_points: int) -> int:
    """Return ``amount_minor * basis_points / 10000`` rounded half up to whole minor units.

    Used for percentage discounts and the demo tax rate. 10000 basis points is 100%.
    """
    _require_int(amount_minor, "amount_minor")
    _require_int(basis_points, "basis_points")
    if amount_minor < 0:
        raise ValueError("amount_minor must not be negative")
    if not 0 <= basis_points <= 10_000:
        raise ValueError("basis_points must be between 0 and 10000")
    exact = Decimal(amount_minor) * basis_points / _BASIS_POINTS_DENOMINATOR
    return int(exact.quantize(_WHOLE, rounding=ROUND_HALF_UP, context=_CONTEXT))
