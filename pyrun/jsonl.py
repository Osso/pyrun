from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, TextIO

from . import command_io
from .runtime import SessionStore, to_json_value


USAGE = "usage: pyrun-jsonl [--help]\n"


def main(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args = sys.argv[1:] if argv is None else argv
    input_stream = sys.stdin if stdin is None else stdin
    output_stream = sys.stdout if stdout is None else stdout
    error_stream = sys.stderr if stderr is None else stderr

    if args == ["--help"] or args == ["-h"]:
        output_stream.write(USAGE)
        output_stream.write("Read Pyrun evaluation requests as JSONL from standard input.\n")
        return 0
    if args:
        error_stream.write(USAGE)
        error_stream.write(f"pyrun-jsonl: unrecognized argument: {args[0]}\n")
        return 2
    if input_stream.isatty():
        error_stream.write(USAGE)
        error_stream.write("pyrun-jsonl expects JSONL on standard input.\n")
        return 0

    command_io.stop_commands_on_sigterm()
    return run_jsonl(input_stream, output_stream, error_stream)


def run_jsonl(stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    command_io.prune_stale_spills(command_io.SPILL_DIR, time.time())
    store = SessionStore()
    line_number = 0
    while True:
        line = stdin.readline()
        if line == "":
            break
        line_number += 1
        if not line.strip():
            continue
        result = handle_line(store, line, line_number, stdin=stdin, stdout=stdout)
        reply = json.dumps(result, separators=(",", ":"))
        command_io.remove_unseen_spills(reply)
        stdout.write(reply + "\n")
        stdout.flush()
    return 0


class InvalidRequest(Exception):
    def __init__(self, executed: str, message: str) -> None:
        super().__init__(message)
        self.executed = executed
        self.message = message


@dataclass(frozen=True)
class EvaluationRequest:
    code: str
    session_id: str
    pi: Any
    pi_bridge: bool
    stream_console: bool


def handle_line(
    store: SessionStore,
    line: str,
    line_number: int,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> dict[str, Any]:
    try:
        request = parse_request(line)
    except InvalidRequest as exc:
        return {
            "type": "error",
            "executed": exc.executed,
            "error": f"line {line_number}: {exc.message}",
        }
    channel = create_pi_channel(stdin, stdout) if request.pi_bridge else None
    try:
        return to_json_value(
            store.evaluate(
                request.code,
                session_id=request.session_id,
                pi=request.pi,
                pi_bridge=request.pi_bridge,
                pi_request_handler=channel.request if channel else None,
                console_writer=create_console_writer(stdout)
                if request.stream_console
                else None,
            )
        )
    except Exception as exc:  # noqa: BLE001 - protocol errors are returned to JSONL caller.
        return {"type": "error", "executed": request.code, "error": str(exc)}
    finally:
        if channel is not None:
            channel.close()


def parse_request(line: str) -> EvaluationRequest:
    try:
        request = json.loads(line)
    except json.JSONDecodeError as exc:
        raise InvalidRequest("", f"invalid JSON: {exc}") from exc
    if not isinstance(request, dict):
        raise InvalidRequest("", "request must be an object")
    code = request.get("code")
    if not isinstance(code, str):
        raise InvalidRequest("", "code must be a string")
    return EvaluationRequest(
        code=code,
        session_id=request_option(request, code, "session_id", "default"),
        pi=request.get("pi"),
        pi_bridge=request_option(request, code, "pi_bridge", False),
        stream_console=request_option(request, code, "stream_console", False),
    )


OPTION_TYPE_NAMES = {str: "a string", bool: "a boolean"}


def request_option(request: dict[str, Any], code: str, name: str, default: Any) -> Any:
    """Read an optional request field that must have the same type as its default."""
    value = request.get(name, default)
    if not isinstance(value, type(default)):
        raise InvalidRequest(code, f"{name} must be {OPTION_TYPE_NAMES[type(default)]}")
    return value


def create_console_writer(stdout: TextIO | None):
    if stdout is None:
        return None

    def write(stream: str, text: str) -> None:
        stdout.write(
            json.dumps(
                {"type": "console", "stream": stream, "text": text},
                separators=(",", ":"),
            )
            + "\n"
        )
        stdout.flush()

    return write


def create_pi_channel(
    stdin: TextIO | None, stdout: TextIO | None
) -> PiRequestChannel | None:
    if stdin is None or stdout is None:
        return None
    return PiRequestChannel(stdin, stdout)


class PiRequestChannel:
    """Pi bridge requests for one evaluation; safe to call from several threads.

    Each request carries an id that Pi echoes in its reply, so replies may arrive in any
    order. Only a thread with an outstanding request reads stdin, one at a time, and it
    hands each reply to the thread waiting for that id. No thread reads once every request
    has its reply, so stdin stays free for the next evaluation request.
    """

    def __init__(self, stdin: TextIO, stdout: TextIO) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._condition = threading.Condition()
        self._next_id = 0
        self._replies: dict[int, dict[str, Any]] = {}
        self._reading = False
        self._failure: str | None = None
        self._closed = False

    def close(self) -> None:
        """Refuse later requests: their ids would repeat those of a new evaluation."""
        self._closed = True

    def request(self, method: str, params: Any) -> Any:
        if self._closed:
            raise RuntimeError(
                "this pi bridge belongs to a finished evaluation; use the current `pi`"
            )
        with self._condition:
            self._next_id += 1
            request_id = self._next_id
            self._stdout.write(
                json.dumps(
                    {
                        "type": "pi_request",
                        "id": request_id,
                        "method": method,
                        "params": params,
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )
            self._stdout.flush()
            response = self._wait_for_reply(request_id)
        if "error" in response:
            raise RuntimeError(str(response["error"]))
        return response.get("result")

    def _wait_for_reply(self, request_id: int) -> dict[str, Any]:
        while request_id not in self._replies:
            if self._failure is not None:
                raise RuntimeError(self._failure)
            if self._reading:
                self._condition.wait()
                continue
            self._reading = True
            self._condition.release()
            try:
                line = self._stdin.readline()
            finally:
                self._condition.acquire()
                self._reading = False
            self._store_reply(line)
            self._condition.notify_all()
        return self._replies.pop(request_id)

    def _store_reply(self, line: str) -> None:
        try:
            self._replies.update([parse_pi_reply(line)])
        except RuntimeError as exc:
            self._failure = str(exc)


def parse_pi_reply(line: str) -> tuple[int, dict[str, Any]]:
    if line == "":
        raise RuntimeError("Pi bridge response stream ended")
    try:
        response = json.loads(line)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid Pi bridge response: {exc}") from exc
    if not isinstance(response, dict):
        raise RuntimeError("Pi bridge response must be an object")
    request_id = response.get("id")
    if not isinstance(request_id, int):
        raise RuntimeError("Pi bridge response has no id")
    return request_id, response


if __name__ == "__main__":
    raise SystemExit(main())
