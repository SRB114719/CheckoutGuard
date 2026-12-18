"""Order query and response serialization service."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.enums import OrderStatus
from app.models.orders import Order, OrderItem, OrderStatusHistory, Payment, Refund
from app.schemas.order import (
    OrderItemResponse,
    OrderListResponse,
    OrderResponse,
    OrderStatusHistoryResponse,
    PaymentSummaryResponse,
    RefundSummaryResponse,
    ShippingAddressResponse,
)


def build_order_response(db: Session, order: Order) -> OrderResponse:
    """Assemble a full ``OrderResponse`` including items, payment, refunds, and history."""
    items = db.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id.asc())
    ).all()
    payment = db.scalar(
        select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())
    )
    refunds = db.scalars(
        select(Refund).where(Refund.order_id == order.id).order_by(Refund.attempt_number.asc())
    ).all()
    history = db.scalars(
        select(OrderStatusHistory)
        .where(OrderStatusHistory.order_id == order.id)
        .order_by(OrderStatusHistory.id.asc())
    ).all()

    return OrderResponse(
        id=order.id,
        order_number=order.order_number,
        user_id=order.user_id,
        status=order.status,
        currency=order.currency,
        subtotal_minor=order.subtotal_minor,
        discount_minor=order.discount_minor,
        tax_minor=order.tax_minor,
        shipping_minor=order.shipping_minor,
        total_minor=order.total_minor,
        shipping_address=ShippingAddressResponse(
            full_name=order.shipping_full_name,
            line1=order.shipping_line1,
            city=order.shipping_city,
            state=order.shipping_state,
            postal_code=order.shipping_postal_code,
            country=order.shipping_country,
        ),
        items=[OrderItemResponse.model_validate(item) for item in items],
        payment=PaymentSummaryResponse.model_validate(payment) if payment is not None else None,
        refunds=[RefundSummaryResponse.model_validate(ref) for ref in refunds],
        status_history=[OrderStatusHistoryResponse.model_validate(entry) for entry in history],
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def list_user_orders(db: Session, *, user_id: int) -> OrderListResponse:
    """Return all orders belonging to ``user_id``, newest first."""
    orders = db.scalars(
        select(Order).where(Order.user_id == user_id).order_by(Order.id.desc())
    ).all()
    items = [build_order_response(db, order) for order in orders]
    return OrderListResponse(items=items, total=len(items))


def get_user_order(db: Session, *, user_id: int, order_id: int) -> OrderResponse:
    """Return a single order owned by ``user_id`` or raise 404."""
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))
    if order is None:
        raise AppError(
            "Order not found.",
            code="ORDER_NOT_FOUND",
            status_code=404,
        )
    return build_order_response(db, order)


def list_orders_admin(
    db: Session,
    *,
    status: str | None = None,
    user_id: int | None = None,
) -> OrderListResponse:
    """Return orders across all users with optional status and user_id filters."""
    stmt = select(Order).order_by(Order.id.desc())
    if status is not None:
        allowed = {member.value for member in OrderStatus}
        if status not in allowed:
            raise AppError(
                f"Invalid order status '{status}'.",
                code="INVALID_ORDER_STATUS",
                status_code=422,
            )
        stmt = stmt.where(Order.status == status)
    if user_id is not None:
        stmt = stmt.where(Order.user_id == user_id)

    orders = db.scalars(stmt).all()
    items = [build_order_response(db, order) for order in orders]
    return OrderListResponse(items=items, total=len(items))


def get_order_admin(db: Session, *, order_id: int) -> OrderResponse:
    """Return any user's order by ID for admin inspection."""
    order = db.get(Order, order_id)
    if order is None:
        raise AppError(
            "Order not found.",
            code="ORDER_NOT_FOUND",
            status_code=404,
        )
    return build_order_response(db, order)
