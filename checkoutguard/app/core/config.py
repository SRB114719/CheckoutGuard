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
