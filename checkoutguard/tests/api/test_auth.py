from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.core.security import hash_token
from app.main import create_app
from app.models.identity import Session as AuthSession

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("auth"),
    pytest.mark.flow("auth"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)


@pytest.fixture
def auth_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'auth.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    clock = FixedClock(START_TIME)
    settings = Settings(environment="test", database_url=db_url)
    app = create_app(settings=settings, clock=clock)
    with TestClient(app) as client:
        yield client, app, clock, settings


def test_register_sets_cookies_normalizes_email_and_hashes_token(auth_env) -> None:
    client, app, _, settings = auth_env
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "  Alice@Example.COM  ",
            "password": "StrongPassword123!",
            "full_name": "Alice Buyer",
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["user"]["email"] == "alice@example.com"
    assert "password" not in body["user"]
    assert "password_hash" not in body["user"]
    assert body["csrf_token"]

    set_cookies = res.headers.get_list("set-cookie")
    session_header = next(
        h for h in set_cookies if h.startswith(f"{settings.session_cookie_name}=")
    )
    csrf_header = next(h for h in set_cookies if h.startswith(f"{settings.csrf_cookie_name}="))
    assert "HttpOnly" in session_header
    assert "SameSite=lax" in session_header
    assert "Secure" not in session_header
    assert "HttpOnly" not in csrf_header
    assert "SameSite=lax" in csrf_header

    raw_session_token = res.cookies.get(settings.session_cookie_name)
    assert raw_session_token is not None
    with app.state.session_factory() as db:
        stored = db.scalar(select(AuthSession))
        assert stored is not None
        assert stored.token_hash == hash_token(raw_session_token)
        assert stored.token_hash != raw_session_token

    # Duplicate email (different casing) returns 409
    dup = client.post(
        "/api/v1/auth/register",
        json={
            "email": "ALICE@example.com",
            "password": "StrongPassword123!",
            "full_name": "Alice Clone",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"


def test_production_cookies_are_secure(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'prod_auth.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    settings = Settings(environment="production", database_url=db_url)
    app = create_app(settings=settings, clock=FixedClock(START_TIME))
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": "prod@example.com",
                "password": "StrongPassword123!",
                "full_name": "Prod User",
            },
        )
        assert res.status_code == 201
        for header in res.headers.get_list("set-cookie"):
            assert "Secure" in header


def test_login_errors_are_non_enumerating_and_lockout_enforced(auth_env) -> None:
    client, _, clock, _ = auth_env
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "bob@example.com",
            "password": "CorrectPassword123!",
            "full_name": "Bob",
        },
    )
    client.cookies.clear()

    unknown_res = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword123!"},
    )
    assert unknown_res.status_code == 401

    # 5 failed attempts trigger 15-minute lockout; error payload matches unknown email
    for _ in range(5):
        bad_res = client.post(
            "/api/v1/auth/login",
            json={"email": "BOB@example.com", "password": "WrongPassword123!"},
        )
        assert bad_res.status_code == 401
        assert bad_res.json()["error"] == unknown_res.json()["error"]

    # Even the right password is rejected with identical 401 during lockout
    locked_res = client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "CorrectPassword123!"},
    )
    assert locked_res.status_code == 401
    assert locked_res.json()["error"] == unknown_res.json()["error"]

    # After 15 minutes, login succeeds
    clock.advance(timedelta(minutes=15))
    ok_res = client.post(
        "/api/v1/auth/login",
        json={"email": "  BOB@Example.com ", "password": "CorrectPassword123!"},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["user"]["email"] == "bob@example.com"


def test_session_idle_and_absolute_timeouts(auth_env) -> None:
    client, _, clock, _ = auth_env
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "idle@example.com",
            "password": "StrongPassword123!",
            "full_name": "Idle User",
        },
    )

    # Active within 29 minutes refreshes last_seen_at
    clock.advance(timedelta(minutes=29))
    assert client.get("/api/v1/auth/me").status_code == 200

    # Idle for 30 minutes expires session
    clock.advance(timedelta(minutes=30))
    expired = client.get("/api/v1/auth/me")
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "UNAUTHENTICATED"


def test_session_absolute_timeout_even_when_active(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'abs.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    clock = FixedClock(START_TIME)
    settings = Settings(
        environment="test",
        database_url=db_url,
        session_idle_minutes=30,
        session_absolute_days=1,
    )
    app = create_app(settings=settings, clock=clock)
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": "abs@example.com",
                "password": "StrongPassword123!",
                "full_name": "Abs User",
            },
        )
        assert res.status_code == 201

        # Keep session active every 20 minutes for 23h 40m
        for _ in range(71):
            clock.advance(timedelta(minutes=20))
            assert client.get("/api/v1/auth/me").status_code == 200

        # Advancing past 24h (even < 30m since last request) hits absolute timeout
        clock.advance(timedelta(minutes=20))
        res = client.get("/api/v1/auth/me")
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "UNAUTHENTICATED"


def test_csrf_and_logout_revokes_session(auth_env) -> None:
    client, _, _, settings = auth_env
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "csrf@example.com",
            "password": "StrongPassword123!",
            "full_name": "CSRF User",
        },
    )
    csrf_token = res.json()["csrf_token"]

    # Missing X-CSRF-Token header -> 403 CSRF_FAILED
    no_csrf = client.post("/api/v1/auth/logout")
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # Wrong X-CSRF-Token header -> 403 CSRF_FAILED
    bad_csrf = client.post(
        "/api/v1/auth/logout",
        headers={settings.csrf_header_name: "wrong-token"},
    )
    assert bad_csrf.status_code == 403
    assert bad_csrf.json()["error"]["code"] == "CSRF_FAILED"

    # Valid X-CSRF-Token -> 204 and session is revoked
    ok_logout = client.post(
        "/api/v1/auth/logout",
        headers={settings.csrf_header_name: csrf_token},
    )
    assert ok_logout.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401
