"""Authentication API routes: register, login, logout, and current user."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_clock,
    get_current_user,
    get_settings,
    require_csrf,
)
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import get_session
from app.models.identity import Session as AuthSession
from app.models.identity import User
from app.schemas.auth import AuthResponse, LoginRequest, RegisterRequest, UserResponse
from app.services.auth_service import login_user, logout_session, register_user

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    raw_token: str,
    csrf_token: str,
) -> None:
    secure = settings.environment == "production"
    max_age = settings.session_absolute_days * 24 * 60 * 60
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=max_age,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=max_age,
        path="/",
        httponly=False,
        samesite="lax",
        secure=secure,
    )


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    secure = settings.environment == "production"
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.delete_cookie(
        key=settings.csrf_cookie_name,
        path="/",
        httponly=False,
        samesite="lax",
        secure=secure,
    )


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AuthResponse:
    user, auth_session, raw_token = register_user(
        db,
        settings,
        clock,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
    )
    _set_auth_cookies(
        response,
        settings,
        raw_token=raw_token,
        csrf_token=auth_session.csrf_token,
    )
    return AuthResponse(
        user=UserResponse.model_validate(user),
        csrf_token=auth_session.csrf_token,
    )


@router.post("/login", response_model=AuthResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AuthResponse:
    user, auth_session, raw_token = login_user(
        db,
        settings,
        clock,
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookies(
        response,
        settings,
        raw_token=raw_token,
        csrf_token=auth_session.csrf_token,
    )
    return AuthResponse(
        user=UserResponse.model_validate(user),
        csrf_token=auth_session.csrf_token,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    db: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    session_and_user: Annotated[tuple[AuthSession, User], Depends(require_csrf)],
) -> None:
    auth_session, _ = session_and_user
    logout_session(db, clock, auth_session=auth_session)
    _clear_auth_cookies(response, settings)


@router.get("/me", response_model=UserResponse)
def me(user: Annotated[User, Depends(get_current_user)]) -> UserResponse:
    return UserResponse.model_validate(user)
