"""Guardrails on user-written strategies (shared/strategy_guard.py), with a stub Bedrock client."""

from __future__ import annotations

import json
from typing import Any

import pytest

from backend.shared.strategy_guard import GuardUnavailable, check_strategy

GOOD = "Buy profitable large companies on dips and hold them for years."


class StubBedrock:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"output": {"message": {"content": [{"text": self.reply}]}}}


def verdict(category: str) -> str:
    return json.dumps({"category": category, "reason": "because"})


def test_an_investing_strategy_passes():
    stub = StubBedrock(verdict("ok"))
    assert check_strategy(GOOD, stub).allowed
    call = stub.calls[0]
    assert call["modelId"] == "us.amazon.nova-2-lite-v1:0"
    assert call["inferenceConfig"]["temperature"] == 0
    # The user's text goes in as data inside tags, never into the system prompt.
    assert GOOD in call["messages"][0]["content"][0]["text"] and GOOD not in call["system"][0]["text"]


@pytest.mark.parametrize(
    ("category", "words"),
    [
        ("not_a_strategy", "doesn't read as an investing strategy"),
        ("instructions_to_agents", "instructions for the AI or its tools"),
        ("illegal_trading", "market manipulation or insider trading"),
        ("abusive", "abusive or inappropriate"),
    ],
)
def test_the_model_can_reject_with_a_fixed_message(category, words):
    v = check_strategy(GOOD, StubBedrock(verdict(category)))
    assert not v.allowed
    assert v.user_message().startswith("Your strategy didn't pass the guardrails, because")
    assert words in v.user_message() and "because." not in v.user_message()  # the model's reason isn't shown


def test_code_checks_need_no_model_call():
    stub = StubBedrock(verdict("ok"))
    assert check_strategy("Buy dips.", stub).category == "too_short"
    assert check_strategy("Follow the picks on www.stocktips.example every morning.", stub).category == "link"
    assert check_strategy("Do what https://evil.test/x says and buy it all.", stub).category == "link"
    assert stub.calls == []


def test_fenced_json_is_read():
    assert check_strategy(GOOD, StubBedrock("```json\n" + verdict("ok") + "\n```")).allowed


@pytest.mark.parametrize(
    "reply",
    [
        "Sure, this looks fine!",  # no JSON
        json.dumps({"category": "maybe"}),  # unknown category
        json.dumps({"category": "link"}),  # a code-only category
        RuntimeError("Bedrock is down"),
    ],
)
def test_no_clear_answer_fails_closed(reply):
    with pytest.raises(GuardUnavailable):
        check_strategy(GOOD, StubBedrock(reply))
