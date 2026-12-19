"""Deterministic test data factories and authenticated client helpers."""

from tests.factories.builders import (
    AuthSessionHelper,
    FactorySequence,
    login_as,
    make_address_payload,
    make_category,
    make_coupon,
    make_product_with_stock,
    make_user,
)

__all__ = [
    "AuthSessionHelper",
    "FactorySequence",
    "login_as",
    "make_address_payload",
    "make_category",
    "make_coupon",
    "make_product_with_stock",
    "make_user",
]
