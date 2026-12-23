"""API keys. Locally from `.env`; in AWS from Secrets Manager, read at cold start.

Lambda environment variables hold only the secret ARNs (SECRET_ARNS), never
the values. Values are cached for the life of the container and are never
logged or returned by any API.
"""

from __future__ import annotations

import json
import os
import threading

from backend.shared.config import get_settings

KNOWN_KEYS = (
    "OPENAI_API_KEY",
    "TAVILY_API_KEY",
    "MASSIVE_API_KEY",
    "PUSHOVER_TOKEN",
    "DEEPSEEK_API_KEY",
    "GOOGLE_API_KEY",
    "GROK_API_KEY",
    "OPENROUTER_API_KEY",
    "CLERK_SECRET_KEY",
)

_lock = threading.Lock()
_cache: dict[str, str] | None = None


def _load() -> dict[str, str]:
    settings = get_settings()
    values: dict[str, str] = {}
    if settings.secret_arns:
        import boto3

        client = boto3.client("secretsmanager", region_name=settings.region)
        for arn in settings.secret_arns:
            raw = client.get_secret_value(SecretId=arn)["SecretString"]
            for key, value in json.loads(raw).items():
                if key in KNOWN_KEYS and isinstance(value, str) and value.strip():
                    values[key] = value.strip()
    else:
        for key in KNOWN_KEYS:
            value = os.getenv(key, "").strip()
            if value:
                values[key] = value
    return values


def get_secret(name: str) -> str:
    """Return a secret value, or an empty string when it is not configured."""
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load()
        return _cache.get(name, "")


def reset_cache() -> None:
    """For tests."""
    global _cache
    with _lock:
        _cache = None
