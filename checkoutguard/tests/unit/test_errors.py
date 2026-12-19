import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.errors import AppError, register_error_handlers

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


class Payload(BaseModel):
    quantity: int


def build_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/app-error")
    def app_error():
        raise AppError(
            "Not enough stock.",
            code="INSUFFICIENT_STOCK",
            status_code=409,
            details={"product_id": 7},
        )

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail: db password is hunter2")

    @app.post("/validate")
    def validate(payload: Payload):
        return payload

    return app


def make_client() -> TestClient:
    # raise_server_exceptions=False lets us see the 500 response a real client would get.
    return TestClient(build_app(), raise_server_exceptions=False)


def test_app_error_uses_stable_shape():
    response = make_client().get("/app-error")

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "Not enough stock.",
            "details": {"product_id": 7},
        }
    }


def test_app_error_defaults_to_empty_details():
    error = AppError("x")
    assert (error.code, error.status_code, error.details) == ("INTERNAL_ERROR", 500, {})


def test_validation_error_has_code_and_does_not_echo_input():
    response = make_client().post("/validate", json={"quantity": "super-secret-value"})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["errors"][0]["loc"] == ["body", "quantity"]
    assert "super-secret-value" not in response.text


def test_unknown_route_uses_error_shape():
    response = make_client().get("/does-not-exist")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_wrong_method_uses_error_shape():
    response = make_client().post("/app-error")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_unexpected_exception_returns_generic_500_without_internals():
    response = make_client().get("/boom")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "An unexpected error occurred.",
            "details": {},
        }
    }
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text
