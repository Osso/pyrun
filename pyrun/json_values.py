"""Convert evaluation values into JSON-compatible data."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from .command_io import CommandResult
from .commands import CommandBuilder, CommandStream, ProcessHandle
from .data_helpers import HelperValue
from .http_client import HttpRequestBuilder, HttpResponse
from .search import SearchResult
from .tmux import TmuxProcessHandle


def to_json_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        # JSON has no NaN/Infinity; json.dumps would emit tokens consumers reject.
        return repr(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    for value_type, serialize in JSON_SERIALIZERS:
        if isinstance(value, value_type):
            return serialize(value)
    try:
        json.dumps(value)
    except TypeError:
        return repr(value)
    return value


def command_builder_to_json(value: CommandBuilder) -> dict[str, Any]:
    serialized = {
        "program": value.program,
        "args": list(value.args),
        "cwd": str(value.working_dir) if value.working_dir is not None else None,
        "env": to_json_value(value.env_overrides),
        "stdin": value.stdin,
    }
    if value.timeout_seconds is not None:
        serialized["timeout"] = value.timeout_seconds
    if value.output_path is not None:
        serialized["output"] = str(value.output_path)
    if value.file_targets:
        serialized["files"] = [[stream, str(path)] for stream, path in value.file_targets]
    if value.tmux_name is not None:
        serialized["tmux"] = value.tmux_name
    if value.capture_result:
        serialized["capture"] = True
    if value.stdin_source is not None:
        serialized["stdin_from"] = to_json_value(value.stdin_source)
    return serialized


def command_stream_to_json(value: CommandStream) -> dict[str, Any]:
    return {
        "stream": value.stream,
        "command": to_json_value(value.builder),
    }


def command_result_to_json(value: CommandResult) -> dict[str, Any]:
    return {
        "stdout": value.stdout,
        "stderr": value.stderr,
        "exit_code": value.exit_code,
        "upstream_results": to_json_value(value.upstream_results),
    }


def search_result_to_json(value: SearchResult) -> dict[str, Any]:
    return {
        "stdout": value.stdout,
        "stderr": value.stderr,
        "exit_code": value.exit_code,
        "text": value.text(),
        "lines": value.lines(),
        "json": value.json() if value.json_mode else None,
    }


def tmux_process_handle_to_json(value: TmuxProcessHandle) -> dict[str, Any]:
    return {
        "id": value.id,
        "pid": value.pid,
        "program": value.program,
        "args": list(value.args),
        "tmux": value.session_name,
    }


def process_handle_to_json(value: ProcessHandle) -> dict[str, Any]:
    return {
        "id": value.id,
        "pid": value.pid,
        "program": value.program,
        "args": list(value.args),
    }


def http_request_to_json(value: HttpRequestBuilder) -> dict[str, Any]:
    return {
        "method": value.method,
        "url": value.url,
        "options": to_json_value(value.options),
    }


def http_response_to_json(value: HttpResponse) -> dict[str, Any]:
    return {
        "status": value.status,
        "headers": to_json_value(value.headers),
        "body": list(value.body),
    }


def dict_to_json(value: dict[Any, Any]) -> dict[str, Any]:
    converted = {str(key): to_json_value(item) for key, item in value.items()}
    if len(converted) != len(value):
        raise ValueError("two dictionary keys become the same JSON key")
    return converted


# Checked in order with isinstance; the first matching type wins.
JSON_SERIALIZERS: tuple[tuple[type, Callable[[Any], Any]], ...] = (
    (CommandBuilder, command_builder_to_json),
    (CommandStream, command_stream_to_json),
    (CommandResult, command_result_to_json),
    (SearchResult, search_result_to_json),
    (TmuxProcessHandle, tmux_process_handle_to_json),
    (ProcessHandle, process_handle_to_json),
    (HttpRequestBuilder, http_request_to_json),
    (HttpResponse, http_response_to_json),
    (HelperValue, lambda value: to_json_value(value.value)),
    (bytes, list),
    (dict, dict_to_json),
    ((list, tuple), lambda value: [to_json_value(item) for item in value]),
)

