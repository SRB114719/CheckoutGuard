"""Maintenance helpers for purging expired sessions and settled idempotency keys."""

from datetime import UTC, timedelta

from sqlalchemy import delete, or_
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.config import Settings
from app.models.identity import Session as AuthSession
from app.models.orders import IdempotencyKey
from app.schemas.maintenance import PurgeExpiredResponse


def purge_expired_records(
    db: Session,
    settings: Settings,
    clock: Clock,
) -> PurgeExpiredResponse:
    """Purge revoked/expired sessions and expired, already-settled idempotency keys."""
    now = clock.now()
    if now.tzinfo is None:
        raise ValueError("Clock.now() must return a timezone-aware datetime")
    now_utc = now.astimezone(UTC)
    idle_cutoff_utc = now_utc - timedelta(minutes=settings.session_idle_minutes)

    sessions_result = db.execute(
        delete(AuthSession).where(
            or_(
                AuthSession.revoked_at.is_not(None),
                AuthSession.expires_at <= now_utc,
                AuthSession.last_seen_at <= idle_cutoff_utc,
            )
        )
    )

    # Never purge unsettled idempotency rows (response_body IS NULL) awaiting reconciliation.
    idem_result = db.execute(
        delete(IdempotencyKey).where(
            IdempotencyKey.expires_at <= now_utc,
            IdempotencyKey.response_body.is_not(None),
        )
    )
    db.commit()

    return PurgeExpiredResponse(
        purged_sessions=int(sessions_result.rowcount or 0),
        purged_idempotency_keys=int(idem_result.rowcount or 0),
    )
