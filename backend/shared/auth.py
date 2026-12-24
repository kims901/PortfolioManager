"""Clerk session token verification for the API Lambda.

API Gateway's JWT authorizer already checks issuer, audience and expiry. The
Lambda checks them again (defense in depth) and also the authorized party
(`azp`), which API Gateway cannot check. The user ID is taken only from the
verified token's `sub` claim, never from request data.
"""

from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass
from typing import Any

import jwt
from jwt import PyJWKClient

from backend.shared.config import Settings


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    user_id: str
    session_id: str | None
    email: str | None = None  # from the JWT template's email claim; used only to check premium
    email_verified: bool = False


def issuer_from_publishable_key(publishable_key: str) -> str:
    """pk_live_<base64(frontend-api-host + '$')> -> https://frontend-api-host"""
    try:
        encoded = publishable_key.split("_", 2)[2]
        padded = encoded + "=" * (-len(encoded) % 4)
        host = base64.b64decode(padded).decode().rstrip("$")
    except Exception as e:  # noqa: BLE001
        raise ValueError("not a Clerk publishable key") from e
    if not host or "/" in host or " " in host:
        raise ValueError("not a Clerk publishable key")
    return f"https://{host}"


class TokenVerifier:
    def __init__(self, settings: Settings, jwks_client: Any = None):
        self.settings = settings
        self._jwks = jwks_client
        self._lock = threading.Lock()

    def _client(self) -> Any:
        with self._lock:
            if self._jwks is None:
                self._jwks = PyJWKClient(
                    f"{self.settings.clerk_issuer}/.well-known/jwks.json", cache_keys=True, lifespan=3600
                )
            return self._jwks

    def verify(self, token: str) -> Principal:
        s = self.settings
        if not s.clerk_issuer:
            raise AuthError("authentication is not configured")
        try:
            key = self._client().get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["RS256"],
                audience=s.clerk_audience,
                issuer=s.clerk_issuer,
                leeway=5,
                options={"require": ["exp", "iat", "iss", "sub", "aud"]},
            )
        except jwt.PyJWTError as e:
            raise AuthError(f"invalid token: {type(e).__name__}") from e
        azp = str(claims.get("azp") or "").rstrip("/")
        if not s.clerk_authorized_parties or azp not in s.clerk_authorized_parties:
            raise AuthError("token was issued for another site")
        nbf = claims.get("nbf")
        if nbf is not None and float(nbf) > time.time() + 5:
            raise AuthError("token not yet valid")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.startswith("user_"):
            raise AuthError("token has no user")
        email = claims.get("email")
        verified = claims.get("email_verified")
        return Principal(
            user_id=sub,
            session_id=claims.get("sid"),
            email=email if isinstance(email, str) and email else None,
            email_verified=verified is True or str(verified).lower() == "true",
        )
