"""ORM models package.

Importing this package registers all 18 tables on ``Base.metadata``.
"""

from app.models.base import Base
from app.models.cart import Cart, CartItem
from app.models.catalogue import Category, Inventory, Product, StockMovement
from app.models.coupons import Coupon, CouponRedemption
from app.models.gateway import GatewayCharge, GatewayRefund
from app.models.identity import Session, User
from app.models.orders import (
    IdempotencyKey,
    Order,
    OrderItem,
    OrderStatusHistory,
    Payment,
    Refund,
)

__all__ = [
    "Base",
    "Cart",
    "CartItem",
    "Category",
    "Coupon",
    "CouponRedemption",
    "GatewayCharge",
    "GatewayRefund",
    "IdempotencyKey",
    "Inventory",
    "Order",
    "OrderItem",
    "OrderStatusHistory",
    "Payment",
    "Product",
    "Refund",
    "Session",
    "StockMovement",
    "User",
]
