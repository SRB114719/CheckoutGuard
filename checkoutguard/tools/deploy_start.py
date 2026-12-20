"""Zero-touch production deployment entrypoint and preflight migrator for Render + PostgreSQL.

Design guardrails:
- Keeps ``checkoutguard/app/`` 100% unmodified: normalizes Render's ``postgres://`` or
  ``postgresql://`` connection strings to ``postgresql+psycopg://`` externally and sets
  ``CHECKOUTGUARD_DATABASE_URL`` before launching FastAPI/Uvicorn.
- Refuses to seed demo accounts in ``production`` unless ``CHECKOUTGUARD_SEED_DEMO`` is
  explicitly enabled AND ``CHECKOUTGUARD_DEMO_PASSWORD`` is set to a non-default secret
  (``>= 12`` chars, e.g. Render ``generateValue: true``).
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from alembic.config import Config
from sqlalchemy import text

from alembic import command
from app.core.db import create_db_engine, create_session_factory
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_TRUTHY_VALUES = frozenset({"1", "true", "yes"})
_FALSY_VALUES = frozenset({"", "0", "false", "no"})
_VALID_ENVIRONMENTS = frozenset({"development", "test", "production"})


class DeployConfigError(ValueError):
    """Raised when deployment environment variables violate production safety checks."""


@dataclass(frozen=True)
class DeployConfig:
    environment: str
    database_url: str
    host: str
    port: int
    seed_demo: bool
    demo_password: str | None


def normalize_database_url(raw_url: str) -> str:
    """Normalize ``postgres://`` or ``postgresql://`` URLs to ``postgresql+psycopg://``."""
    trimmed = raw_url.strip()
    if not trimmed:
        raise DeployConfigError("Database URL must not be empty.")
    if trimmed.startswith("postgres://"):
        return "postgresql+psycopg://" + trimmed[len("postgres://") :]
    if trimmed.startswith("postgresql://"):
        return "postgresql+psycopg://" + trimmed[len("postgresql://") :]
    return trimmed


def _parse_bool_flag(raw: str | None, *, var_name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in _TRUTHY_VALUES:
        return True
    if lowered in _FALSY_VALUES:
        return False
    raise DeployConfigError(
        f"Invalid boolean value for {var_name}={raw!r} (expected true/false/1/0)."
    )


def resolve_deploy_config(
    env: Mapping[str, str] | None = None,
    *,
    host_override: str | None = None,
    port_override: int | None = None,
) -> DeployConfig:
    """Validate and resolve deployment settings from environment variables."""
    source = env if env is not None else os.environ
    environment = source.get("CHECKOUTGUARD_ENVIRONMENT", "production").strip() or "production"
    if environment not in _VALID_ENVIRONMENTS:
        raise DeployConfigError(
            f"Invalid CHECKOUTGUARD_ENVIRONMENT={environment!r} "
            f"(expected one of {sorted(_VALID_ENVIRONMENTS)})."
        )

    raw_db_url = source.get("CHECKOUTGUARD_DATABASE_URL") or source.get("DATABASE_URL") or ""
    if not raw_db_url.strip():
        raise DeployConfigError(
            "Missing database URL: set CHECKOUTGUARD_DATABASE_URL or DATABASE_URL."
        )
    database_url = normalize_database_url(raw_db_url)

    seed_demo = _parse_bool_flag(
        source.get("CHECKOUTGUARD_SEED_DEMO"),
        var_name="CHECKOUTGUARD_SEED_DEMO",
        default=False,
    )
    raw_demo_pw = source.get("CHECKOUTGUARD_DEMO_PASSWORD")
    demo_password = raw_demo_pw if raw_demo_pw else None

    if seed_demo and environment == "production":
        if demo_password is None or len(demo_password) < 12:
            raise DeployConfigError(
                "CHECKOUTGUARD_SEED_DEMO=true in production requires "
                "CHECKOUTGUARD_DEMO_PASSWORD (>= 12 chars, e.g. Render generateValue: true)."
            )
        if demo_password == DEFAULT_DEMO_PASSWORD:
            raise DeployConfigError(
                "Refusing to use the local fallback demo password in production."
            )

    host = host_override or source.get("HOST", "0.0.0.0").strip() or "0.0.0.0"
    if port_override is not None:
        port = port_override
    else:
        raw_port = source.get("PORT", "8000").strip() or "8000"
        try:
            port = int(raw_port)
        except ValueError as exc:
            raise DeployConfigError(f"Invalid integer PORT={raw_port!r}.") from exc

    if not (1 <= port <= 65535):
        raise DeployConfigError(f"PORT={port} out of valid TCP range 1..65535.")

    return DeployConfig(
        environment=environment,
        database_url=database_url,
        host=host,
        port=port,
        seed_demo=seed_demo,
        demo_password=demo_password,
    )


def run_deploy_preflight(
    config: DeployConfig,
    *,
    project_root: Path = PROJECT_ROOT,
) -> None:
    """Apply ``alembic upgrade head``, verify DB connectivity, and optionally seed demo data."""
    alembic_cfg = Config(str(project_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(project_root / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", config.database_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(config.database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        if config.seed_demo:
            session_factory = create_session_factory(engine)
            with session_factory() as db:
                seed_demo_data(db, demo_password=config.demo_password)
    finally:
        engine.dispose()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run CheckoutGuard Alembic migrations, DB health preflight, optional safe demo "
            "seeding, and Uvicorn startup."
        )
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Run URL normalization, Alembic migrations, and DB check, then exit 0.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Optional bind host override (defaults to HOST env var or 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Optional bind port override (defaults to PORT env var or 8000).",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    try:
        config = resolve_deploy_config(
            env=env,
            host_override=args.host,
            port_override=args.port,
        )
        run_deploy_preflight(config)
    except (DeployConfigError, Exception) as exc:
        print(f"Deploy Preflight Error: {exc}", file=sys.stderr)
        return 1

    if args.preflight_only:
        print(
            f"Deploy preflight OK | environment={config.environment} | seed_demo={config.seed_demo}"
        )
        return 0

    os.environ["CHECKOUTGUARD_ENVIRONMENT"] = config.environment
    os.environ["CHECKOUTGUARD_DATABASE_URL"] = config.database_url
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=config.host,
        port=config.port,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
