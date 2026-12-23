"""Invoking the agent Lambdas, with automatic retries turned off.

In local mode (LOCAL_MODE=true) the handlers are called in-process instead.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import boto3
from botocore.config import Config

from backend.shared.config import get_settings

_local_handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}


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


def invoke_sync(function: str, payload: dict[str, Any], read_timeout: int) -> dict[str, Any]:
    if function in _local_handlers:
        return _local_handlers[function](payload)
    resp = _client(read_timeout).invoke(
        FunctionName=function, InvocationType="RequestResponse", Payload=json.dumps(payload).encode()
    )
    body = resp["Payload"].read()
    if resp.get("FunctionError"):
        raise RuntimeError(f"{function} failed: {resp['FunctionError']}")
    result: dict[str, Any] = json.loads(body or b"{}")
    return result


def invoke_async(function: str, payload: dict[str, Any]) -> None:
    if function in _local_handlers:
        import threading

        threading.Thread(target=_local_handlers[function], args=(payload,), daemon=True).start()
        return
    _client(10).invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(payload).encode())
