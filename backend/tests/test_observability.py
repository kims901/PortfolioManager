"""Structured logs, tracing across agent calls, invoke error handling and error kinds."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from agents.exceptions import MaxTurnsExceeded
from botocore.exceptions import ClientError, ReadTimeoutError

from backend.agents.common import ToolServerError, classify_error
from backend.shared import invoke
from backend.shared.invoke import AgentInvokeError, invoke_sync
from backend.shared.observability import _JsonFormatter, log, log_context, span


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(_JsonFormatter())
        self.lines: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def logs() -> Iterator[list[dict[str, Any]]]:
    handler = _Collect()
    root = logging.getLogger()
    root.addHandler(handler)
    yield handler.lines
    root.removeHandler(handler)


def test_context_fields_are_on_every_line_and_secrets_are_redacted(logs):
    with log_context(run_id="r-1", user="abc123"):
        log.info("calling with sk-abcdefghijklmnopqrstuvwxyz", extra={"tokens": 5, "skip": None})
    line = logs[-1]
    assert line["run_id"] == "r-1" and line["user"] == "abc123" and line["tokens"] == 5
    assert "sk-abc" not in line["message"] and "[redacted]" in line["message"]
    assert "skip" not in line and line["time"].endswith("Z")
    log.info("outside")
    assert "run_id" not in logs[-1]


def test_spans_nest_and_record_duration_and_outcome(logs):
    with log_context(run_id="r-1"), span("run") as outer:
        with span("research", purpose="initial") as inner:
            inner["tokens"] = 7
        outer["outcome"] = "failed"
    started = {line["span"]: line for line in logs if line["message"].endswith("started")}
    finished = {line["span"]: line for line in logs if line["message"].endswith("finished")}
    assert started["research"]["parent_span_id"] == started["run"]["span_id"]
    assert finished["research"]["tokens"] == 7 and finished["research"]["outcome"] == "ok"
    assert finished["run"]["outcome"] == "failed" and finished["run"]["level"] == "WARNING"
    assert all("duration_ms" in line for line in finished.values())
    assert all(line["run_id"] == "r-1" for line in logs)


def test_a_failure_is_logged_with_its_traceback_once(logs):
    with pytest.raises(ValueError), span("outer"), span("inner"):
        raise ValueError("bad input")
    failed = [line for line in logs if line["message"].endswith("failed")]
    assert [line["span"] for line in failed] == ["inner", "outer"]
    assert "Traceback" in failed[0]["traceback"] and "traceback" not in failed[1]
    assert failed[1]["error_type"] == "ValueError"


def test_a_parent_span_id_from_another_lambda_is_kept(logs):
    with span("research", parent_span_id="abc"):
        pass
    assert logs[0]["parent_span_id"] == "abc"


# ---------------------------------------------------------------- invoking agent Lambdas


def _response(body: dict[str, Any], function_error: str | None = None) -> dict[str, Any]:
    resp: dict[str, Any] = {
        "Payload": io.BytesIO(json.dumps(body).encode()),
        "ResponseMetadata": {"RequestId": "req-1"},
    }
    if function_error:
        resp["FunctionError"] = function_error
    return resp


@pytest.fixture
def lambda_client(monkeypatch):
    client = mock.Mock()
    monkeypatch.setattr(invoke, "_client", lambda _timeout: client)
    monkeypatch.setattr(invoke, "RETRY_PAUSE_S", 0)
    return client


def test_the_callers_span_travels_in_the_payload(lambda_client):
    lambda_client.invoke.return_value = _response({"ok": True})
    with span("run"):
        assert invoke_sync("researcher", {"user_id": "u"}, 10) == {"ok": True}
    sent = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
    assert sent["user_id"] == "u" and sent["parent_span_id"]


def test_a_crashed_function_raises_with_its_error_type(lambda_client, logs):
    lambda_client.invoke.return_value = _response(
        {"errorType": "KeyError", "errorMessage": "'brief'", "stackTrace": ["..."]}, function_error="Unhandled"
    )
    with pytest.raises(AgentInvokeError) as err:
        invoke_sync("arn:aws:lambda:us-east-1:1:function:pm-backend-trader", {}, 10)
    assert err.value.kind == "function_error"
    assert "pm-backend-trader function_error: KeyError: 'brief'" in str(err.value)
    finished = [line for line in logs if line["message"] == "agent call failed"]
    assert finished and finished[0]["kind"] == "function_error"


def test_a_throttled_call_is_tried_once_more(lambda_client):
    throttled = ClientError({"Error": {"Code": "TooManyRequestsException"}}, "Invoke")
    lambda_client.invoke.side_effect = [throttled, _response({"ok": True})]
    assert invoke_sync("researcher", {}, 10) == {"ok": True}
    assert lambda_client.invoke.call_count == 2


def test_a_timed_out_call_is_never_repeated(lambda_client):
    lambda_client.invoke.side_effect = ReadTimeoutError(endpoint_url="https://lambda")
    with pytest.raises(AgentInvokeError) as err:
        invoke_sync("researcher", {}, 10)
    assert err.value.kind == "timeout" and lambda_client.invoke.call_count == 1


def test_a_local_handler_error_is_reported_as_a_function_error(monkeypatch):
    def broken(_payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setitem(invoke._local_handlers, "local-researcher", broken)
    with pytest.raises(AgentInvokeError) as err:
        invoke_sync("local-researcher", {}, 10)
    assert err.value.kind == "function_error" and "RuntimeError: boom" in str(err.value)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimeoutError(), "timeout"),
        (MaxTurnsExceeded("too many turns"), "max_turns"),
        (ToolServerError("tool server fetch did not start"), "tool_server_error"),
        (KeyError("x"), "unexpected"),
    ],
)
def test_agent_errors_are_sorted_into_kinds(error, kind):
    assert classify_error(error)[0] == kind
