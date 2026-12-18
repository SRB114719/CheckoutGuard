"""Payment gateway protocol and SQL-backed MockPaymentGateway."""

from typing import Protocol

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.models.enums import GatewayChargeStatus, GatewayRefundStatus
from app.models.gateway import GatewayCharge, GatewayRefund


class GatewayTimeoutError(AppError):
    """Raised when the payment gateway times out and leaves the outcome indeterminate."""

    def __init__(
        self,
        message: str,
        *,
        gateway_ref: str,
        record_id: int,
    ) -> None:
        super().__init__(
            message,
            code="GATEWAY_TIMEOUT",
            status_code=504,
            details={"gateway_ref": gateway_ref, "record_id": record_id},
        )
        self.gateway_ref = gateway_ref
        self.record_id = record_id


class PaymentGateway(Protocol):
    def charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayCharge: ...

    def void_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        reason: str | None = None,
        create_tombstone_if_missing: bool = False,
        tombstone_amount_minor: int | None = None,
        currency: str = "INR",
        commit: bool = True,
    ) -> GatewayCharge: ...

    def refund_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_charge_id: int,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayRefund: ...

    def get_charge(self, db: Session, *, gateway_ref: str) -> GatewayCharge | None: ...

    def get_refund(self, db: Session, *, gateway_ref: str) -> GatewayRefund | None: ...


def _validate_amount_and_currency(amount_minor: int, currency: str) -> None:
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor <= 0:
        raise AppError(
            "Gateway amount must be a positive integer.",
            code="INVALID_AMOUNT",
            status_code=422,
        )
    if currency != "INR":
        raise AppError(
            "Unsupported currency; only INR is supported.",
            code="UNSUPPORTED_CURRENCY",
            status_code=422,
        )


class MockPaymentGateway:
    """Deterministic, SQL-backed mock payment gateway for local dev and QA tests."""

    def get_charge(self, db: Session, *, gateway_ref: str) -> GatewayCharge | None:
        return db.scalar(select(GatewayCharge).where(GatewayCharge.gateway_ref == gateway_ref))

    def get_refund(self, db: Session, *, gateway_ref: str) -> GatewayRefund | None:
        return db.scalar(select(GatewayRefund).where(GatewayRefund.gateway_ref == gateway_ref))

    def charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayCharge:
        """Create or idempotently replay a charge in ``gateway_charges``."""
        _validate_amount_and_currency(amount_minor, currency)

        existing = self.get_charge(db, gateway_ref=gateway_ref)
        if existing is not None:
            if existing.amount_minor != amount_minor or existing.currency != currency:
                raise AppError(
                    "Gateway charge reference already exists with a different amount or currency.",
                    code="GATEWAY_REF_CONFLICT",
                    status_code=409,
                )
            return existing

        timed_out = False
        if outcome == "succeeded":
            status_val = GatewayChargeStatus.SUCCEEDED.value
            reason = None
        elif outcome == "failed":
            status_val = GatewayChargeStatus.FAILED.value
            reason = failure_reason or "Card declined"
        elif outcome == "pending":
            status_val = GatewayChargeStatus.PENDING.value
            reason = failure_reason
        elif outcome == "timeout":
            # gateway_charges.status is strictly ('pending', 'succeeded', 'failed', 'voided').
            # A simulated timeout persists 'pending' and raises GatewayTimeoutError.
            status_val = GatewayChargeStatus.PENDING.value
            reason = failure_reason or "Simulated gateway charge timeout"
            timed_out = True
        else:
            raise AppError(
                f"Unsupported charge outcome: {outcome}",
                code="INVALID_GATEWAY_OUTCOME",
                status_code=422,
            )

        now = clock.now()
        charge = GatewayCharge(
            gateway_ref=gateway_ref,
            status=status_val,
            amount_minor=amount_minor,
            currency=currency,
            failure_reason=reason,
            created_at=now,
            updated_at=now,
        )
        try:
            with db.begin_nested():
                db.add(charge)
                db.flush()
        except IntegrityError as exc:
            existing = self.get_charge(db, gateway_ref=gateway_ref)
            if existing is None:
                raise
            if existing.amount_minor != amount_minor or existing.currency != currency:
                raise AppError(
                    "Gateway charge reference already exists with a different amount or currency.",
                    code="GATEWAY_REF_CONFLICT",
                    status_code=409,
                ) from exc
            return existing

        if commit:
            db.commit()
        else:
            db.flush()

        if timed_out:
            raise GatewayTimeoutError(
                "Payment gateway timed out while processing charge.",
                gateway_ref=charge.gateway_ref,
                record_id=charge.id,
            )
        return charge

    def void_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        reason: str | None = None,
        create_tombstone_if_missing: bool = False,
        tombstone_amount_minor: int | None = None,
        currency: str = "INR",
        commit: bool = True,
    ) -> GatewayCharge:
        """Mark a ``pending`` charge as ``voided`` (or write a voided tombstone if missing)."""
        charge = self.get_charge(db, gateway_ref=gateway_ref)
        now = clock.now()
        if charge is None:
            if not create_tombstone_if_missing:
                raise AppError(
                    "Gateway charge not found.",
                    code="GATEWAY_CHARGE_NOT_FOUND",
                    status_code=404,
                )
            if tombstone_amount_minor is None:
                raise AppError(
                    "tombstone_amount_minor is required when creating a voided tombstone.",
                    code="INVALID_AMOUNT",
                    status_code=422,
                )
            _validate_amount_and_currency(tombstone_amount_minor, currency)
            tombstone = GatewayCharge(
                gateway_ref=gateway_ref,
                status=GatewayChargeStatus.VOIDED.value,
                amount_minor=tombstone_amount_minor,
                currency=currency,
                failure_reason=reason or "Voided tombstone",
                created_at=now,
                updated_at=now,
            )
            try:
                with db.begin_nested():
                    db.add(tombstone)
                    db.flush()
            except IntegrityError:
                charge = self.get_charge(db, gateway_ref=gateway_ref)
                if charge is None:
                    raise
            else:
                if commit:
                    db.commit()
                else:
                    db.flush()
                return tombstone

        assert charge is not None
        if charge.status == GatewayChargeStatus.VOIDED.value:
            return charge

        result = db.execute(
            update(GatewayCharge)
            .where(
                GatewayCharge.id == charge.id,
                GatewayCharge.status == GatewayChargeStatus.PENDING.value,
            )
            .values(
                status=GatewayChargeStatus.VOIDED.value,
                failure_reason=reason or "Voided by merchant",
                updated_at=now,
            )
        )
        if result.rowcount == 0:
            raise AppError(
                "Only pending gateway charges can be voided.",
                code="GATEWAY_CHARGE_NOT_VOIDABLE",
                status_code=409,
            )

        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(charge)
        return charge

    def settle_pending_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        succeed: bool = True,
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayCharge:
        """Transition a ``pending`` charge to ``succeeded`` or ``failed`` (blocked if voided)."""
        charge = self.get_charge(db, gateway_ref=gateway_ref)
        if charge is None:
            raise AppError(
                "Gateway charge not found.",
                code="GATEWAY_CHARGE_NOT_FOUND",
                status_code=404,
            )

        now = clock.now()
        next_status = (
            GatewayChargeStatus.SUCCEEDED.value if succeed else GatewayChargeStatus.FAILED.value
        )
        next_reason = None if succeed else (failure_reason or "Settlement failed")
        result = db.execute(
            update(GatewayCharge)
            .where(
                GatewayCharge.id == charge.id,
                GatewayCharge.status == GatewayChargeStatus.PENDING.value,
            )
            .values(status=next_status, failure_reason=next_reason, updated_at=now)
        )
        if result.rowcount == 0:
            raise AppError(
                "Gateway charge is no longer pending.",
                code="GATEWAY_CHARGE_NOT_PENDING",
                status_code=409,
            )

        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(charge)
        return charge

    def refund_charge(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_charge_id: int,
        gateway_ref: str,
        amount_minor: int,
        currency: str = "INR",
        outcome: str = "succeeded",
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayRefund:
        """Create or idempotently replay a refund in ``gateway_refunds``."""
        _validate_amount_and_currency(amount_minor, currency)

        existing = self.get_refund(db, gateway_ref=gateway_ref)
        if existing is not None:
            if (
                existing.gateway_charge_id != gateway_charge_id
                or existing.amount_minor != amount_minor
                or existing.currency != currency
            ):
                raise AppError(
                    "Gateway refund reference already exists with different parameters.",
                    code="GATEWAY_REF_CONFLICT",
                    status_code=409,
                )
            return existing

        charge = db.get(GatewayCharge, gateway_charge_id)
        if charge is None:
            raise AppError(
                "Gateway charge not found.",
                code="GATEWAY_CHARGE_NOT_FOUND",
                status_code=404,
            )
        if charge.status != GatewayChargeStatus.SUCCEEDED.value:
            raise AppError(
                "Only succeeded gateway charges can be refunded.",
                code="CHARGE_NOT_REFUNDABLE",
                status_code=409,
            )

        existing_non_failed_sum = db.scalar(
            select(func.coalesce(func.sum(GatewayRefund.amount_minor), 0)).where(
                GatewayRefund.gateway_charge_id == charge.id,
                GatewayRefund.status != GatewayRefundStatus.FAILED.value,
            )
        )
        if int(existing_non_failed_sum or 0) + amount_minor > charge.amount_minor:
            raise AppError(
                "Cumulative refund amount exceeds the original charge amount.",
                code="REFUND_AMOUNT_EXCEEDED",
                status_code=409,
            )

        timed_out = False
        if outcome == "succeeded":
            status_val = GatewayRefundStatus.SUCCEEDED.value
            reason = None
        elif outcome == "failed":
            status_val = GatewayRefundStatus.FAILED.value
            reason = failure_reason or "Gateway refund declined"
        elif outcome == "pending":
            status_val = GatewayRefundStatus.PENDING.value
            reason = failure_reason
        elif outcome == "unknown":
            status_val = GatewayRefundStatus.UNKNOWN.value
            reason = failure_reason or "Refund status unknown"
        elif outcome == "timeout":
            status_val = GatewayRefundStatus.UNKNOWN.value
            reason = failure_reason or "Simulated gateway refund timeout"
            timed_out = True
        else:
            raise AppError(
                f"Unsupported refund outcome: {outcome}",
                code="INVALID_GATEWAY_OUTCOME",
                status_code=422,
            )

        now = clock.now()
        refund = GatewayRefund(
            gateway_charge_id=charge.id,
            gateway_ref=gateway_ref,
            status=status_val,
            amount_minor=amount_minor,
            currency=currency,
            failure_reason=reason,
            created_at=now,
            updated_at=now,
        )
        try:
            with db.begin_nested():
                db.add(refund)
                db.flush()
        except IntegrityError as exc:
            existing = self.get_refund(db, gateway_ref=gateway_ref)
            if existing is None:
                raise
            if (
                existing.gateway_charge_id != gateway_charge_id
                or existing.amount_minor != amount_minor
                or existing.currency != currency
            ):
                raise AppError(
                    "Gateway refund reference already exists with different parameters.",
                    code="GATEWAY_REF_CONFLICT",
                    status_code=409,
                ) from exc
            return existing

        if commit:
            db.commit()
        else:
            db.flush()

        if timed_out:
            raise GatewayTimeoutError(
                "Payment gateway timed out while processing refund.",
                gateway_ref=refund.gateway_ref,
                record_id=refund.id,
            )
        return refund

    def settle_pending_refund(
        self,
        db: Session,
        clock: Clock,
        *,
        gateway_ref: str,
        succeed: bool = True,
        failure_reason: str | None = None,
        commit: bool = True,
    ) -> GatewayRefund:
        """Transition a ``pending`` or ``unknown`` refund to ``succeeded`` or ``failed``."""
        refund = self.get_refund(db, gateway_ref=gateway_ref)
        if refund is None:
            raise AppError(
                "Gateway refund not found.",
                code="GATEWAY_REFUND_NOT_FOUND",
                status_code=404,
            )

        now = clock.now()
        next_status = (
            GatewayRefundStatus.SUCCEEDED.value if succeed else GatewayRefundStatus.FAILED.value
        )
        next_reason = None if succeed else (failure_reason or "Refund settlement failed")
        result = db.execute(
            update(GatewayRefund)
            .where(
                GatewayRefund.id == refund.id,
                GatewayRefund.status.in_(
                    (GatewayRefundStatus.PENDING.value, GatewayRefundStatus.UNKNOWN.value)
                ),
            )
            .values(status=next_status, failure_reason=next_reason, updated_at=now)
        )
        if result.rowcount == 0:
            raise AppError(
                "Gateway refund is already settled.",
                code="GATEWAY_REFUND_NOT_PENDING",
                status_code=409,
            )

        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(refund)
        return refund
