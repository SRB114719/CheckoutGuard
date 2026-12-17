"""Password hashing, opaque session tokens, and constant-time CSRF helpers."""

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_PASSWORD_HASHER = PasswordHasher()
# Pre-computed dummy hash used when an email is not found during login so timing
# does not leak whether an account exists.
_DUMMY_HASH = _PASSWORD_HASHER.hash("checkoutguard-dummy-password-for-timing")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify_password(password: str) -> None:
    """Perform a constant-cost Argon2id verify to mitigate email-enumeration timing."""
    verify_password(password, _DUMMY_HASH)


def generate_opaque_token(nbytes: int = 32) -> str:
    """Return a URL-safe cryptographically random opaque token."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Return the hex SHA-256 digest of an opaque token for database storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    """Compare two secrets in constant time."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
