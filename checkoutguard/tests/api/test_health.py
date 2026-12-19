import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


def test_health_returns_ok_when_database_is_reachable(client):
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_returns_503_with_stable_code_when_database_is_unreachable(tmp_path):
    unreachable = tmp_path / "missing_directory" / "shop.db"
    settings = Settings(environment="test", database_url=f"sqlite:///{unreachable.as_posix()}")
    app = create_app(settings)

    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/health")
    finally:
        app.state.engine.dispose()

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "DATABASE_UNAVAILABLE"
    # Internal details such as file paths must not leak to clients.
    assert "missing_directory" not in response.text
    assert "sqlite" not in response.text.lower()


def test_unknown_api_route_uses_standard_error_shape(client):
    response = client.get("/api/v1/nope")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_health_is_only_served_under_the_api_prefix(client):
    assert client.get("/health").status_code == 404
