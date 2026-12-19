"""Shared pytest fixtures, marker taxonomy validation, and JUnit XML property export."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.seed.demo_data import seed_demo_data

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEST_START = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

ALLOWED_SEVERITIES = frozenset({"blocker", "critical", "major", "minor"})
ALLOWED_AREAS = frozenset(
    {
        "system",
        "security",
        "auth",
        "catalogue",
        "inventory",
        "cart",
        "coupons",
        "pricing",
        "payment",
        "orders",
        "storefront",
    }
)
ALLOWED_FLOWS = frozenset(
    {
        "foundation",
        "browse",
        "auth",
        "cart",
        "checkout",
        "cancel",
        "refund",
        "reconcile",
        "admin",
    }
)


def _infer_suite(item_path: Path) -> str | None:
    parts = item_path.parts
    if "tests" not in parts:
        return None
    idx = parts.index("tests")
    if idx + 1 < len(parts) and parts[idx + 1] in {"unit", "api", "sql", "ui"}:
        return parts[idx + 1]
    return "other"


def _extract_single_marker_arg(item: pytest.Item, marker_name: str, allowed: frozenset[str]) -> str:
    marker = item.get_closest_marker(marker_name)
    if marker is None or len(marker.args) != 1 or not isinstance(marker.args[0], str):
        raise pytest.UsageError(
            f"{item.nodeid}: missing required @{marker_name}('<value>') marker."
        )
    value = marker.args[0]
    if value not in allowed:
        raise pytest.UsageError(
            f"{item.nodeid}: invalid {marker_name}='{value}' (allowed: {sorted(allowed)})."
        )
    return value


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Validate severity/area/flow markers on SUT tests and export them to JUnit XML."""
    _ = config
    for item in items:
        suite = _infer_suite(Path(str(item.fspath)))
        if suite is None:
            continue

        severity = _extract_single_marker_arg(item, "severity", ALLOWED_SEVERITIES)
        area = _extract_single_marker_arg(item, "area", ALLOWED_AREAS)
        flow = _extract_single_marker_arg(item, "flow", ALLOWED_FLOWS)

        existing_keys = {k for k, _ in item.user_properties}
        for prop_key, prop_val in (
            ("suite", suite),
            ("severity", severity),
            ("area", area),
            ("flow", flow),
        ):
            if prop_key not in existing_keys:
                item.user_properties.append((prop_key, prop_val))


def run_migrations(database_url: str) -> None:
    """Run ``alembic upgrade head`` against ``database_url``."""
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(cfg, "head")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
    )


@pytest.fixture
def app(settings: Settings):
    application = create_app(settings)
    yield application
    application.state.engine.dispose()


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def migrated_env(tmp_path: Path):
    """Return ``(client, app, clock, settings)`` backed by a freshly migrated SQLite DB."""
    db_url = f"sqlite:///{(tmp_path / 'migrated.db').as_posix()}"
    run_migrations(db_url)
    clock = FixedClock(DEFAULT_TEST_START)
    cfg_settings = Settings(environment="test", database_url=db_url)
    application = create_app(settings=cfg_settings, clock=clock)
    with TestClient(application) as test_client:
        yield test_client, application, clock, cfg_settings


@pytest.fixture
def seeded_env(migrated_env):
    """Return ``(client, app, clock, settings)`` pre-populated with ``seed_demo_data``."""
    test_client, application, clock, cfg_settings = migrated_env
    with application.state.session_factory() as db:
        seed_demo_data(db, clock=clock)
    return test_client, application, clock, cfg_settings
