"""Order, payment, refund, and idempotency models."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.types import UTCDateTime
from app.models.base import Base, TimestampMixin, enum_check
from app.models.enums import OrderStatus, PaymentStatus, RefundStatus


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_orders_user_idempotency_key"),
        enum_check("status", OrderStatus),
        CheckConstraint("currency = 'INR'", name="currency_inr"),
        CheckConstraint("subtotal_minor >= 0", name="subtotal_minor_non_negative"),
        CheckConstraint("discount_minor >= 0", name="discount_minor_non_negative"),
        CheckConstraint("tax_minor >= 0", name="tax_minor_non_negative"),
        CheckConstraint("shipping_minor >= 0", name="shipping_minor_non_negative"),
        CheckConstraint("total_minor >= 0", name="total_minor_non_negative"),
        CheckConstraint("discount_minor <= subtotal_minor", name="discount_lte_subtotal"),
        CheckConstraint(
            "total_minor = subtotal_minor - discount_minor + tax_minor + shipping_minor",
            name="total_matches_components",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_number: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    cart_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("carts.id", ondelete="SET NULL"),
        nullable=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=OrderStatus.PENDING_PAYMENT.value,
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    subtotal_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tax_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shipping_minor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    shipping_full_name: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    shipping_line1: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )
    shipping_city: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    shipping_state: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    shipping_postal_code: Mapped[str] = mapped_column(
        String(20), nullable=False, default="", server_default=""
    )
    shipping_country: Mapped[str] = mapped_column(
        String(2), nullable=False, default="IN", server_default="IN"
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint("order_id", "product_id", name="uq_order_items_order_product"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_minor >= 0", name="unit_price_minor_non_negative"),
        CheckConstraint(
            "line_total_minor = quantity * unit_price_minor",
            name="line_total_matches_qty_price",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    line_total_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"
    __table_args__ = (
        CheckConstraint(
            "from_status IS NULL OR from_status IN ("
            + ", ".join(f"'{s.value}'" for s in OrderStatus)
            + ")",
            name="from_status_enum",
        ),
        enum_check("to_status", OrderStatus),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class Payment(TimestampMixin, Base):
    __tablename__ = "payments"
    __table_args__ = (
        enum_check("status", PaymentStatus),
        CheckConstraint("amount_minor > 0", name="amount_minor_positive"),
        CheckConstraint("currency = 'INR'", name="currency_inr"),
        Index(
            "uq_payments_succeeded_order",
            "order_id",
            unique=True,
            sqlite_where=text("status = 'succeeded'"),
            postgresql_where=text("status = 'succeeded'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PaymentStatus.INITIATED.value,
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    gateway_charge_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("gateway_charges.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Refund(TimestampMixin, Base):
    __tablename__ = "refunds"
    __table_args__ = (
        UniqueConstraint("order_id", "attempt_number", name="uq_refunds_order_attempt"),
        CheckConstraint("attempt_number >= 1 AND attempt_number <= 3", name="attempt_number_range"),
        enum_check("status", RefundStatus),
        CheckConstraint("amount_minor > 0", name="amount_minor_positive"),
        CheckConstraint("currency = 'INR'", name="currency_inr"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    payment_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RefundStatus.PENDING.value,
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    gateway_refund_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("gateway_refunds.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("scope", "key", name="uq_idempotency_keys_scope_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
