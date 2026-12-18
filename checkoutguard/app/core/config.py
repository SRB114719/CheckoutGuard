"""Application settings, read from environment variables prefixed ``CHECKOUTGUARD_``.

No secrets live here and no ``.env`` file is read. Anything sensitive added in a later
milestone must come from the environment, never from source control.
"""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHECKOUTGUARD_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"

    # SQLite for local development. A PostgreSQL URL is expected in production, but
    # PostgreSQL support is not verified yet.
    database_url: str = "sqlite:///./checkoutguard.db"

    currency: str = "INR"

    # Illustrative demo tax rate in basis points (1800 = 18.00%). It is a configurable
    # placeholder and makes no claim about real-world tax rules such as GST.
    demo_tax_rate_bp: int = Field(default=1800, ge=0, le=10_000)

    # Illustrative demo shipping defaults in minor units (INR paise).
    demo_shipping_minor: int = Field(default=9_900, ge=0)
    free_shipping_threshold_minor: int = Field(default=100_000, ge=0)

    # Authentication, session, lockout, and CSRF settings
    session_cookie_name: str = "cg_session"
    csrf_cookie_name: str = "cg_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    session_idle_minutes: int = Field(default=30, ge=1)
    session_absolute_days: int = Field(default=7, ge=1)
    max_failed_login_attempts: int = Field(default=5, ge=1)
    lockout_minutes: int = Field(default=15, ge=1)
