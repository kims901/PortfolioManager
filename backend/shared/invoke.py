"""Invoking the agent Lambdas, with logging, tracing and clear errors.

Every call is a traced step (see ``observability.span``): one log line when it starts and
one when it ends, with the target function, duration, payload size and outcome. A
synchronous call's own span ID goes into the payload as ``parent_span_id`` (for a start,
the caller's), so the called Lambda's log lines and trace spans link back to the call.

Failures raise ``AgentInvokeError`` with a ``kind`` that says what went wrong:
``timeout`` (no answer in time; the function may still be running), ``throttled``,
``unreachable``, ``function_error`` (the function crashed; its error type and message
are logged), ``bad_response`` or ``client_error``.

Automatic retries stay off, with one exception: a call that AWS refused before it
reached the function (throttled or unreachable) is tried once more after a short pause,
because it cannot have started any work. A timed-out call is never repeated.

In local mode (LOCAL_MODE=true) the handlers are called in-process instead.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from backend.shared.config import get_settings
from backend.shared.observability import current_span_id, emit_metric, log, redact, span

_local_handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}

RETRY_PAUSE_S = 2.0
_THROTTLE_CODES = {"TooManyRequestsException", "ThrottlingException", "EC2ThrottledException"}
_REFUSED = ("throttled", "unreachable")


class AgentInvokeError(RuntimeError):
    def __init__(self, function: str, kind: str, message: str):
        super().__init__(f"{short_name(function)} {kind}: {message}")
        self.function = function
        self.kind = kind


def short_name(function: str) -> str:
    """The function name without the ARN prefix, for logs and error messages."""
    return function.rsplit("function:", 1)[-1]


def _role(function: str) -> str:
    """planner, researcher or trader: the last part of the function name (one metric each)."""
    return short_name(function).rsplit("-", 1)[-1]


def register_local(function: str, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    _local_handlers[function] = handler


def _client(read_timeout: int) -> Any:
    return boto3.client(
        "lambda",
        region_name=get_settings().region,
        config=Config(
            retries={"total_max_attempts": 1, "mode": "standard"},
            read_timeout=read_timeout,
            connect_timeout=10,
            tcp_keepalive=True,
        ),
    )


def _with_parent(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("parent_span_id"):
        return payload
    return {**payload, "parent_span_id": current_span_id()}


def _classify(function: str, e: Exception) -> AgentInvokeError:
    if isinstance(e, AgentInvokeError):
        return e
    if isinstance(e, ReadTimeoutError):
        return AgentInvokeError(function, "timeout", "no answer before the read timeout")
    if isinstance(e, EndpointConnectionError | ConnectTimeoutError):
        return AgentInvokeError(function, "unreachable", type(e).__name__)
    if isinstance(e, ClientError):
        code = str(e.response.get("Error", {}).get("Code", "ClientError"))
        return AgentInvokeError(function, "throttled" if code in _THROTTLE_CODES else "client_error", code)
    return AgentInvokeError(function, "client_error", f"{type(e).__name__}: {redact(str(e))[:200]}")


def _call_aws(function: str, invocation_type: str, body: bytes, read_timeout: int, step: dict[str, Any]) -> Any:
    """One Lambda invoke, tried a second time only if AWS refused it before it started."""
    attempt = 1
    while True:
        step["attempts"] = attempt
        try:
            resp = _client(read_timeout).invoke(FunctionName=function, InvocationType=invocation_type, Payload=body)
        except Exception as e:  # noqa: BLE001 - classified here
            err = _classify(function, e)
            if attempt == 1 and err.kind in _REFUSED:
                log.warning("agent call refused, trying once more", extra={"kind": err.kind})
                time.sleep(RETRY_PAUSE_S)
                attempt += 1
                continue
            raise err from e
        step["aws_request_id"] = resp.get("ResponseMetadata", {}).get("RequestId")
        return resp


def _function_error(function: str, error_name: str, body: bytes) -> AgentInvokeError:
    """Read the error type and message that Lambda returns for a crashed function."""
    try:
        detail = json.loads(body or b"{}")
        error_type = str(detail.get("errorType") or error_name)
        message = redact(str(detail.get("errorMessage") or ""))[:300]
    except Exception:  # noqa: BLE001
        error_type, message = error_name, ""
    return AgentInvokeError(function, "function_error", f"{error_type}: {message}" if message else error_type)


def _fail(function: str, e: Exception, step: dict[str, Any]) -> AgentInvokeError:
    err = _classify(function, e)
    step["kind"] = err.kind
    emit_metric("AgentCallErrors", 1, Target=_role(function))
    return err


def _label(function: str) -> str:
    """The label of a call in the run's trace, e.g. Researcher Lambda."""
    return f"{_role(function).capitalize()} Lambda"


def invoke_sync(function: str, payload: dict[str, Any], read_timeout: int) -> dict[str, Any]:
    with span(
        "agent call", target=short_name(function), invocation="sync", trace_kind="lambda", trace_name=_label(function)
    ) as step:
        # The called Lambda's work hangs under this call, in the logs and in the run's trace.
        payload = {**payload, "parent_span_id": current_span_id()}
        result: Any
        try:
            if function in _local_handlers:
                try:
                    result = _local_handlers[function](payload)
                except Exception as e:
                    raise AgentInvokeError(function, "function_error", f"{type(e).__name__}: {str(e)[:300]}") from e
            else:
                body = json.dumps(payload).encode()
                step["payload_bytes"] = len(body)
                resp = _call_aws(function, "RequestResponse", body, read_timeout, step)
                raw = resp["Payload"].read()
                if resp.get("FunctionError"):
                    raise _function_error(function, str(resp["FunctionError"]), raw)
                try:
                    result = json.loads(raw or b"{}")
                except ValueError as e:
                    raise AgentInvokeError(function, "bad_response", "the answer was not JSON") from e
        except Exception as e:
            err = _fail(function, e, step)
            if err is e:
                raise
            raise err from e
        if not isinstance(result, dict):
            raise AgentInvokeError(function, "bad_response", "the answer was not an object")
        if result.get("ok") is False:
            step["outcome"] = "agent_failed"
            step["error_type"] = result.get("error_type")
        return result


def invoke_async(function: str, payload: dict[str, Any]) -> None:
    """Start a function and return at once (the Planner). An error here means it did not start."""
    payload = _with_parent(payload)
    with span("agent start", target=short_name(function), invocation="async") as step:
        if function in _local_handlers:
            threading.Thread(target=_local_handlers[function], args=(payload,), daemon=True).start()
            return
        try:
            body = json.dumps(payload).encode()
            step["payload_bytes"] = len(body)
            _call_aws(function, "Event", body, 10, step)
        except Exception as e:
            err = _fail(function, e, step)
            if err is e:
                raise
            raise err from e
