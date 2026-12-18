"""Maintenance schemas."""

from pydantic import BaseModel


class PurgeExpiredResponse(BaseModel):
    purged_sessions: int
    purged_idempotency_keys: int
