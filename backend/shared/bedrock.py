"""Amazon Bedrock models for the OpenAI Agents SDK, through the Bedrock Converse API.

Every model the app offers (Amazon Nova, OpenAI GPT and DeepSeek on Bedrock) supports
Converse with client-side tool use, so one adapter covers them all. The agent loop, MCP
tools, the Researcher tool, guardrails and tracing stay in the Agents SDK; only the model
call goes to Bedrock.

How it works:
- The SDK hands us its input items (Responses format). The SDK's own Chat Completions
  converter turns them into chat messages and tools; this module maps those to Converse
  messages and toolSpecs, and maps the Converse reply back the same way.
- Structured output (output_type=ResearchFocus, ResearchBrief): Nova models don't support
  Bedrock's native JSON-schema mode, so for every model we put the JSON schema in the system
  prompt, take the JSON out of the reply, and validate it. If it doesn't validate we ask
  once more in the same model call, with the error. The SDK then validates it again.
- Credentials: the Lambda role in AWS. Locally the local server replaces AWS credentials
  with fake ones for its in-memory AWS mock, so Bedrock uses a named AWS profile
  (BEDROCK_AWS_PROFILE, default "default") and its real endpoint.
- No automatic retries (total_max_attempts=1), like the other model clients: a failed
  model call fails the step instead of silently repeating work.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Iterable
from functools import lru_cache
from typing import Any

from agents import (
    AgentOutputSchemaBase,
    Handoff,
    Model,
    ModelResponse,
    ModelSettings,
    ModelTracing,
    Tool,
    TResponseInputItem,
    Usage,
    generation_span,
)
from agents.exceptions import ModelBehaviorError, UserError
from agents.models.chatcmpl_converter import Converter
from agents.tracing import SpanError
from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageFunctionToolCall
from openai.types.chat.chat_completion_message_function_tool_call import Function
from openai.types.chat.chat_completion_message_tool_call import ChatCompletionMessageToolCallUnion

from backend.shared.config import MODEL_CALL_TIMEOUT_S, ModelOption, get_settings

JSON_INSTRUCTIONS = (
    "When you give your final answer, reply with only one JSON object that matches this JSON schema. "
    "No other text, no Markdown and no code fences.\nJSON schema:\n{schema}"
)
REPAIR_MESSAGE = (
    "Your last reply was not valid JSON for the required schema ({error}). Reply again with only the JSON object."
)


@lru_cache(maxsize=4)
def bedrock_client(region: str, profile: str, read_timeout: int) -> Any:
    import boto3
    from botocore.config import Config

    session = boto3.Session(profile_name=profile or None)
    return session.client(
        "bedrock-runtime",
        region_name=region,
        # Explicit endpoint: locally AWS_ENDPOINT_URL points every client at the moto server.
        endpoint_url=f"https://bedrock-runtime.{region}.amazonaws.com",
        config=Config(
            read_timeout=read_timeout,
            connect_timeout=10,
            retries={"mode": "standard", "total_max_attempts": 1},
        ),
    )


def _client(timeout_s: float | None) -> Any:
    settings = get_settings()
    # A named profile is only used locally. In Lambda the function's role signs every call.
    profile = (settings.bedrock_profile or "default") if settings.local_mode else ""
    return bedrock_client(settings.bedrock_region, profile, int(timeout_s or MODEL_CALL_TIMEOUT_S))


def converse_client(timeout_s: float) -> Any:
    """A bedrock-runtime client for a single Converse call outside the Agents SDK (strategy_guard)."""
    return _client(timeout_s)


class BedrockConverseModel(Model):
    def __init__(self, option: ModelOption, client: Any | None = None) -> None:
        self.option = option
        self._fixed_client = client  # tests pass a stub client

    # ---- the SDK's entry points ----

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None = None,
        conversation_id: str | None = None,
        prompt: Any | None = None,
    ) -> ModelResponse:
        wants_json = output_schema is not None and not output_schema.is_plain_text()
        system = system_instructions or ""
        if wants_json:
            assert output_schema is not None
            schema = json.dumps(output_schema.json_schema(), separators=(",", ":"))
            system = f"{system}\n\n{JSON_INSTRUCTIONS.format(schema=schema)}".strip()

        request = build_request(
            self.option, system, Converter.items_to_messages(input), tools, handoffs, model_settings
        )
        client = self._fixed_client or _client(model_settings.timeout)

        with generation_span(
            model=self.option.bedrock_id,
            model_config={
                "provider": "bedrock",
                "api": "converse",
                "max_tokens": request["inferenceConfig"]["maxTokens"],
            },
            disabled=tracing.is_disabled(),
        ) as span:
            try:
                resp = await asyncio.to_thread(client.converse, **request)
                usage = usage_from(resp)
                message, stop = message_from(resp)

                if wants_json and not message.tool_calls:
                    assert output_schema is not None
                    error = _json_error(output_schema, message.content)
                    if error:
                        # One more try in the same model call, with the reason.
                        request["messages"] = [
                            *request["messages"],
                            {"role": "assistant", "content": [{"text": message.content or "(empty)"}]},
                            {"role": "user", "content": [{"text": REPAIR_MESSAGE.format(error=error)}]},
                        ]
                        resp = await asyncio.to_thread(client.converse, **request)
                        usage.add(usage_from(resp))
                        message, stop = message_from(resp)
                    if not message.tool_calls:
                        message.content = extract_json(message.content or "")

                span.span_data.usage = {
                    "requests": usage.requests,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_tokens": usage.total_tokens,
                }
                if stop == "max_tokens" and not message.content and not message.tool_calls:
                    raise ModelBehaviorError("Bedrock stopped at maxTokens before any answer or tool call.")
                if stop in ("content_filtered", "guardrail_intervened") and not message.content:
                    message.refusal = "The model's content filter stopped this reply."
            except Exception as e:
                span.set_error(SpanError(message=f"Bedrock call failed: {type(e).__name__}", data={}))
                raise

        items = Converter.message_to_output_items(message, provider_data={"model": self.option.bedrock_id})
        return ModelResponse(
            output=items,
            usage=usage,
            response_id=None,
            request_id=(resp.get("ResponseMetadata") or {}).get("RequestId"),
        )

    async def stream_response(  # type: ignore[override]
        self, *args: Any, **kwargs: Any
    ) -> AsyncIterator[Any]:
        raise UserError("Streaming is not used by this app's Bedrock models.")
        yield  # pragma: no cover  (makes this an async generator)


# ---- request: chat messages -> Converse ----


def build_request(
    option: ModelOption,
    system: str,
    messages: Iterable[Any],
    tools: list[Tool],
    handoffs: list[Handoff],
    settings: ModelSettings,
) -> dict[str, Any]:
    system_blocks = [{"text": system}] if system else []
    converse: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        if role in ("system", "developer"):
            text = _text(msg.get("content"))
            if text:
                system_blocks.append({"text": text})
        elif role == "user":
            _append(converse, "user", [{"text": t} for t in [_text(msg.get("content"))] if t])
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = _text(msg.get("content"))
            if text:
                blocks.append({"text": text})
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                blocks.append(
                    {
                        "toolUse": {
                            "toolUseId": call["id"],
                            "name": fn.get("name", ""),
                            "input": _json_object(fn.get("arguments")),
                        }
                    }
                )
            _append(converse, "assistant", blocks)
        elif role == "tool":
            result = _text(msg.get("content")) or "(no output)"
            _append(
                converse,
                "user",
                [{"toolResult": {"toolUseId": msg["tool_call_id"], "content": [{"text": result}]}}],
            )
    if not converse or converse[0]["role"] != "user":
        converse.insert(0, {"role": "user", "content": [{"text": "Begin."}]})

    request: dict[str, Any] = {
        "modelId": option.bedrock_id,
        "messages": converse,
        "inferenceConfig": {"maxTokens": settings.max_tokens or option.max_tokens},
    }
    if system_blocks:
        request["system"] = system_blocks
    if settings.temperature is not None:
        request["inferenceConfig"]["temperature"] = settings.temperature
    if settings.top_p is not None:
        request["inferenceConfig"]["topP"] = settings.top_p

    specs = [Converter.tool_to_openai(t) for t in tools] + [Converter.convert_handoff_tool(h) for h in handoffs]
    if specs:
        tool_config: dict[str, Any] = {
            "tools": [
                {
                    "toolSpec": {
                        "name": s["function"]["name"],
                        "description": s["function"].get("description") or s["function"]["name"],
                        "inputSchema": {"json": s["function"].get("parameters") or {"type": "object"}},
                    }
                }
                for s in specs
            ]
        }
        choice = settings.tool_choice
        if choice == "required":
            tool_config["toolChoice"] = {"any": {}}
        elif isinstance(choice, str) and choice not in ("auto", "none"):
            tool_config["toolChoice"] = {"tool": {"name": choice}}
        request["toolConfig"] = tool_config
    return request


def _append(messages: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]) -> None:
    """Converse wants user and assistant turns to alternate, so merge neighbours with one role
    (for example several tool results in a row)."""
    if not blocks:
        return
    if messages and messages[-1]["role"] == role:
        messages[-1]["content"].extend(blocks)
    else:
        messages.append({"role": role, "content": blocks})


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if isinstance(part, dict):
            parts.append(str(part.get("text") or part.get("refusal") or ""))
        else:
            parts.append(str(getattr(part, "text", "") or ""))
    return "\n".join(p for p in parts if p)


def _json_object(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {"value": value}


# ---- response: Converse -> chat message ----


def message_from(resp: dict[str, Any]) -> tuple[ChatCompletionMessage, str]:
    texts: list[str] = []
    calls: list[ChatCompletionMessageToolCallUnion] = []
    for block in ((resp.get("output") or {}).get("message") or {}).get("content") or []:
        if "text" in block:
            texts.append(block["text"])
        elif "toolUse" in block:
            use = block["toolUse"]
            calls.append(
                ChatCompletionMessageFunctionToolCall(
                    id=use["toolUseId"],
                    type="function",
                    function=Function(name=use["name"], arguments=json.dumps(use.get("input") or {})),
                )
            )
        # reasoningContent blocks are not passed on: the app doesn't show or replay them.
    text = "\n".join(t for t in texts if t).strip()
    message = ChatCompletionMessage(role="assistant", content=text or None, tool_calls=calls or None)
    return message, str(resp.get("stopReason") or "")


def usage_from(resp: dict[str, Any]) -> Usage:
    u = resp.get("usage") or {}
    inp, out = int(u.get("inputTokens") or 0), int(u.get("outputTokens") or 0)
    return Usage(requests=1, input_tokens=inp, output_tokens=out, total_tokens=int(u.get("totalTokens") or inp + out))


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def extract_json(text: str) -> str:
    """Take the JSON object out of a reply that may have code fences or a sentence around it."""
    text = text.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    return text


def _json_error(schema: AgentOutputSchemaBase, content: str | None) -> str:
    """Return a short reason the reply doesn't validate, or an empty string when it does."""
    try:
        schema.validate_json(extract_json(content or ""))
    except ModelBehaviorError as e:
        return str(e)[:300] or "invalid JSON"
    return ""
