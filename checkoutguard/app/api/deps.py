"""Shared FastAPI dependencies for settings, clock, authentication, and CSRF."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.core.errors import AppError
from app.core.security import constant_time_equals
from app.models.enums import UserRole
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.payments.gateway import PaymentGateway
from app.services.auth_service import authenticate_session

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def get_gateway(request: Request) -> PaymentGateway:
    return request.app.state.gateway


def get_session_factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory


def get_current_session_and_user(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> tuple[AuthSession, User]:
    raw_token = request.cookies.get(settings.session_cookie_name)
    return authenticate_session(db, settings, clock, raw_token=raw_token)


def get_current_user(
    session_and_user: Annotated[tuple[AuthSession, User], Depends(get_current_session_and_user)],
) -> User:
    return session_and_user[1]


def require_csrf(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(get_current_session_and_user)],
) -> tuple[AuthSession, User]:
    """Enforce CSRF double-submit + session binding on unsafe cookie-authenticated requests."""
    if request.method in _UNSAFE_METHODS:
        auth_session, _ = session_and_user
        csrf_cookie = request.cookies.get(settings.csrf_cookie_name)
        csrf_header = request.headers.get(settings.csrf_header_name)
        if (
            not csrf_cookie
            or not csrf_header
            or not constant_time_equals(csrf_cookie, csrf_header)
            or not constant_time_equals(auth_session.csrf_token, csrf_header)
        ):
            raise AppError(
                "CSRF token missing or invalid.",
                code="CSRF_FAILED",
                status_code=403,
            )
    return session_and_user


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != UserRole.ADMIN.value:
        raise AppError(
            "Administrator privileges are required.",
            code="FORBIDDEN",
            status_code=403,
        )
    return user
