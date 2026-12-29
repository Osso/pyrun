"""Streaming console capture and the Pi bridge global."""

from __future__ import annotations

import io
import itertools
from collections.abc import Callable
from typing import Any

PiRequestHandler = Callable[[str, Any], Any]
ConsoleWriter = Callable[[str, str], None]
CONSOLE_LINE_LIMIT = 300


class StreamingConsole(io.TextIOBase):
    def __init__(
        self,
        stream: str,
        on_write: ConsoleWriter | None,
        next_order: Callable[[], int] | None = None,
    ) -> None:
        self._next_order = next_order or itertools.count().__next__
        self._on_write = on_write
        self._pending = ""
        self._pending_order: int | None = None
        self._stream = stream

    @property
    def pending_order(self) -> int | None:
        return self._pending_order

    def write(self, text: str) -> int:
        if not self._pending and text:
            self._pending_order = self._next_order()
        self._pending += text
        parts = self._pending.split("\n")
        self._pending = parts.pop()
        if self._on_write is not None:
            for complete_line in parts:
                self._on_write(self._stream, f"{complete_line}\n")
        if parts:
            self._pending_order = self._next_order() if self._pending else None
        return len(text)

    def flush(self) -> None:
        if self._pending and self._on_write is not None:
            self._on_write(self._stream, self._pending)
        self._pending = ""
        self._pending_order = None

    def writable(self) -> bool:
        return True


def flush_streaming_consoles(*consoles: StreamingConsole) -> None:
    ordered = sorted(
        consoles,
        key=lambda console: (
            console.pending_order is None,
            console.pending_order if console.pending_order is not None else 0,
        ),
    )
    for console in ordered:
        console.flush()


class PiFooter:
    def __init__(self, snapshot: Any) -> None:
        self._snapshot = snapshot

    def snapshot(self) -> Any:
        return self._snapshot


class PiAgents:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def spawn(self, params: Any) -> Any:
        return self._request_handler("agents.spawn", params)

    def wait(self) -> Any:
        return self._request_handler("agents.wait", None)

    def list(self, params: Any = None) -> Any:
        return self._request_handler("agents.list", params)

    def current(self) -> Any:
        return self._request_handler("agents.current", None)

    def select(self, agent_id: str) -> Any:
        return self._request_handler("agents.select", {"agentId": agent_id})


    def send_message(
        self,
        to_agent_id: str,
        body: str,
        *,
        to_session_id: str | None = None,
        to_host: str | None = None,
        thread_id: str | None = None,
        file_refs: list[dict[str, str]] | None = None,
    ) -> Any:
        params: dict[str, Any] = {"toAgentId": to_agent_id, "body": body}
        for key, value in (
            ("toSessionId", to_session_id),
            ("toHost", to_host),
            ("threadId", thread_id),
            ("fileRefs", file_refs),
        ):
            if value is not None:
                params[key] = value
        return self._request_handler("agents.send_message", params)

    def steer(
        self,
        agent_id: str,
        message: str,
        *,
        target_checkpoint: str = "next_model_call",
        file_refs: list[dict[str, str]] | None = None,
    ) -> Any:
        params: dict[str, Any] = {
            "agentId": agent_id,
            "message": message,
            "targetCheckpoint": target_checkpoint,
        }
        if file_refs is not None:
            params["fileRefs"] = file_refs
        return self._request_handler("agents.steer", params)


class PiMessages:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def enqueue(self, params: Any) -> Any:
        return self._request_handler("messages.enqueue", params)

    def last(self) -> Any:
        return self._request_handler("messages.last", None)

    def send(self, params: Any) -> Any:
        return self._request_handler("messages.send", params)


class PiModels:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def scoped(self) -> Any:
        return self._request_handler("models.scoped", None)

    def set(
        self, provider: str, model_id: str, thinking_level: str | None = None
    ) -> Any:
        params: dict[str, str] = {"provider": provider, "id": model_id}
        if thinking_level is not None:
            params["thinkingLevel"] = thinking_level
        return self._request_handler("models.set", params)


class PiTools:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def call(self, name: str, params: Any = None) -> Any:
        return self._request_handler("tools.call", {"name": name, "params": params})


class PiCommands:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def list(self) -> Any:
        return self._request_handler("commands.list", None)

    def run(self, name: str, args: str = "") -> Any:
        return self._request_handler("commands.run", {"name": name, "args": args})


class PiSessions:
    def __init__(self, request_handler: PiRequestHandler) -> None:
        self._request_handler = request_handler

    def resume(self, params: Any) -> Any:
        return self._request_handler("sessions.resume", params)


class PiBridge:
    def __init__(self, snapshot: Any, request_handler: PiRequestHandler) -> None:
        footer = snapshot.get("footer") if isinstance(snapshot, dict) else None
        self.footer = PiFooter(footer)
        self.agents = PiAgents(request_handler)
        self.messages = PiMessages(request_handler)
        self.models = PiModels(request_handler)
        self.tools = PiTools(request_handler)
        self.commands = PiCommands(request_handler)
        self.sessions = PiSessions(request_handler)
        self._request_handler = request_handler

    def compact(self, params: Any = None) -> Any:
        return self._request_handler("compact", params)

    def restart(self, params: Any = None) -> Any:
        return self._request_handler("restart", params)

    def web_search(self, query: str | dict[str, Any]) -> Any:
        if isinstance(query, str):
            query = {"query": query}
        return self.tools.call("web_search", query)


def build_streaming_consoles(
    console_history: list[str], console_writer: ConsoleWriter | None
) -> tuple[StreamingConsole, StreamingConsole]:
    """Create stdout/stderr consoles that share one event order and a bounded history."""
    console_order = itertools.count()

    def record_console(stream: str, text: str) -> None:
        console_history.append(text[:-1] if text.endswith("\n") else text)
        del console_history[:-CONSOLE_LINE_LIMIT]
        if console_writer is not None:
            console_writer(stream, text)

    stdout = StreamingConsole("stdout", record_console, console_order.__next__)
    stderr = StreamingConsole("stderr", record_console, console_order.__next__)
    return stdout, stderr

