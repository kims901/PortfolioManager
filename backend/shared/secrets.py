"""API keys. Locally from `.env`; in AWS from Parameter Store, read at cold start.

Each key is a SecureString parameter at SECRETS_PATH/<NAME> (for example
/portfolio-manager/secrets/OPENAI_API_KEY), written by the deploy workflow from
GitHub secrets. Lambda environment variables hold only the path and the names
this function may read (SECRET_NAMES), never the values. Values are cached for
the life of the container and are never logged or returned by any API.
"""

from __future__ import annotations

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
    if settings.secrets_path and settings.secret_names:
        import boto3

        client = boto3.client("ssm", region_name=settings.region)
        names = [n for n in settings.secret_names if n in KNOWN_KEYS]
        for i in range(0, len(names), 10):  # GetParameters takes at most 10 names
            batch = [f"{settings.secrets_path}/{n}" for n in names[i : i + 10]]
            # Optional keys that were never set have no parameter; they come back
            # in InvalidParameters and simply stay unset.
            resp = client.get_parameters(Names=batch, WithDecryption=True)
            for param in resp["Parameters"]:
                key = param["Name"].rsplit("/", 1)[-1]
                value = str(param.get("Value", "")).strip()
                if key in KNOWN_KEYS and value:
                    values[key] = value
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
