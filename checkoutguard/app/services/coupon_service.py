"""Coupon validation, discount calculation, and redemption lifecycle service."""

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.core.money import apply_basis_points
from app.models.coupons import Coupon, CouponRedemption
from app.models.enums import CouponDiscountType, CouponRedemptionStatus
from app.schemas.coupon import (
    CouponListResponse,
    CouponResponse,
    CreateCouponRequest,
    UpdateCouponRequest,
)

ACTIVE_REDEMPTION_STATUSES: tuple[str, ...] = (
    CouponRedemptionStatus.RESERVED.value,
    CouponRedemptionStatus.CONSUMED.value,
)


def normalize_coupon_code(code: str) -> str:
    """Normalize coupon codes consistently."""
    return code.strip().upper()


def calculate_discount_minor(coupon: Coupon, subtotal_minor: int) -> int:
    """Compute coupon discount in minor units using Decimal/ROUND_HALF_UP for percent_bp."""
    if subtotal_minor < 0:
        raise AppError(
            "Subtotal must not be negative.",
            code="INVALID_SUBTOTAL",
            status_code=422,
        )

    if coupon.discount_type == CouponDiscountType.PERCENT_BP.value:
        if not 0 <= coupon.discount_value <= 10_000:
            raise AppError(
                "Coupon percentage must be between 0 and 10000 basis points.",
                code="INVALID_COUPON_CONFIG",
                status_code=422,
            )
        discount = apply_basis_points(subtotal_minor, coupon.discount_value)
    elif coupon.discount_type == CouponDiscountType.FIXED_MINOR.value:
        if coupon.discount_value < 0:
            raise AppError(
                "Fixed coupon discount must not be negative.",
                code="INVALID_COUPON_CONFIG",
                status_code=422,
            )
        discount = coupon.discount_value
    else:
        raise AppError(
            "Unsupported coupon discount type.",
            code="INVALID_COUPON_CONFIG",
            status_code=422,
        )

    if coupon.max_discount_minor is not None:
        discount = min(discount, coupon.max_discount_minor)

    return max(0, min(discount, subtotal_minor))


def validate_coupon(
    db: Session,
    clock: Clock,
    *,
    code: str,
    user_id: int,
    subtotal_minor: int,
) -> tuple[Coupon, int]:
    """Validate a coupon against time window, minimum order, global and per-user limits."""
    normalized = normalize_coupon_code(code)
    coupon = db.scalar(select(Coupon).where(Coupon.code == normalized))
    if coupon is None:
        raise AppError(
            "Coupon not found.",
            code="COUPON_NOT_FOUND",
            status_code=404,
        )

    if not coupon.is_active:
        raise AppError(
            "Coupon is not active.",
            code="COUPON_INACTIVE",
            status_code=400,
        )

    now = clock.now()
    if coupon.starts_at is not None and now < coupon.starts_at:
        raise AppError(
            "Coupon is not yet active.",
            code="COUPON_NOT_STARTED",
            status_code=400,
        )
    if coupon.ends_at is not None and now >= coupon.ends_at:
        raise AppError(
            "Coupon has expired.",
            code="COUPON_EXPIRED",
            status_code=400,
        )

    if subtotal_minor < coupon.min_order_minor:
        raise AppError(
            "Order subtotal does not meet the coupon minimum.",
            code="COUPON_MIN_ORDER_NOT_MET",
            status_code=400,
        )

    if coupon.max_uses is not None and coupon.used_count >= coupon.max_uses:
        raise AppError(
            "Coupon usage limit has been reached.",
            code="COUPON_USAGE_LIMIT_REACHED",
            status_code=409,
        )

    if coupon.max_uses_per_user is not None:
        user_uses = db.scalar(
            select(func.count(CouponRedemption.id)).where(
                CouponRedemption.coupon_id == coupon.id,
                CouponRedemption.user_id == user_id,
                CouponRedemption.status.in_(ACTIVE_REDEMPTION_STATUSES),
            )
        )
        if int(user_uses or 0) >= coupon.max_uses_per_user:
            raise AppError(
                "Per-user coupon usage limit has been reached.",
                code="COUPON_USER_LIMIT_REACHED",
                status_code=409,
            )

    discount_minor = calculate_discount_minor(coupon, subtotal_minor)
    return coupon, discount_minor


def reserve_coupon(
    db: Session,
    clock: Clock,
    *,
    code: str,
    user_id: int,
    order_id: int,
    subtotal_minor: int,
    commit: bool = True,
) -> CouponRedemption:
    """Atomically reserve a coupon for an order and increment ``coupons.used_count``."""
    coupon, discount_minor = validate_coupon(
        db,
        clock,
        code=code,
        user_id=user_id,
        subtotal_minor=subtotal_minor,
    )
    now = clock.now()

    redemption = CouponRedemption(
        coupon_id=coupon.id,
        user_id=user_id,
        order_id=order_id,
        status=CouponRedemptionStatus.RESERVED.value,
        discount_minor=discount_minor,
        created_at=now,
        updated_at=now,
    )
    try:
        with db.begin_nested():
            db.add(redemption)
            db.flush()

            inc_result = db.execute(
                update(Coupon)
                .where(
                    Coupon.id == coupon.id,
                    or_(Coupon.max_uses.is_(None), Coupon.used_count < Coupon.max_uses),
                )
                .values(used_count=Coupon.used_count + 1, updated_at=now)
            )
            if inc_result.rowcount == 0:
                raise AppError(
                    "Coupon usage limit has been reached.",
                    code="COUPON_USAGE_LIMIT_REACHED",
                    status_code=409,
                )
    except IntegrityError as exc:
        raise AppError(
            "Coupon is already reserved for this order.",
            code="COUPON_ALREADY_RESERVED",
            status_code=409,
        ) from exc

    if commit:
        db.commit()
    else:
        db.flush()
    return redemption


def consume_coupon(
    db: Session,
    clock: Clock,
    *,
    order_id: int,
    commit: bool = True,
) -> CouponRedemption | None:
    """Transition a ``reserved`` redemption to ``consumed`` conditionally."""
    now = clock.now()
    result = db.execute(
        update(CouponRedemption)
        .where(
            CouponRedemption.order_id == order_id,
            CouponRedemption.status == CouponRedemptionStatus.RESERVED.value,
        )
        .values(status=CouponRedemptionStatus.CONSUMED.value, updated_at=now)
    )
    if result.rowcount == 0:
        return None

    if commit:
        db.commit()
    else:
        db.flush()
    return db.scalar(select(CouponRedemption).where(CouponRedemption.order_id == order_id))


def release_coupon(
    db: Session,
    clock: Clock,
    *,
    order_id: int,
    commit: bool = True,
) -> CouponRedemption | None:
    """Transition a ``reserved`` redemption to ``released`` and decrement ``used_count`` once."""
    now = clock.now()
    redemption = db.scalar(
        select(CouponRedemption).where(
            CouponRedemption.order_id == order_id,
            CouponRedemption.status == CouponRedemptionStatus.RESERVED.value,
        )
    )
    if redemption is None:
        return None

    result = db.execute(
        update(CouponRedemption)
        .where(
            CouponRedemption.order_id == order_id,
            CouponRedemption.status == CouponRedemptionStatus.RESERVED.value,
        )
        .values(status=CouponRedemptionStatus.RELEASED.value, updated_at=now)
    )
    if result.rowcount == 0:
        return None

    db.execute(
        update(Coupon)
        .where(Coupon.id == redemption.coupon_id, Coupon.used_count > 0)
        .values(used_count=Coupon.used_count - 1, updated_at=now)
    )
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(redemption)
    return redemption


def create_coupon_admin(
    db: Session,
    clock: Clock,
    *,
    payload: CreateCouponRequest,
) -> CouponResponse:
    """Create a coupon enforcing uniqueness and database invariants."""
    code = normalize_coupon_code(payload.code)
    existing = db.scalar(select(Coupon).where(Coupon.code == code))
    if existing is not None:
        raise AppError(
            "A coupon with this code already exists.",
            code="COUPON_CONFLICT",
            status_code=409,
        )

    now = clock.now()
    coupon = Coupon(
        code=code,
        discount_type=payload.discount_type.value,
        discount_value=payload.discount_value,
        min_order_minor=payload.min_order_minor,
        max_discount_minor=payload.max_discount_minor,
        max_uses=payload.max_uses,
        max_uses_per_user=payload.max_uses_per_user,
        used_count=0,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        is_active=payload.is_active,
        created_at=now,
        updated_at=now,
    )
    db.add(coupon)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "A coupon with this code already exists.",
            code="COUPON_CONFLICT",
            status_code=409,
        ) from exc

    db.commit()
    db.refresh(coupon)
    return CouponResponse.model_validate(coupon)


def list_coupons_admin(db: Session) -> CouponListResponse:
    """Return all coupons (active and inactive) ordered by ID."""
    coupons = db.scalars(select(Coupon).order_by(Coupon.id.asc())).all()
    items = [CouponResponse.model_validate(c) for c in coupons]
    return CouponListResponse(items=items, total=len(items))


def update_coupon_admin(
    db: Session,
    clock: Clock,
    *,
    coupon_id: int,
    payload: UpdateCouponRequest,
) -> CouponResponse:
    """Partially update a coupon using ``model_fields_set``."""
    coupon = db.get(Coupon, coupon_id)
    if coupon is None:
        raise AppError("Coupon not found.", code="COUPON_NOT_FOUND", status_code=404)

    fields_set = payload.model_fields_set
    if "is_active" in fields_set:
        assert payload.is_active is not None
        coupon.is_active = payload.is_active
    if "max_discount_minor" in fields_set:
        coupon.max_discount_minor = payload.max_discount_minor
    if "max_uses" in fields_set:
        if payload.max_uses is not None and payload.max_uses < coupon.used_count:
            raise AppError(
                "max_uses cannot be set below current used_count.",
                code="INVALID_COUPON_UPDATE",
                status_code=422,
            )
        coupon.max_uses = payload.max_uses
    if "max_uses_per_user" in fields_set:
        coupon.max_uses_per_user = payload.max_uses_per_user
    if "starts_at" in fields_set:
        coupon.starts_at = payload.starts_at
    if "ends_at" in fields_set:
        coupon.ends_at = payload.ends_at

    if (
        coupon.starts_at is not None
        and coupon.ends_at is not None
        and coupon.starts_at >= coupon.ends_at
    ):
        db.rollback()
        raise AppError(
            "starts_at must be earlier than ends_at.",
            code="INVALID_COUPON_UPDATE",
            status_code=422,
        )

    coupon.updated_at = clock.now()
    db.commit()
    db.refresh(coupon)
    return CouponResponse.model_validate(coupon)
