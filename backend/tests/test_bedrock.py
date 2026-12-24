"""The Bedrock Converse adapter, with a stub Bedrock client (no AWS calls)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from agents import Agent, RunConfig, Runner, function_tool
from agents.exceptions import UserError
from botocore.exceptions import ClientError

from backend.agents.common import classify_error
from backend.shared.bedrock import BedrockConverseModel, bedrock_client, extract_json
from backend.shared.config import DEFAULT_MODEL, MODEL_OPTIONS, MODELS_BY_ID, PLANNER_MODEL
from backend.shared.llm import get_model
from backend.shared.models import ResearchFocus

NO_TRACE = RunConfig(tracing_disabled=True)


class StubBedrock:
    """Returns the queued Converse replies in order and records each request."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def converse(self, **request: Any) -> dict[str, Any]:
        self.requests.append(json.loads(json.dumps(request)))
        return self.replies.pop(0)


def text_reply(text: str, tokens: tuple[int, int] = (100, 20)) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1], "totalTokens": sum(tokens)},
        "ResponseMetadata": {"RequestId": "req-1"},
    }


def tool_reply(name: str, args: dict[str, Any], use_id: str = "tooluse_1") -> dict[str, Any]:
    return {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {"text": "Let me check."},
                    {"toolUse": {"toolUseId": use_id, "name": name, "input": args}},
                ],
            }
        },
        "stopReason": "tool_use",
        "usage": {"inputTokens": 50, "outputTokens": 10, "totalTokens": 60},
    }


FOCUS = {"focus": "Look at chip makers.", "symbols": ["NVDA"], "reason": "Fits the growth strategy."}


def test_every_option_resolves_to_bedrock_and_defaults_are_amazon():
    assert MODELS_BY_ID[DEFAULT_MODEL].provider == "Amazon"
    assert MODELS_BY_ID[PLANNER_MODEL].provider == "Amazon"
    assert {m.provider for m in MODEL_OPTIONS} == {"Amazon", "OpenAI", "DeepSeek"}
    for option in MODEL_OPTIONS:
        model = get_model(option.id)
        assert isinstance(model, BedrockConverseModel) and model.option.bedrock_id == option.bedrock_id
    with pytest.raises(UserError):
        get_model("gpt-5.4-mini")
    # Every Bedrock ID is covered by the BedrockModels IAM statement's patterns.
    patterns = ("us.amazon.nova-", "us.openai.gpt-", "openai.gpt-", "deepseek.")
    assert all(m.bedrock_id.startswith(patterns) for m in MODEL_OPTIONS)


async def test_structured_output_from_fenced_json():
    stub = StubBedrock([text_reply("Here you go:\n```json\n" + json.dumps(FOCUS) + "\n```")])
    agent = Agent(
        name="Planner",
        instructions="Pick a focus.",
        model=BedrockConverseModel(MODELS_BY_ID[DEFAULT_MODEL], client=stub),
        output_type=ResearchFocus,
    )
    result = await Runner.run(agent, "Strategy: growth.", run_config=NO_TRACE)
    assert result.final_output == ResearchFocus(**FOCUS)

    req = stub.requests[0]
    assert req["modelId"] == "us.amazon.nova-2-lite-v1:0"
    assert req["messages"] == [{"role": "user", "content": [{"text": "Strategy: growth."}]}]
    system = req["system"][0]["text"]
    assert system.startswith("Pick a focus.") and '"focus"' in system and "JSON schema" in system
    assert "toolConfig" not in req


async def test_invalid_json_is_repaired_once_in_the_same_model_call():
    stub = StubBedrock([text_reply("I think chips look good."), text_reply(json.dumps(FOCUS), (120, 30))])
    agent = Agent(
        name="Planner",
        instructions="Pick a focus.",
        model=BedrockConverseModel(MODELS_BY_ID[DEFAULT_MODEL], client=stub),
        output_type=ResearchFocus,
    )
    result = await Runner.run(agent, "Strategy: growth.", max_turns=1, run_config=NO_TRACE)
    assert result.final_output.symbols == ["NVDA"]
    assert len(stub.requests) == 2
    retry = stub.requests[1]["messages"]
    assert retry[-2] == {"role": "assistant", "content": [{"text": "I think chips look good."}]}
    assert "not valid JSON" in retry[-1]["content"][0]["text"]
    usage = result.context_wrapper.usage
    assert (usage.requests, usage.input_tokens, usage.output_tokens) == (2, 220, 50)


async def test_tool_calls_round_trip_as_tool_use_and_tool_result():
    calls: list[str] = []

    @function_tool
    def get_price(symbol: str) -> str:
        """Current price of a stock."""
        calls.append(symbol)
        return f"{symbol} is 101.50"

    stub = StubBedrock(
        [tool_reply("get_price", {"symbol": "AAPL"}), text_reply("Bought nothing; AAPL is fairly priced.")]
    )
    agent = Agent(
        name="Trader",
        instructions="Trade carefully.",
        model=BedrockConverseModel(MODELS_BY_ID["openai.gpt-5.6-luna"], client=stub),
        tools=[get_price],
    )
    result = await Runner.run(agent, "Run the trade step.", run_config=NO_TRACE)
    assert calls == ["AAPL"]
    assert result.final_output == "Bought nothing; AAPL is fairly priced."

    first, second = stub.requests
    assert first["modelId"] == "us.openai.gpt-5.6-luna"
    assert first["inferenceConfig"]["maxTokens"] == 16000
    spec = first["toolConfig"]["tools"][0]["toolSpec"]
    assert spec["name"] == "get_price" and spec["description"] == "Current price of a stock."
    assert spec["inputSchema"]["json"]["properties"]["symbol"]["type"] == "string"

    roles = [m["role"] for m in second["messages"]]
    assert roles == ["user", "assistant", "user"]  # turns alternate
    assistant, tool_result = second["messages"][1]["content"], second["messages"][2]["content"]
    assert {"toolUse": {"toolUseId": "tooluse_1", "name": "get_price", "input": {"symbol": "AAPL"}}} in assistant
    assert tool_result == [{"toolResult": {"toolUseId": "tooluse_1", "content": [{"text": "AAPL is 101.50"}]}}]


def test_extract_json():
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json('Sure. {"a": {"b": 2}} Done.') == '{"a": {"b": 2}}'
    assert extract_json('{"a": 1}') == '{"a": 1}'


def test_bedrock_errors_are_classified():
    def err(code: str) -> ClientError:
        return ClientError({"Error": {"Code": code, "Message": "account 123 secret detail"}}, "Converse")

    assert classify_error(err("ThrottlingException"))[0] == "model_rate_limited"
    assert classify_error(err("AccessDeniedException")) == ("model_auth", "Bedrock AccessDeniedException")
    assert classify_error(err("ValidationException"))[0] == "model_api_error"
    assert classify_error(err("ModelTimeoutException"))[0] == "timeout"


def test_client_uses_the_real_bedrock_endpoint_even_with_a_local_aws_mock(monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:5005")
    bedrock_client.cache_clear()
    client = bedrock_client("us-east-1", "", 90)
    assert client.meta.endpoint_url == "https://bedrock-runtime.us-east-1.amazonaws.com"
    assert client.meta.config.retries["total_max_attempts"] == 1
    bedrock_client.cache_clear()
