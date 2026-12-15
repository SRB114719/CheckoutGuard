"""Health check: confirms the app is up and can reach its database."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.db import get_session
from app.core.errors import AppError

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


class HealthResponse(BaseModel):
    status: str
    database: str


@router.get("/health", response_model=HealthResponse)
def health(session: Annotated[Session, Depends(get_session)]) -> HealthResponse:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        # The cause is logged, but not returned: connection strings and paths stay private.
        logger.warning("Health check failed: database unreachable", exc_info=exc)
        raise AppError(
            "The database is unavailable.",
            code="DATABASE_UNAVAILABLE",
            status_code=503,
        ) from exc
    return HealthResponse(status="ok", database="ok")
