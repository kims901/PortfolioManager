"""Minimal Clerk Backend API client (https://api.clerk.com/v1)."""

from __future__ import annotations

from enum import Enum
from typing import Any

import httpx

from backend.shared.secrets import get_secret

API = "https://api.clerk.com/v1"


class UserStatus(Enum):
    EXISTS = "exists"
    GONE = "gone"  # Clerk clearly said the user does not exist
    UNKNOWN = "unknown"  # any error: never delete on this


class ClerkClient:
    def __init__(self, secret_key: str | None = None, http: httpx.Client | None = None):
        self._key = secret_key if secret_key is not None else get_secret("CLERK_SECRET_KEY")
        self._http = http or httpx.Client(timeout=10)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}

    def user_status(self, user_id: str) -> UserStatus:
        if not self._key:
            return UserStatus.UNKNOWN
        try:
            r = self._http.get(f"{API}/users/{user_id}", headers=self._headers())
        except httpx.HTTPError:
            return UserStatus.UNKNOWN
        if r.status_code == 200:
            try:
                return UserStatus.EXISTS if r.json().get("id") == user_id else UserStatus.UNKNOWN
            except ValueError:
                return UserStatus.UNKNOWN
        if r.status_code == 404:
            try:
                codes = {e.get("code") for e in r.json().get("errors", [])}
            except ValueError:
                return UserStatus.UNKNOWN
            if "resource_not_found" in codes:
                return UserStatus.GONE
        return UserStatus.UNKNOWN

    def premium(self, user_id: str) -> bool | None:
        """True or False from the user's public metadata; None when Clerk can't say."""
        if not self._key:
            return None
        try:
            r = self._http.get(f"{API}/users/{user_id}", headers=self._headers())
            if r.status_code != 200:
                return None
            body = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(body, dict) or body.get("id") != user_id:
            return None
        from backend.shared.plans import premium_from_metadata

        return premium_from_metadata(body.get("public_metadata"))

    def delete_user(self, user_id: str) -> bool:
        r = self._http.delete(f"{API}/users/{user_id}", headers=self._headers())
        return r.status_code in (200, 404)

    # ---- JWT template (used by the deploy workflow) ----

    def list_jwt_templates(self) -> list[dict[str, Any]]:
        r = self._http.get(f"{API}/jwt_templates", headers=self._headers())
        r.raise_for_status()
        body = r.json()
        return body.get("data", []) if isinstance(body, dict) else body

    def upsert_jwt_template(self, name: str, audience: str, lifetime: int = 60) -> str:
        payload = {
            "name": name,
            # premium: the user's public metadata flag (see shared/plans.py); false when unset.
            "claims": {"aud": audience, "premium": "{{user.public_metadata.premium || false}}"},
            "lifetime": lifetime,
            "allowed_clock_skew": 5,
        }
        existing = next((t for t in self.list_jwt_templates() if t.get("name") == name), None)
        if existing:
            r = self._http.patch(f"{API}/jwt_templates/{existing['id']}", headers=self._headers(), json=payload)
            action = "updated"
        else:
            r = self._http.post(f"{API}/jwt_templates", headers=self._headers(), json=payload)
            action = "created"
        r.raise_for_status()
        return action
