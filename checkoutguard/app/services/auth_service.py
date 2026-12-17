"""Authentication, session lifecycle, and account lockout service."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import (
    dummy_verify_password,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.enums import UserRole
from app.models.identity import Session as AuthSession
from app.models.identity import User


def normalize_email(email: str) -> str:
    """Normalize email addresses consistently across registration and login."""
    return email.strip().lower()


def _invalid_credentials_error() -> AppError:
    return AppError(
        "Invalid email or password.",
        code="INVALID_CREDENTIALS",
        status_code=401,
    )


def _unauthenticated_error() -> AppError:
    return AppError(
        "Authentication required.",
        code="UNAUTHENTICATED",
        status_code=401,
    )


def _create_session(
    db: Session,
    user: User,
    settings: Settings,
    now: datetime,
) -> tuple[AuthSession, str]:
    raw_token = generate_opaque_token()
    csrf_token = generate_opaque_token()
    auth_session = AuthSession(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        csrf_token=csrf_token,
        last_seen_at=now,
        expires_at=now + timedelta(days=settings.session_absolute_days),
        revoked_at=None,
        created_at=now,
    )
    db.add(auth_session)
    return auth_session, raw_token


def register_user(
    db: Session,
    settings: Settings,
    clock: Clock,
    *,
    email: str,
    password: str,
    full_name: str,
) -> tuple[User, AuthSession, str]:
    """Register a new customer account and issue an initial session."""
    normalized_email = normalize_email(email)
    existing = db.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        raise AppError(
            "An account with this email already exists.",
            code="EMAIL_ALREADY_REGISTERED",
            status_code=409,
        )

    now = clock.now()
    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        full_name=full_name.strip(),
        role=UserRole.CUSTOMER.value,
        is_active=True,
        failed_login_attempts=0,
        locked_until=None,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "An account with this email already exists.",
            code="EMAIL_ALREADY_REGISTERED",
            status_code=409,
        ) from exc

    auth_session, raw_token = _create_session(db, user, settings, now)
    db.commit()
    return user, auth_session, raw_token


def login_user(
    db: Session,
    settings: Settings,
    clock: Clock,
    *,
    email: str,
    password: str,
) -> tuple[User, AuthSession, str]:
    """Authenticate a user with lockout enforcement and non-enumerating errors."""
    normalized_email = normalize_email(email)
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not user.is_active:
        dummy_verify_password(password)
        raise _invalid_credentials_error()

    now = clock.now()
    if user.locked_until is not None:
        if now < user.locked_until:
            dummy_verify_password(password)
            raise _invalid_credentials_error()
        # Lockout window elapsed; reset counter before checking password.
        user.failed_login_attempts = 0
        user.locked_until = None

    if not verify_password(password, user.password_hash):
        user.failed_login_attempts += 1
        if user.failed_login_attempts >= settings.max_failed_login_attempts:
            user.locked_until = now + timedelta(minutes=settings.lockout_minutes)
        user.updated_at = now
        db.commit()
        raise _invalid_credentials_error()

    user.failed_login_attempts = 0
    user.locked_until = None
    user.updated_at = now
    auth_session, raw_token = _create_session(db, user, settings, now)
    db.commit()
    return user, auth_session, raw_token


def authenticate_session(
    db: Session,
    settings: Settings,
    clock: Clock,
    *,
    raw_token: str | None,
) -> tuple[AuthSession, User]:
    """Validate an opaque session token against revocation, idle, and absolute timeouts."""
    if not raw_token:
        raise _unauthenticated_error()

    token_digest = hash_token(raw_token)
    row = db.execute(
        select(AuthSession, User)
        .join(User, AuthSession.user_id == User.id)
        .where(AuthSession.token_hash == token_digest)
    ).first()
    if row is None:
        raise _unauthenticated_error()

    auth_session, user = row
    if auth_session.revoked_at is not None or not user.is_active:
        raise _unauthenticated_error()

    now = clock.now()
    if now >= auth_session.expires_at:
        raise _unauthenticated_error()

    idle_limit = timedelta(minutes=settings.session_idle_minutes)
    if now - auth_session.last_seen_at >= idle_limit:
        raise _unauthenticated_error()

    auth_session.last_seen_at = now
    db.commit()
    return auth_session, user


def logout_session(db: Session, clock: Clock, *, auth_session: AuthSession) -> None:
    """Revoke the current session."""
    auth_session.revoked_at = clock.now()
    db.commit()
