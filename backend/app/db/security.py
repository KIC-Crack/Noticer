import hashlib
import hmac
import secrets
from datetime import timedelta

import jwt
from argon2 import PasswordHasher

from app.db.session import now

PASSWORDS = PasswordHasher()
COOKIE = "noticer_session"
SESSION_SECONDS = 7 * 24 * 3600


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def matches(token: str, token_hash: str) -> bool:
    return hmac.compare_digest(digest(token), token_hash)


def bearer(request) -> str:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    return value if scheme.lower() == "bearer" else ""


def issue(settings, user) -> str:
    at = now()
    return jwt.encode(
        {
            "sub": user.id,
            "ver": user.token_version,
            "iat": at,
            "exp": at + timedelta(seconds=SESSION_SECONDS),
            "jti": secrets.token_hex(16),
        },
        settings.noticer_jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def read(settings, token):
    return jwt.decode(
        token,
        settings.noticer_jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"require": ["sub", "ver", "iat", "exp"]},
    )
