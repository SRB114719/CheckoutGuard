"""Mock gateway models: gateway_charges and gateway_refunds."""

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, enum_check
from app.models.enums import GatewayChargeStatus, GatewayRefundStatus


class GatewayCharge(TimestampMixin, Base):
    __tablename__ = "gateway_charges"
    __table_args__ = (
        enum_check("status", GatewayChargeStatus),
        CheckConstraint("amount_minor > 0", name="amount_minor_positive"),
        CheckConstraint("currency = 'INR'", name="currency_inr"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gateway_ref: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=GatewayChargeStatus.PENDING.value,
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class GatewayRefund(TimestampMixin, Base):
    __tablename__ = "gateway_refunds"
    __table_args__ = (
        enum_check("status", GatewayRefundStatus),
        CheckConstraint("amount_minor > 0", name="amount_minor_positive"),
        CheckConstraint("currency = 'INR'", name="currency_inr"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gateway_charge_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("gateway_charges.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    gateway_ref: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=GatewayRefundStatus.PENDING.value,
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
