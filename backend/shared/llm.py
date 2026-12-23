"""Model provider routing, kept from the reference traders.py.

Automatic retries are disabled on every client (max_retries=0), so a failed
model call fails the step instead of silently repeating work.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from agents import OpenAIChatCompletionsModel, set_default_openai_client
from openai import AsyncOpenAI

from backend.shared.config import MODEL_CALL_TIMEOUT_S
from backend.shared.secrets import get_secret

DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
GROK_BASE_URL = "https://api.x.ai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


@lru_cache(maxsize=8)
def _client(base_url: str | None, key_name: str) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=base_url,
        api_key=get_secret(key_name) or "missing",
        max_retries=0,
        timeout=MODEL_CALL_TIMEOUT_S,
    )


def configure_default_client() -> None:
    set_default_openai_client(_client(None, "OPENAI_API_KEY"), use_for_tracing=False)


def get_model(model_name: str) -> Any:
    if "/" in model_name:
        return OpenAIChatCompletionsModel(
            model=model_name, openai_client=_client(OPENROUTER_BASE_URL, "OPENROUTER_API_KEY")
        )
    if "deepseek" in model_name:
        return OpenAIChatCompletionsModel(
            model=model_name, openai_client=_client(DEEPSEEK_BASE_URL, "DEEPSEEK_API_KEY")
        )
    if "grok" in model_name:
        return OpenAIChatCompletionsModel(model=model_name, openai_client=_client(GROK_BASE_URL, "GROK_API_KEY"))
    if "gemini" in model_name:
        return OpenAIChatCompletionsModel(model=model_name, openai_client=_client(GEMINI_BASE_URL, "GOOGLE_API_KEY"))
    return model_name


def provider_key_for(model_name: str) -> str:
    if "/" in model_name:
        return "OPENROUTER_API_KEY"
    for word, key in (("deepseek", "DEEPSEEK_API_KEY"), ("grok", "GROK_API_KEY"), ("gemini", "GOOGLE_API_KEY")):
        if word in model_name:
            return key
    return "OPENAI_API_KEY"


def model_available(model_name: str) -> bool:
    return bool(get_secret(provider_key_for(model_name)))
