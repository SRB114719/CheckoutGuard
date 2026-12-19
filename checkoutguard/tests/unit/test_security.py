import pytest

from app.core.security import (
    constant_time_equals,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("security"),
    pytest.mark.flow("auth"),
]


def test_password_hash_and_verify() -> None:
    digest = hash_password("correct-horse-battery-staple")
    assert digest.startswith("$argon2id$")
    assert verify_password("correct-horse-battery-staple", digest) is True
    assert verify_password("wrong-password", digest) is False
    assert verify_password("anything", "not-a-valid-hash") is False


def test_opaque_token_and_hash() -> None:
    token_a = generate_opaque_token()
    token_b = generate_opaque_token()
    assert token_a != token_b
    assert len(token_a) >= 32
    assert hash_token(token_a) == hash_token(token_a)
    assert hash_token(token_a) != hash_token(token_b)
    assert len(hash_token(token_a)) == 64


def test_constant_time_equals() -> None:
    assert constant_time_equals("abc123", "abc123") is True
    assert constant_time_equals("abc123", "abc124") is False
