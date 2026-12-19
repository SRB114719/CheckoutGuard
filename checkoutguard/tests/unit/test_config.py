import pytest
from pydantic import ValidationError

from app.core.config import Settings

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (
        "CHECKOUTGUARD_ENVIRONMENT",
        "CHECKOUTGUARD_DATABASE_URL",
        "CHECKOUTGUARD_CURRENCY",
        "CHECKOUTGUARD_DEMO_TAX_RATE_BP",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults():
    settings = Settings()

    assert settings.environment == "development"
    assert settings.database_url.startswith("sqlite:///")
    assert settings.currency == "INR"
    assert settings.demo_tax_rate_bp == 1800


def test_environment_overrides_defaults(monkeypatch):
    monkeypatch.setenv("CHECKOUTGUARD_DEMO_TAX_RATE_BP", "500")
    monkeypatch.setenv("CHECKOUTGUARD_ENVIRONMENT", "test")

    settings = Settings()

    assert settings.demo_tax_rate_bp == 500
    assert settings.environment == "test"


@pytest.mark.parametrize("bad", ["-1", "10001", "abc"])
def test_rejects_invalid_tax_rate(monkeypatch, bad):
    monkeypatch.setenv("CHECKOUTGUARD_DEMO_TAX_RATE_BP", bad)

    with pytest.raises(ValidationError):
        Settings()


def test_rejects_unknown_environment(monkeypatch):
    monkeypatch.setenv("CHECKOUTGUARD_ENVIRONMENT", "staging")

    with pytest.raises(ValidationError):
        Settings()
