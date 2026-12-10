from __future__ import annotations

import ast
import base64
import builtins
import contextlib
import codecs
import csv
import fnmatch
import fcntl
import glob as glob_module
import io
import itertools
import json
import locale
import math
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import Any

from .path_search import accelerate_path_searches


def command_process_options() -> dict[str, Any]:
    if os.name == "posix":
        return {"start_new_session": True}
    creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return {"creationflags": creation_flags} if creation_flags else {}


def kill_command_process_group(process: subprocess.Popen[Any]) -> bool:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return True
        except ProcessLookupError:
            return False

    try:
        process.kill()
        return True
    except ProcessLookupError:
        return False


class TextNamespace:
    def lines(
        self, value: Any, start: int | None = None, end: int | None = None
    ) -> list[str]:
        lines = str(value).splitlines()
        if start is None and end is None:
            return lines
        first = 1 if start is None else start
        last = first if end is None else end
        return lines[max(first - 1, 0) : last]

    def range(self, value: Any, start: int, end: int | None = None) -> list[str]:
        return self.lines(value, start, end)

    def line_count(self, value: Any) -> int:
        return len(str(value).splitlines())

    def word_count(self, value: Any) -> int:
        return len(str(value).split())

    def head(self, value: Any, count: int = 10) -> list[str]:
        return self.lines(value)[:count]

    def tail(self, value: Any, count: int = 10) -> list[str]:
        return self.lines(value)[-count:]

    def split_row(self, value: Any, separator: str = "\n") -> list[str]:
        return str(value).split(separator)

    def split_words(self, value: Any) -> list[str]:
        return str(value).split()

    def trim(self, value: Any) -> str:
        return str(value).strip()

    def trimmed(self, value: Any) -> str:
        return self.trim(value)

    def replace_text(self, value: Any, old: Any, new: Any) -> str:
        return str(value).replace(str(old), str(new))

    def json(self, value: Any) -> Any:
        return json.loads(str(value))

    def json_lines(self, value: Any) -> list[Any]:
        return [json.loads(line) for line in str(value).splitlines() if line]

    def jsonl(self, value: Any) -> list[Any]:
        return self.json_lines(value)

    def lower(self, value: Any) -> str:
        return str(value).lower()

    def upper(self, value: Any) -> str:
        return str(value).upper()

    def chars(self, value: Any) -> list[str]:
        return list(str(value))

    def bytes_count(self, value: Any) -> int:
        return len(str(value).encode())

    def byte_count(self, value: Any) -> int:
        return self.bytes_count(value)

    def byte_array(self, value: Any) -> list[int]:
        return list(str(value).encode())

    def csv(self, value: Any) -> Any:
        return parse_or_serialize_delimited(value, ",")

    def tsv(self, value: Any) -> Any:
        return parse_or_serialize_delimited(value, "\t")


class SeqNamespace:
    def containing(self, values: list[Any], needle: Any) -> list[Any]:
        return [value for value in values if str(needle) in str(value)]

    def not_containing(self, values: list[Any], needle: Any) -> list[Any]:
        return [value for value in values if str(needle) not in str(value)]

    def starts_with(self, values: list[Any], prefix: Any) -> list[Any]:
        return [value for value in values if str(value).startswith(str(prefix))]

    def ends_with(self, values: list[Any], suffix: Any) -> list[Any]:
        return [value for value in values if str(value).endswith(str(suffix))]

    def matching(self, values: list[Any], pattern: str) -> list[Any]:
        compiled = re.compile(pattern)
        return [value for value in values if compiled.search(str(value))]

    def not_matching(self, values: list[Any], pattern: str) -> list[Any]:
        compiled = re.compile(pattern)
        return [value for value in values if not compiled.search(str(value))]

    def glob(self, values: list[Any], pattern: str) -> list[Any]:
        return [value for value in values if fnmatch.fnmatch(str(value), pattern)]

    def not_glob(self, values: list[Any], pattern: str) -> list[Any]:
        return [value for value in values if not fnmatch.fnmatch(str(value), pattern)]

    def first(self, values: list[Any]) -> Any:
        return values[0] if values else None

    def last(self, values: list[Any]) -> Any:
        return values[-1] if values else None

    def take(self, values: list[Any], count: int) -> list[Any]:
        return values[:count]

    def head(self, values: list[Any], count: int = 10) -> list[Any]:
        return self.take(values, count)

    def tail(self, values: list[Any], count: int = 10) -> list[Any]:
        if count <= 0:
            return []
        return values[-count:]

    def join_text(self, values: list[Any], separator: str = "") -> str:
        return separator.join(str(value) for value in values)

    def unique(self, values: list[Any]) -> list[Any]:
        unique_values: list[Any] = []
        for value in values:
            if value not in unique_values:
                unique_values.append(value)
        return unique_values

    def compact(self, values: list[Any]) -> list[Any]:
        return [value for value in values if value]

    def default(self, values: list[Any], value: Any) -> list[Any]:
        return [value if item is None or item == "" else item for item in values]

    def wrap(self, values: list[Any], name: str) -> list[dict[str, Any]]:
        return [{name: value} for value in values]

    def enumerate(self, values: list[Any]) -> list[dict[str, Any]]:
        return [
            {"index": index, "item": value}
            for index, value in builtins.enumerate(values)
        ]

    def is_empty(self, values: list[Any]) -> bool:
        return len(values) == 0

    def is_not_empty(self, values: list[Any]) -> bool:
        return not self.is_empty(values)

    def any(self, values: list[Any], predicate_or_value: Any = None) -> bool:
        if predicate_or_value is None:
            return builtins.any(values)
        if callable(predicate_or_value):
            return builtins.any(predicate_or_value(value) for value in values)
        return builtins.any(value == predicate_or_value for value in values)

    def all(self, values: list[Any], predicate_or_value: Any = None) -> bool:
        if predicate_or_value is None:
            return builtins.all(values)
        if callable(predicate_or_value):
            return builtins.all(predicate_or_value(value) for value in values)
        return builtins.all(value == predicate_or_value for value in values)

    def sum(self, values: list[Any]) -> Any:
        return builtins.sum(self._numeric_values(values))

    def avg(self, values: list[Any]) -> Any:
        numeric = self._numeric_values(values)
        return builtins.sum(numeric) / len(numeric) if numeric else None

    def min(self, values: list[Any]) -> Any:
        numeric = self._numeric_values(values)
        return builtins.min(numeric) if numeric else None

    def max(self, values: list[Any]) -> Any:
        numeric = self._numeric_values(values)
        return builtins.max(numeric) if numeric else None

    def round(self, values: list[Any], digits: int = 0) -> list[Any]:
        return [self._round_value(value, digits) for value in values]

    def _round_value(self, value: Any, digits: int) -> int | float | None:
        numeric = self._coerce_number(value)
        if numeric is None:
            return None
        return builtins.round(numeric, digits)

    def _numeric_values(self, values: list[Any]) -> list[int | float]:
        return [
            numeric
            for value in values
            if (numeric := self._coerce_number(value)) is not None
        ]

    def _coerce_number(self, value: Any) -> int | float | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int | float):
            return value
        if isinstance(value, str):
            try:
                number = float(value)
            except ValueError:
                return None
            return int(number) if number.is_integer() else number
        return None

    def lengths(self, values: list[Any]) -> list[int]:
        return [len(value) for value in values]

    def lower(self, values: list[Any]) -> list[str]:
        return [str(value).lower() for value in values]

    def upper(self, values: list[Any]) -> list[str]:
        return [str(value).upper() for value in values]

    def sorted(self, values: list[Any]) -> list[Any]:
        return builtins.sorted(values)

    def reversed(self, values: list[Any]) -> list[Any]:
        return list(builtins.reversed(values))

    def get(self, values: list[Any], path: str) -> list[Any]:
        return [get_path(value, path) for value in values]

    def pluck(self, values: list[Any], path: str) -> list[Any]:
        return self.get(values, path)

    def values_of(self, values: list[Any], path: str) -> list[Any]:
        return self.get(values, path)

    def select(self, values: list[Any], *fields: str) -> list[dict[str, Any]]:
        return [select_fields(value, fields) for value in values]

    def reject(self, values: list[Any], *fields: str) -> list[dict[str, Any]]:
        return [reject_fields(value, fields) for value in values]

    def where(self, values: list[Any], predicate_or_dict: Any) -> list[Any]:
        if callable(predicate_or_dict):
            return [value for value in values if predicate_or_dict(value)]
        return [value for value in values if matches_filter(value, predicate_or_dict)]

    def to_csv(self, rows: list[Any]) -> str:
        return serialize_delimited_rows(rows, ",")

    def to_tsv(self, rows: list[Any]) -> str:
        return serialize_delimited_rows(rows, "\t")

    def to_json_lines(self, rows: list[Any]) -> str:
        return "\n".join(json.dumps(row) for row in rows) + ("\n" if rows else "")


class ObjNamespace:
    def get(self, value: dict[Any, Any], path: str) -> Any:
        return get_path(value, path)

    def select(self, value: dict[Any, Any], *fields: str) -> dict[str, Any]:
        return select_fields(value, fields)

    def reject(self, value: dict[Any, Any], *fields: str) -> dict[str, Any]:
        return reject_fields(value, fields)

    def rename(self, value: dict[Any, Any], mapping: dict[str, str]) -> dict[str, Any]:
        return {mapping.get(str(key), str(key)): item for key, item in value.items()}

    def insert(self, value: dict[Any, Any], key: str, item: Any) -> dict[str, Any]:
        return {**value, key: item}

    def update(
        self, value: dict[Any, Any], key: str, value_or_fn: Any
    ) -> dict[str, Any]:
        item = value_or_fn(value.get(key)) if callable(value_or_fn) else value_or_fn
        return {**value, key: item}

    def merge(self, value: dict[Any, Any], other: dict[Any, Any]) -> dict[str, Any]:
        return {**value, **other}

    def columns(self, value: dict[Any, Any]) -> list[str]:
        return [str(key) for key in value.keys()]

    def values(self, value: dict[Any, Any]) -> list[Any]:
        return list(value.values())

    def entries(self, value: dict[Any, Any]) -> list[list[Any]]:
        return [[key, item] for key, item in value.items()]

    def items(self, value: dict[Any, Any]) -> list[list[Any]]:
        return self.entries(value)


@dataclass(frozen=True)
class HelperValue:
    value: Any

    def __getattr__(self, name: str) -> Any:
        namespace = helper_namespace_for(self.value)
        method = getattr(namespace, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            result = method(self.value, *args, **kwargs)
            return wrap_helper_result(result)

        return call


def helper_namespace_for(value: Any) -> Any:
    if isinstance(value, str):
        return TextNamespace()
    if isinstance(value, dict):
        return ObjNamespace()
    if isinstance(value, (list, tuple)):
        return SeqNamespace()
    raise TypeError(f"no helper wrapper for {type(value).__name__}")


def wrap_helper_result(value: Any) -> Any:
    if isinstance(value, (str, list, tuple, dict)):
        return HelperValue(value)
    return value


def hr(value: Any) -> HelperValue:
    helper_namespace_for(value)
    return HelperValue(value)


def get_path(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        current = get_path_part(current, part)
    return current


def get_path_part(value: Any, part: str) -> Any:
    if isinstance(value, dict):
        return value.get(part)
    if isinstance(value, (list, tuple)) and part.isdigit():
        index = int(part)
        return value[index] if index < len(value) else None
    return getattr(value, part, None)


def select_fields(value: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: get_path(value, field) for field in fields}


def reject_fields(value: dict[Any, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    rejected = set(fields)
    return {str(key): item for key, item in value.items() if str(key) not in rejected}


def matches_filter(value: Any, expected: dict[str, Any]) -> bool:
    return builtins.all(
        get_path(value, path) == item for path, item in expected.items()
    )


class AttrDict(dict):
    """Dictionary with attribute access for ctx."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


TEXT_ENCODING = "utf-8" if sys.flags.utf8_mode else locale.getencoding()
PIPE_READ_BYTES = 64 * 1024
# In-memory limit per captured command stream. Beyond it the whole stream goes
# to a file in /var/tmp; /tmp can be RAM-backed tmpfs.
CAPTURE_LIMIT_CHARS = 64 * 1024 * 1024
SPILL_DIR = Path("/var/tmp")
SPILL_RETENTION_SECONDS = 3600


def prune_stale_spills(directory: Path, now: float) -> None:
    cutoff = now - SPILL_RETENTION_SECONDS
    uid = os.getuid()
    for pattern in ("pyrun-stdout-*.log", "pyrun-stderr-*.log"):
        for path in directory.glob(pattern):
            try:
                stat = path.stat()
                if stat.st_uid != uid or stat.st_mtime >= cutoff:
                    continue
                with path.open("a+") as candidate:
                    try:
                        fcntl.flock(candidate.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    path.unlink()
            except OSError:
                continue


class StreamCapture:
    """Keep a command stream in memory up to CAPTURE_LIMIT_CHARS, then spill it whole to a file."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.head: list[str] = []
        self.size = 0
        self.spill_path: Path | None = None
        self.spill_file: io.TextIOWrapper | None = None
        self.error: OSError | None = None

    def add(self, chunk: str) -> None:
        self.size += len(chunk)
        if self.spill_path is None and self.size <= CAPTURE_LIMIT_CHARS:
            self.head.append(chunk)
            return
        if self.error is not None:
            return
        try:
            if self.spill_path is None:
                prune_stale_spills(SPILL_DIR, time.time())
                fd, path = tempfile.mkstemp(
                    prefix=f"pyrun-{self.name}-", suffix=".log", dir=SPILL_DIR
                )
                spill_file = os.fdopen(fd, "a+", encoding="utf-8")
                try:
                    fcntl.flock(spill_file.fileno(), fcntl.LOCK_EX)
                except OSError:
                    spill_file.close()
                    raise
                self.spill_file = spill_file
                self.spill_path = Path(path)
                chunk = "".join(self.head) + chunk
                self.head = [chunk[:CAPTURE_LIMIT_CHARS]]
            assert self.spill_file is not None
            self.spill_file.write(chunk)
            self.spill_file.flush()
        except OSError as error:
            self.error = error

    def close(self) -> None:
        if self.spill_file is not None:
            spill_file = self.spill_file
            self.spill_file = None
            try:
                fcntl.flock(spill_file.fileno(), fcntl.LOCK_UN)
            finally:
                spill_file.close()

    def text(self) -> str:
        head = "".join(self.head)
        if self.spill_path is None:
            return head
        return (
            f"{head}\n[pyrun: {self.name} truncated to {CAPTURE_LIMIT_CHARS} of {self.size} "
            f"characters; full {self.name}: {self.spill_path}]\n"
        )


def open_command_output_file(path: Path | None) -> io.TextIOWrapper | None:
    if path is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("w")


def remaining_seconds(deadline: float | None) -> float | None:
    return None if deadline is None else max(0, deadline - time.monotonic())


def start_daemon_thread(target: Any, args: tuple[Any, ...] = ()) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def feed_command_stdin(
    pipe: io.BufferedWriter, stdin: str, input_errors: list[Exception]
) -> None:
    try:
        try:
            pipe.write(stdin.encode(TEXT_ENCODING))
        finally:
            pipe.close()
    except BrokenPipeError:
        # A command may finish without consuming all its input.
        pass
    except Exception as error:
        input_errors.append(error)


def pump_command_stream(
    stream: io.BufferedReader | None,
    sink: StreamCapture,
    output: io.TextIOWrapper | None,
    output_errors: list[OSError],
) -> None:
    if stream is None:
        return
    # Same decoding and newline translation as Popen(text=True).
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder(TEXT_ENCODING)(), translate=True
    )
    try:
        while True:
            data = os.read(stream.fileno(), PIPE_READ_BYTES)
            chunk = decoder.decode(data, final=not data)
            if not chunk and not data:
                break
            sink.add(chunk)
            output = copy_chunk_to_output(chunk, output, output_errors)
    finally:
        stream.close()


def copy_chunk_to_output(
    chunk: str, output: io.TextIOWrapper | None, output_errors: list[OSError]
) -> io.TextIOWrapper | None:
    """Write chunk to output; return None once output has failed so later chunks skip it."""
    if output is None:
        return None
    try:
        output.write(chunk)
        output.flush()
    except OSError as error:
        output_errors.append(error)
        return None
    return output


def join_io_threads_before_deadline(
    threads: list[threading.Thread],
    deadline: float | None,
    command: list[str],
    timeout: float | None,
) -> None:
    # The deadline also covers pipe I/O: descendants may retain
    # inherited pipes even after the direct child has exited.
    for thread in threads:
        thread.join(timeout=remaining_seconds(deadline))
        if thread.is_alive():
            raise subprocess.TimeoutExpired(command, timeout)


class CommandStreamIO:
    """Pipe threads, stream captures and optional output file for one streaming command run."""

    def __init__(self, output_path: Path | None, merge_stderr: bool) -> None:
        self.merge_stderr = merge_stderr
        self.output_errors: list[OSError] = []
        self.input_errors: list[Exception] = []
        self.output_file = open_command_output_file(output_path)
        self.stdout = StreamCapture("stdout")
        self.stderr = StreamCapture("stderr")
        self.threads: list[threading.Thread] = []

    def start(self, process: subprocess.Popen[bytes], stdin: str | None) -> None:
        if process.stdout is not None:
            self._start(
                pump_command_stream,
                (process.stdout, self.stdout, self.output_file, self.output_errors),
            )
        if not self.merge_stderr and process.stderr is not None:
            self._start(
                pump_command_stream,
                (process.stderr, self.stderr, None, self.output_errors),
            )
        if stdin is not None and process.stdin is not None:
            self._start(feed_command_stdin, (process.stdin, stdin, self.input_errors))

    def _start(self, target: Any, args: tuple[Any, ...]) -> None:
        self.threads.append(start_daemon_thread(target, args))

    def wait(
        self,
        process: subprocess.Popen[bytes],
        command: list[str],
        timeout: float | None,
        deadline: float | None,
    ) -> int:
        try:
            returncode = process.wait(timeout=remaining_seconds(deadline))
            join_io_threads_before_deadline(self.threads, deadline, command, timeout)
        except BaseException as exc:
            kill_command_process_group(process)
            process.wait()
            for thread in self.threads:
                thread.join()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise subprocess.TimeoutExpired(
                    command,
                    timeout,
                    output=self.stdout.text(),
                    stderr=self.stderr_text(),
                ) from exc
            raise
        return returncode

    def stderr_text(self) -> str:
        return "" if self.merge_stderr else self.stderr.text()

    def close(self, pending_error: BaseException | None) -> OSError | None:
        """Close captures and output file; return the first output error to report."""
        for capture in (self.stdout, self.stderr):
            if capture.error is not None and pending_error is None:
                self.output_errors.append(capture.error)
            capture.close()
        if self.output_file is not None:
            try:
                self.output_file.close()
            except OSError as error:
                if pending_error is None:
                    self.output_errors.append(error)
        return self.output_errors[0] if self.output_errors else None


@dataclass
class CommandResult:
    stdout: str
    stderr: str
    exit_code: int
    upstream_results: tuple[CommandResult, ...] = ()

    def text(self) -> str:
        return self.stdout

    def lines(self) -> list[str]:
        return self.stdout.splitlines()

    def json(self) -> Any:
        return json.loads(self.stdout)

    @property
    def returncode(self) -> int:
        return self.exit_code


class ApprovalRequired(Exception):
    def __init__(self, approval: dict[str, Any]) -> None:
        super().__init__(approval.get("summary", "approval required"))
        self.approval = approval


@dataclass
class Session:
    cwd: Path = field(default_factory=lambda: Path.cwd())
    ctx: AttrDict = field(default_factory=AttrDict)
    auto_approve: bool = True
    approval_counter: int = 0
    command_history: list[CommandResult] = field(default_factory=list)

    def build_globals(self, pi: Any | None = None) -> dict[str, Any]:
        host = Host(self)
        fs = FileSystem(self)
        cli = CommandNamespace(self, immediate=False)
        run = CommandNamespace(self, immediate=True)
        globals_map = {
            "json": json,
            "ctx": self.ctx,
            "host": host,
            "fs": fs,
            "cli": cli,
            "run": run,
            "tools": Tools(self),
            "tmp": TempNamespace(self),
            "http": HttpNamespace(self),
            "fd": FdNamespace(self),
            "rg": RgNamespace(self),
            "sqlite": SqliteNamespace(self),
            "kubectl": KubectlNamespace(self),
            "text": TextNamespace(),
            "seq": SeqNamespace(),
            "obj": ObjNamespace(),
            "hr": hr,
        }
        if pi is not None:
            globals_map["pi"] = pi
        globals_map["__builtins__"] = build_eval_builtins(globals_map)
        return globals_map

    def require_approval(self, tool: str, summary: str, args: dict[str, Any]) -> None:
        if self.auto_approve:
            return
        self.approval_counter += 1
        raise ApprovalRequired(
            {
                "id": f"approval-{self.approval_counter}",
                "tool": tool,
                "summary": summary,
                "args": to_json_value(args),
            }
        )


def build_eval_builtins(globals_map: dict[str, Any]) -> dict[str, Any]:
    def import_module(
        name: str,
        import_globals: dict[str, Any] | None = None,
        import_locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] | list[str] | None = (),
        level: int = 0,
    ) -> Any:
        if level == 0 and name == "pi":
            return build_pi_module(globals_map)
        return builtins.__import__(name, import_globals, import_locals, fromlist, level)

    return {**builtins.__dict__, "__import__": import_module}


def build_pi_module(globals_map: dict[str, Any]) -> types.ModuleType:
    module = types.ModuleType("pi")
    exported = {name: value for name, value in globals_map.items() if not name.startswith("_")}
    module.__dict__.update(exported)
    module.__all__ = list(exported)
    return module


class Host:
    def __init__(self, session: Session) -> None:
        self._session = session

    def cwd(self) -> str:
        return str(self._session.cwd)

    def cd(self, path: str | os.PathLike[str]) -> str:
        resolved = self._resolve(path)
        if not resolved.is_dir():
            raise NotADirectoryError(str(resolved))
        self._session.cwd = resolved
        return str(resolved)

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self._session.cwd / candidate
        return candidate.resolve()


class FileSystem:
    def __init__(self, session: Session) -> None:
        self._session = session

    def read(self, path: str | os.PathLike[str]) -> str:
        return self._resolve(path).read_text()

    def write(self, path: str | os.PathLike[str], content: str) -> bool:
        target = self._resolve(path)
        approve_fs_write(self._session, target)
        write_text_file(target, content)
        return True

    def write_json(
        self, path: str | os.PathLike[str], value: Any, indent: int = 2
    ) -> bool:
        return self.write(path, json.dumps(value, indent=indent) + "\n")

    def write_json_lines(self, path: str | os.PathLike[str], values: list[Any]) -> bool:
        lines = (json.dumps(value) for value in values)
        return self.write(path, "\n".join(lines) + ("\n" if values else ""))

    def write_jsonl(self, path: str | os.PathLike[str], values: list[Any]) -> bool:
        return self.write_json_lines(path, values)

    def write_csv(self, path: str | os.PathLike[str], rows: list[Any]) -> bool:
        return self.write(path, serialize_delimited_rows(rows, ","))

    def write_tsv(self, path: str | os.PathLike[str], rows: list[Any]) -> bool:
        return self.write(path, serialize_delimited_rows(rows, "\t"))

    def open(self, path: str | os.PathLike[str], format: str | None = None) -> Any:
        return open_data_file(self._resolve(path), format)

    def exists(self, path: str | os.PathLike[str]) -> bool:
        return self._resolve(path).exists()

    def remove(self, path: str | os.PathLike[str]) -> bool:
        target = self._resolve(path)
        self._session.require_approval(
            "fs.remove", f"Remove {target}", {"path": str(target)}
        )
        target.unlink()
        return True

    def glob(self, pattern: str) -> list[str]:
        matches = glob_module.glob(pattern, root_dir=self._session.cwd)
        return sorted(matches)

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self._session.cwd / candidate
        return candidate.resolve()


def approve_fs_write(session: Session, path: Path) -> None:
    session.require_approval("fs.write", f"Write {path}", {"path": str(path)})


def write_text_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def write_json_file(path: Path, value: Any, indent: int = 2) -> None:
    write_text_file(path, json.dumps(value, indent=indent) + "\n")


def write_json_lines_file(path: Path, values: list[Any]) -> None:
    lines = (json.dumps(value) for value in values)
    write_text_file(path, "\n".join(lines) + ("\n" if values else ""))


def write_delimited_file(path: Path, rows: list[Any], delimiter: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialize_delimited_rows(rows, delimiter), newline="")


def serialize_delimited_rows(rows: list[Any], delimiter: str) -> str:
    output = io.StringIO()
    writer = csv.writer(output, delimiter=delimiter, lineterminator="\n")
    write_delimited_rows(writer, rows)
    return output.getvalue()


def write_delimited_rows(writer: csv.writer, rows: list[Any]) -> None:
    if not rows:
        return
    if all(isinstance(row, dict) for row in rows):
        headers = ordered_union_keys(rows)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([row.get(header, "") for header in headers])
        return
    writer.writerows(rows)


def ordered_union_keys(rows: list[dict[Any, Any]]) -> list[str]:
    headers: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            header = str(key)
            if header not in seen:
                seen.add(header)
                headers.append(header)
    return headers


def open_data_file(path: Path, format: str | None) -> Any:
    normalized = detect_format(path, format)
    if normalized == "json":
        return json.loads(path.read_text())
    if normalized == "jsonl":
        return [json.loads(line) for line in path.read_text().splitlines() if line]
    if normalized == "csv":
        return read_delimited_file(path, ",")
    if normalized == "tsv":
        return read_delimited_file(path, "\t")
    if normalized in {"txt", "text"}:
        return path.read_text()
    if normalized == "toml":
        return read_toml_file(path)
    raise ValueError(f"Unsupported file format: {normalized}")


def detect_format(path: Path, explicit_format: str | None) -> str:
    if explicit_format:
        return explicit_format.lower().lstrip(".")
    suffix = path.suffix.lower().lstrip(".")
    if suffix == "jsonlines":
        return "jsonl"
    return suffix or "text"


def read_delimited_file(path: Path, delimiter: str) -> list[dict[str, str]]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle, delimiter=delimiter))


def parse_or_serialize_delimited(value: Any, delimiter: str) -> Any:
    if isinstance(value, str):
        return list(csv.DictReader(io.StringIO(value), delimiter=delimiter))
    return serialize_delimited_rows(value, delimiter)


def read_toml_file(path: Path) -> Any:
    try:
        import tomllib
    except ModuleNotFoundError as exc:
        raise ValueError("Unsupported file format: toml") from exc
    with path.open("rb") as handle:
        return tomllib.load(handle)


def normalize_read_web_url(url: Any) -> str:
    if not isinstance(url, str):
        raise ValueError(
            "tools.read_web url must be an absolute http or https URL"
        )
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(
            "tools.read_web url must be an absolute http or https URL"
        )
    return url


def normalize_read_web_options(options: dict[str, Any] | None) -> dict[str, Any]:
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise TypeError("tools.read_web options must be a dictionary")

    allowed = {"width", "timeout", "max_chars"}
    unsupported = sorted(str(name) for name in options if name not in allowed)
    if unsupported:
        raise ValueError(f"unsupported tools.read_web option: {unsupported[0]}")

    normalized = {"width": 120, "timeout": 30, "max_chars": 100_000, **options}
    normalized["width"] = positive_integer_option(normalized, "width")
    normalized["timeout"] = positive_number_option(normalized, "timeout")
    normalized["max_chars"] = positive_integer_option(normalized, "max_chars")
    return normalized


def positive_integer_option(options: dict[str, Any], name: str) -> int:
    value = options[name]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def positive_number_option(options: dict[str, Any], name: str) -> int | float:
    value = options[name]
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"{name} must be a positive number")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a positive finite number")
    return value


def build_read_web_command(
    session: Session, url: str, width: int, timeout: int | float
) -> CommandBuilder:
    return (
        CommandBuilder(session, "w3m")(
            "-dump",
            "-cols",
            str(width),
            "-s",
            "-O",
            "UTF-8",
            "-no-cookie",
            "-o",
            "accept_encoding=identity",
            "-o",
            "display_link_number=true",
            url,
        )
        .timeout(timeout)
        .capture()
    )


def execute_read_web_command(
    command: CommandBuilder, url: str, timeout: int | float
) -> CommandResult:
    try:
        result = command.run()
    except FileNotFoundError as error:
        raise RuntimeError("tools.read_web requires the w3m executable") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"tools.read_web timed out after {timeout} seconds while reading {url}"
        ) from error

    assert isinstance(result, CommandResult)
    has_navigation_diagnostic = (
        bool(result.stderr.strip()) and not result.stdout.strip()
    )
    if result.exit_code != 0 or has_navigation_diagnostic:
        detail = result.stderr.strip() or result.stdout.strip() or "no error output"
        raise RuntimeError(
            f"tools.read_web failed to read {url}: {detail} "
            f"(w3m exit code {result.exit_code})"
        )
    return result


def web_page_from_text(url: str, content: str, max_chars: int) -> AttrDict:
    return AttrDict(
        url=url,
        text=content[:max_chars],
        truncated=len(content) > max_chars,
    )


class Tools:
    def __init__(self, session: Session) -> None:
        self._session = session
        self.file = FileTools(session)
        self.git = GitTools(session)
        self.github = GithubTools(session)
        self.tmux = TmuxTools(session)
        self.browser = BrowserTools(session)

    def read_web(
        self, url: str, options: dict[str, Any] | None = None
    ) -> AttrDict:
        normalized_url = normalize_read_web_url(url)
        normalized_options = normalize_read_web_options(options)
        self._session.require_approval(
            "tools.read_web",
            f"Read web page {normalized_url}",
            {"url": normalized_url, "options": normalized_options},
        )
        width = normalized_options["width"]
        timeout = normalized_options["timeout"]
        max_chars = normalized_options["max_chars"]
        command = build_read_web_command(
            self._session, normalized_url, width, timeout
        )
        result = execute_read_web_command(command, normalized_url, timeout)
        return web_page_from_text(normalized_url, result.stdout, max_chars)

    def sudo(self, command: CommandBuilder) -> CommandBuilder:
        if not isinstance(command, CommandBuilder):
            raise TypeError("tools.sudo expects a CommandBuilder")
        return CommandBuilder(
            self._session,
            "authsudo",
            (command.program, *command.args),
            working_dir=command.working_dir,
            stdin=command.stdin,
            env_overrides=command.env_overrides,
            stdin_source=command.stdin_source,
            inherit_env=command.inherit_env,
            timeout_seconds=command.timeout_seconds,
            output_path=command.output_path,
        )

    def powershell(
        self, script: str, options: dict[str, Any] | None = None
    ) -> CommandBuilder:
        options = options or {}
        executable = str(options.get("executable", "pwsh"))
        encoded = base64.b64encode(str(script).encode("utf-16le")).decode("ascii")
        return CommandBuilder(self._session, executable)(
            "-NoProfile", "-EncodedCommand", encoded
        )

    def ssh(self, options: dict[str, Any] | None = None) -> SshTools:
        return SshTools(self._session, options or {})


class FileTools:
    def __init__(self, session: Session) -> None:
        self._session = session

    def replace(
        self, path: str | os.PathLike[str], from_or_options: Any, to: str | None = None
    ) -> dict[str, int]:
        target = self._resolve(path)
        options = normalize_replace_options(from_or_options, to)
        original = target.read_text()
        replaced, count = replace_text(original, options)
        approve_fs_write(self._session, target)
        write_text_file(target, replaced)
        return {"replacements": count}

    def patch(
        self, path_or_patch: str | os.PathLike[str], maybe_patch: str | None = None
    ) -> list[dict[str, Any]]:
        patches = parse_patch_input(path_or_patch, maybe_patch)
        return [self._apply_patch(item) for item in patches]

    def _apply_patch(self, patch: FilePatch) -> dict[str, Any]:
        target = self._resolve(patch.path)
        original = [] if patch.is_new else target.read_text().splitlines(keepends=True)
        updated = apply_hunks(original, patch.hunks, str(patch.path))
        approve_fs_write(self._session, target)
        write_text_file(target, "".join(updated))
        return {"path": str(target), "hunks": len(patch.hunks)}

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self._session.cwd / candidate
        return candidate.resolve()


@dataclass(frozen=True)
class FilePatch:
    path: str
    hunks: list[PatchHunk]
    is_new: bool = False


@dataclass(frozen=True)
class PatchHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]


def parse_patch_input(
    path_or_patch: str | os.PathLike[str], maybe_patch: str | None
) -> list[FilePatch]:
    if maybe_patch is not None:
        return [FilePatch(str(path_or_patch), parse_hunks(str(maybe_patch)))]
    return parse_file_patches(str(path_or_patch))


def parse_file_patches(patch_text: str) -> list[FilePatch]:
    lines = patch_text.splitlines(keepends=True)
    patches: list[FilePatch] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith("--- "):
            index += 1
            continue
        old_path = parse_diff_path(lines[index])
        index += 1
        if index >= len(lines) or not lines[index].startswith("+++ "):
            raise ValueError("patch expected +++ header after --- header")
        new_path = parse_diff_path(lines[index])
        path, is_new = choose_patch_target(old_path, new_path)
        index += 1
        hunk_lines: list[str] = []
        while index < len(lines) and not lines[index].startswith("--- "):
            hunk_lines.append(lines[index])
            index += 1
        patches.append(FilePatch(path, parse_hunks("".join(hunk_lines)), is_new))
    if not patches:
        raise ValueError("patch requires unified diff headers or explicit path")
    return patches


def parse_diff_path(header: str) -> str:
    path = header[4:].strip().split("\t", 1)[0]
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


def choose_patch_target(old_path: str, new_path: str) -> tuple[str, bool]:
    if new_path == "/dev/null":
        raise ValueError("patch deletion is not supported")
    if old_path == "/dev/null":
        return new_path, True
    return new_path, False


def parse_hunks(patch_text: str) -> list[PatchHunk]:
    lines = patch_text.splitlines(keepends=True)
    hunks: list[PatchHunk] = []
    index = 0
    while index < len(lines):
        if not lines[index].startswith("@@"):
            if lines[index].strip():
                raise ValueError(
                    f"patch expected hunk header, got {lines[index].rstrip()}"
                )
            index += 1
            continue
        old_start, old_count, new_start, new_count = parse_hunk_header(lines[index])
        index += 1
        body: list[str] = []
        while index < len(lines) and not lines[index].startswith("@@"):
            body.append(lines[index])
            index += 1
        hunks.append(PatchHunk(old_start, old_count, new_start, new_count, body))
    if not hunks:
        raise ValueError("patch requires at least one hunk")
    return hunks


def parse_hunk_header(header: str) -> tuple[int, int, int, int]:
    match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", header)
    if not match:
        raise ValueError(f"invalid hunk header: {header.rstrip()}")
    old_start = int(match.group(1))
    old_count = int(match.group(2) or "1")
    new_start = int(match.group(3))
    new_count = int(match.group(4) or "1")
    return old_start, old_count, new_start, new_count


def apply_hunks(original: list[str], hunks: list[PatchHunk], path: str) -> list[str]:
    output: list[str] = []
    cursor = 0
    for hunk in hunks:
        start = max(hunk.old_start - 1, 0)
        if start < cursor:
            raise ValueError(f"patch hunk overlaps previous hunk in {path}")
        output.extend(original[cursor:start])
        cursor = apply_hunk_lines(original, output, hunk, start, path)
    output.extend(original[cursor:])
    return output


def apply_hunk_lines(
    original: list[str], output: list[str], hunk: PatchHunk, cursor: int, path: str
) -> int:
    for line in hunk.lines:
        if line.startswith("\\ No newline"):
            continue
        marker = line[:1]
        text = line[1:]
        if marker == " ":
            cursor = copy_expected_line(original, output, cursor, text, path)
        elif marker == "-":
            cursor = remove_expected_line(original, cursor, text, path)
        elif marker == "+":
            output.append(text)
        else:
            raise ValueError(f"patch invalid hunk line in {path}: {line.rstrip()}")
    return cursor


def copy_expected_line(
    original: list[str], output: list[str], cursor: int, expected: str, path: str
) -> int:
    ensure_expected_line(original, cursor, expected, path)
    output.append(original[cursor])
    return cursor + 1


def remove_expected_line(
    original: list[str], cursor: int, expected: str, path: str
) -> int:
    ensure_expected_line(original, cursor, expected, path)
    return cursor + 1


def ensure_expected_line(
    original: list[str], cursor: int, expected: str, path: str
) -> None:
    if cursor >= len(original):
        raise ValueError(
            f"patch mismatch in {path}: expected {expected.rstrip()} at end of file"
        )
    actual = original[cursor]
    if actual != expected:
        raise ValueError(
            f"patch mismatch in {path}: expected {expected.rstrip()!r}, found {actual.rstrip()!r}"
        )


def normalize_replace_options(from_or_options: Any, to: str | None) -> dict[str, Any]:
    if isinstance(from_or_options, dict):
        options = dict(from_or_options)
    else:
        options = {"from": from_or_options, "to": to}
    if options.get("from") is None or options.get("to") is None:
        raise ValueError("replace requires from and to text")
    return options


def replace_text(text: str, options: dict[str, Any]) -> tuple[str, int]:
    needle = str(options["from"])
    replacement = str(options["to"])
    matches = find_match_offsets(text, needle)
    if options.get("all"):
        return text.replace(needle, replacement), len(matches)
    if "occurrence" in options:
        return replace_occurrence(
            text, needle, replacement, matches, int(options["occurrence"])
        )
    if len(matches) != 1:
        raise ValueError(f"replace expected exactly one match, found {len(matches)}")
    return text.replace(needle, replacement, 1), 1


def find_match_offsets(text: str, needle: str) -> list[int]:
    if needle == "":
        raise ValueError("replace from text must not be empty")
    offsets: list[int] = []
    start = 0
    while True:
        index = text.find(needle, start)
        if index < 0:
            return offsets
        offsets.append(index)
        start = index + len(needle)


def replace_occurrence(
    text: str, needle: str, replacement: str, matches: list[int], occurrence: int
) -> tuple[str, int]:
    if occurrence < 1 or occurrence > len(matches):
        raise ValueError(f"replace occurrence {occurrence} not found")
    index = matches[occurrence - 1]
    return text[:index] + replacement + text[index + len(needle) :], 1


class FdNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def find(
        self, pattern: str = ".", options: dict[str, Any] | None = None
    ) -> list[str]:
        normalized = normalize_fd_options(options or {})
        root = resolve_session_path(self._session, normalized.get("root", "."))
        matches = [
            path
            for path in walk_fd_paths(root, normalized)
            if fd_path_matches(path, root, pattern, normalized)
        ]
        return [
            format_path(path, self._session.cwd, bool(normalized.get("absolute_path")))
            for path in sorted(matches)
        ]

    def files(
        self, root: str | os.PathLike[str] = ".", options: dict[str, Any] | None = None
    ) -> list[str]:
        merged = {**(options or {}), "root": root, "type": "file"}
        return self.find(".", merged)

    def dirs(
        self, root: str | os.PathLike[str] = ".", options: dict[str, Any] | None = None
    ) -> list[str]:
        merged = {**(options or {}), "root": root, "type": "directory"}
        return self.find(".", merged)


def normalize_fd_options(options: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(options)
    if "ignored" in normalized:
        normalized.pop("ignored")
    excludes = normalized.get("exclude", [])
    if isinstance(excludes, str):
        excludes = [excludes]
    normalized["exclude"] = [str(item) for item in excludes]
    if normalized.get("type") not in {None, "file", "directory"}:
        raise ValueError("fd type must be 'file' or 'directory'")
    return normalized


def walk_fd_paths(root: Path, options: dict[str, Any]) -> list[Path]:
    if not root.exists():
        return []
    hidden = bool(options.get("hidden"))
    max_depth = options.get("max_depth")
    max_depth_int = int(max_depth) if max_depth is not None else None
    results: list[Path] = []
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        depth = relative_depth(current_path, root)
        if not hidden:
            dirs[:] = [item for item in dirs if not is_hidden_name(item)]
            files = [item for item in files if not is_hidden_name(item)]
        dirs[:] = [
            item
            for item in dirs
            if not excluded_path(current_path / item, root, options["exclude"])
        ]
        files = [
            item
            for item in files
            if not excluded_path(current_path / item, root, options["exclude"])
        ]
        if max_depth_int is not None and depth >= max_depth_int:
            dirs[:] = []
        if options.get("type") in {None, "directory"} and current_path != root:
            results.append(current_path)
        if options.get("type") in {None, "file"}:
            results.extend(current_path / name for name in files)
    return results


def fd_path_matches(
    path: Path, root: Path, pattern: str, options: dict[str, Any]
) -> bool:
    if extension := options.get("extension"):
        if path.suffix.lstrip(".") != str(extension).lstrip("."):
            return False
    if pattern in {"", "."}:
        return True
    name = path.name
    relative = path.relative_to(root).as_posix()
    if options.get("glob"):
        return fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(relative, pattern)
    return pattern in name


def excluded_path(path: Path, root: Path, excludes: list[str]) -> bool:
    relative = path.relative_to(root).as_posix()
    return any(
        fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(relative, pattern)
        for pattern in excludes
    )


def relative_depth(path: Path, root: Path) -> int:
    if path == root:
        return 0
    return len(path.relative_to(root).parts)


def is_hidden_name(name: str) -> bool:
    return name.startswith(".")


class RgNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def __call__(
        self, pattern: str, paths: Any = None, options: dict[str, Any] | None = None
    ) -> SearchResult:
        return self.search(pattern, paths, options)

    def search(
        self, pattern: str, paths: Any = None, options: dict[str, Any] | None = None
    ) -> SearchResult:
        normalized = normalize_rg_options(options or {})
        matches = collect_rg_matches(self._session, pattern, paths, normalized)
        stdout = render_rg_stdout(matches, normalized)
        return SearchResult(
            stdout=stdout,
            stderr="",
            exit_code=0 if matches else 1,
            matches=matches,
            json_mode=bool(normalized.get("json")),
        )

    def files(
        self, pattern: str, paths: Any = None, options: dict[str, Any] | None = None
    ) -> list[str]:
        normalized = normalize_rg_options(options or {})
        matches = collect_rg_matches(self._session, pattern, paths, normalized)
        return sorted({match["path"] for match in matches})

    def matches(
        self, pattern: str, paths: Any = None, options: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        normalized = normalize_rg_options(options or {})
        return collect_rg_matches(self._session, pattern, paths, normalized)


@dataclass
class SearchResult:
    stdout: str
    stderr: str
    exit_code: int
    matches: list[dict[str, Any]] = field(default_factory=list)
    json_mode: bool = False

    def text(self) -> str:
        return self.stdout

    def lines(self) -> list[str]:
        return self.stdout.splitlines()

    def json(self) -> Any:
        if self.json_mode:
            return [rg_json_event(match) for match in self.matches]
        return json.loads(self.stdout)


def normalize_rg_options(options: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(options)
    if isinstance(normalized.get("glob"), str):
        normalized["glob"] = [normalized["glob"]]
    elif normalized.get("glob") is None:
        normalized["glob"] = []
    return normalized


def collect_rg_matches(
    session: Session, pattern: str, paths: Any, options: dict[str, Any]
) -> list[dict[str, Any]]:
    compiled = compile_rg_pattern(pattern, options)
    results: list[dict[str, Any]] = []
    per_file_counts: dict[str, int] = {}
    for path in iter_rg_files(session, paths, options):
        display = format_path(path, session.cwd, False)
        for line_number, line in enumerate(read_text_lines(path), start=1):
            submatches = find_rg_submatches(compiled, line, pattern, options)
            if not submatches:
                continue
            limit = options.get("max_count")
            if limit is not None and per_file_counts.get(display, 0) >= int(limit):
                break
            match = {
                "path": display,
                "line_number": line_number,
                "line": line,
                "submatches": submatches,
            }
            results.append(match)
            per_file_counts[display] = per_file_counts.get(display, 0) + 1
    return results


def compile_rg_pattern(pattern: str, options: dict[str, Any]) -> re.Pattern[str] | None:
    if options.get("fixed"):
        return None
    flags = re.IGNORECASE if options.get("ignore_case") else 0
    return re.compile(pattern, flags)


def find_rg_submatches(
    compiled: re.Pattern[str] | None, line: str, pattern: str, options: dict[str, Any]
) -> list[dict[str, Any]]:
    if compiled is not None:
        return [
            {"text": match.group(0), "start": match.start(), "end": match.end()}
            for match in compiled.finditer(line)
        ]
    haystack = line.lower() if options.get("ignore_case") else line
    needle = pattern.lower() if options.get("ignore_case") else pattern
    submatches: list[dict[str, Any]] = []
    start = 0
    while needle:
        index = haystack.find(needle, start)
        if index < 0:
            break
        end = index + len(needle)
        submatches.append({"text": line[index:end], "start": index, "end": end})
        start = end
    return submatches


def iter_rg_files(session: Session, paths: Any, options: dict[str, Any]) -> list[Path]:
    roots = normalize_rg_paths(session, paths)
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            candidates = [root]
        else:
            candidates = list(walk_search_files(root, bool(options.get("hidden"))))
        files.extend(
            path
            for path in candidates
            if rg_glob_matches(path, session.cwd, options.get("glob", []))
        )
    return sorted(dict.fromkeys(files))


def normalize_rg_paths(session: Session, paths: Any) -> list[Path]:
    if paths is None:
        return [session.cwd]
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    return [resolve_session_path(session, path) for path in paths]


def walk_search_files(root: Path, hidden: bool) -> list[Path]:
    results: list[Path] = []
    if not root.exists():
        return results
    for current, dirs, files in os.walk(root):
        if not hidden:
            dirs[:] = [item for item in dirs if not is_hidden_name(item)]
            files = [item for item in files if not is_hidden_name(item)]
        results.extend(Path(current) / name for name in files)
    return results


def rg_glob_matches(path: Path, cwd: Path, patterns: list[str]) -> bool:
    if not patterns:
        return True
    display = format_path(path, cwd, False)
    return any(
        fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(display, pattern)
        for pattern in patterns
    )


def read_text_lines(path: Path) -> list[str]:
    return path.read_text(errors="replace").splitlines()


def render_rg_stdout(matches: list[dict[str, Any]], options: dict[str, Any]) -> str:
    if options.get("json"):
        return "\n".join(json.dumps(rg_json_event(match)) for match in matches) + (
            "\n" if matches else ""
        )
    if options.get("files_with_matches"):
        lines = sorted({match["path"] for match in matches})
    else:
        lines = [
            f"{match['path']}:{match['line_number']}:{match['line']}"
            for match in matches
        ]
    return "\n".join(lines) + ("\n" if lines else "")


def rg_json_event(match: dict[str, Any]) -> dict[str, Any]:
    return {"type": "match", "data": match}


class SqliteNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def query(
        self,
        database: str | os.PathLike[str],
        sql: str,
        options: dict[str, Any] | None = None,
    ) -> Any:
        del options
        target = resolve_session_path(self._session, database)
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(target) as connection:
            connection.row_factory = sqlite3.Row
            cursor = connection.execute(sql)
            if cursor.description is not None:
                return [dict(row) for row in cursor.fetchall()]
            connection.commit()
            return {"rows_affected": cursor.rowcount}


class KubectlNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(
        self, resource: str, options: dict[str, Any] | None = None
    ) -> CommandBuilder:
        options = options or {}
        args = ["get", str(resource)]
        if name := options.get("name"):
            args.append(str(name))
        if namespace := options.get("namespace"):
            args.extend(["--namespace", str(namespace)])
        if options.get("all_namespaces"):
            args.append("--all-namespaces")
        if selector := options.get("selector"):
            args.extend(["--selector", str(selector)])
        args.extend(["--output", str(options.get("output", "json"))])
        return CommandBuilder(self._session, "kubectl")(*args)


class GitTools:
    def __init__(self, session: Session) -> None:
        self._session = session

    def status(self, options: dict[str, Any] | None = None) -> str:
        return self._git_builder(options or {})("status", "--short", "--branch").text()

    def build_commit(self, options: dict[str, Any]) -> CommandBuilder:
        subject = required_commit_subject(options)
        message = commit_message(subject, options)
        builder = self._git_builder(options)("commit", "--file", "-")
        builder = append_commit_flags(builder, options)
        paths = normalize_paths(options)
        if paths:
            builder = builder("--", *paths)
        return builder.stdin_text(message)

    def commit(self, options: dict[str, Any]) -> CommandResult:
        return self.build_commit(options).run()

    def _git_builder(self, options: dict[str, Any]) -> CommandBuilder:
        builder = CommandBuilder(self._session, "git")
        cwd = options.get("cwd", options.get("repo"))
        return builder.in_(cwd) if cwd else builder


class GithubTools:
    def __init__(self, session: Session) -> None:
        self._session = session

    def pr_view(
        self, number: int | str | None = None, options: dict[str, Any] | None = None
    ) -> CommandBuilder:
        return gh_builder(self._session, ["pr", "view"], number, options)

    def run_view(
        self, run_id: int | str | None = None, options: dict[str, Any] | None = None
    ) -> CommandBuilder:
        return gh_builder(self._session, ["run", "view"], run_id, options)

    def create_pr(self, options: dict[str, Any] | None = None) -> CommandBuilder:
        return append_options(
            CommandBuilder(self._session, "gh")("pr", "create"), options or {}
        )

    prView = pr_view
    runView = run_view
    createPr = create_pr


class TmuxTools:
    def __init__(self, session: Session) -> None:
        self._session = session

    def command(self, *args: object) -> CommandBuilder:
        return CommandBuilder(self._session, "tmux")(*args)

    def open(self, name: str, options: dict[str, Any] | None = None) -> CommandBuilder:
        del options
        return self.command("new-session", "-d", "-s", name)

    def close(self, target: str) -> CommandBuilder:
        return self.command("kill-session", "-t", target)

    def send(self, target: str, keys: str) -> CommandBuilder:
        return self.command("send-keys", "-t", target, keys, "Enter")

    def capture(self, target: str) -> CommandBuilder:
        return self.command("capture-pane", "-p", "-t", target)

    def run(self, target: str, command: str) -> dict[str, CommandBuilder]:
        return {"send": self.send(target, command), "capture": self.capture(target)}


class BrowserTools:
    def __init__(self, session: Session) -> None:
        self._session = session

    def open(self, url: str) -> CommandBuilder:
        return self._browser("open", url)

    def get(self, name: str) -> CommandBuilder:
        return self._browser("get", name)

    def snapshot(self, options: dict[str, Any] | None = None) -> CommandBuilder:
        return append_options(self._browser("snapshot"), options or {})

    def exceptions(self, options: dict[str, Any] | None = None) -> CommandBuilder:
        return append_options(self._browser("exceptions"), options or {})

    def console(self, options: dict[str, Any] | None = None) -> CommandBuilder:
        return append_options(self._browser("console"), options or {})

    def _browser(self, *args: object) -> CommandBuilder:
        return CommandBuilder(self._session, "browser-cli")(*args)


class SshTools:
    def __init__(self, session: Session, options: dict[str, Any]) -> None:
        self._session = session
        self._options = options

    def run(self, command: CommandBuilder) -> CommandBuilder:
        if not isinstance(command, CommandBuilder):
            raise TypeError("ssh.run expects a CommandBuilder")
        return self._build((command.program, *command.args), command)

    def cli(self, command: CommandBuilder | str) -> CommandBuilder:
        if isinstance(command, CommandBuilder):
            return self.run(command)
        return self._build((str(command),), None)

    def _build(
        self, remote_args: tuple[str, ...], source: CommandBuilder | None
    ) -> CommandBuilder:
        args = ssh_base_args(self._options) + ["--", *remote_args]
        program = "ssh"
        if (
            self._options.get("password")
            and self._options.get("password_mode", "plain") == "plain"
        ):
            program = "sshpass"
            args = ["-p", str(self._options["password"]), *args]
        builder = CommandBuilder(self._session, program)(*args)
        if source is not None:
            builder = builder._copy(
                working_dir=source.working_dir,
                stdin=source.stdin,
                env_overrides=source.env_overrides,
                stdin_source=source.stdin_source,
                inherit_env=source.inherit_env,
                timeout_seconds=source.timeout_seconds,
                output_path=source.output_path,
            )
        return builder


def resolve_session_path(session: Session, path: str | os.PathLike[str]) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = session.cwd / candidate
    return candidate.resolve()


@contextlib.contextmanager
def session_local_os_cwd(session: Session):
    original_chdir = os.chdir
    original_getcwd = os.getcwd

    def chdir(path: str | os.PathLike[str]) -> None:
        resolved = resolve_session_path(session, path)
        if not resolved.is_dir():
            raise NotADirectoryError(str(resolved))
        session.cwd = resolved

    def getcwd() -> str:
        return str(session.cwd)

    os.chdir = chdir
    os.getcwd = getcwd
    try:
        yield
    finally:
        os.chdir = original_chdir
        os.getcwd = original_getcwd


def format_path(path: Path, cwd: Path, absolute: bool) -> str:
    resolved = path.resolve()
    if absolute:
        return str(resolved)
    try:
        return resolved.relative_to(cwd).as_posix()
    except ValueError:
        return str(resolved)


class TempNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def file(self, prefix: str = "tmp", suffix: str = "") -> TmpFile:
        self._session.require_approval(
            "tmp.file", "Create temporary file", {"prefix": prefix, "suffix": suffix}
        )
        return TmpFile.reserve(self._session, prefix, suffix)

    def dir(self, prefix: str = "tmp") -> TmpDir:
        self._session.require_approval(
            "tmp.dir", "Create temporary directory", {"prefix": prefix}
        )
        return TmpDir.create(self._session, prefix)


@dataclass
class TmpFile:
    path: Path
    session: Session = field(repr=False)

    @classmethod
    def reserve(cls, session: Session, prefix: str, suffix: str) -> TmpFile:
        handle = tempfile.NamedTemporaryFile(prefix=prefix, suffix=suffix, delete=True)
        path = Path(handle.name)
        handle.close()
        return cls(path, session)

    def __str__(self) -> str:
        return str(self.path)

    def __repr__(self) -> str:
        return f"TmpFile({self.path!s})"

    def cleanup(self) -> bool:
        self.session.require_approval(
            "tmp.file.cleanup",
            f"Remove temporary file {self.path}",
            {"path": str(self.path)},
        )
        self.path.unlink(missing_ok=True)
        return True

    def write(self, content: str) -> bool:
        approve_fs_write(self.session, self.path)
        write_text_file(self.path, content)
        return True

    def write_json(self, value: Any, indent: int = 2) -> bool:
        return self.write(json.dumps(value, indent=indent) + "\n")

    def write_json_lines(self, values: list[Any]) -> bool:
        lines = (json.dumps(value) for value in values)
        return self.write("\n".join(lines) + ("\n" if values else ""))

    def write_jsonl(self, values: list[Any]) -> bool:
        return self.write_json_lines(values)

    def write_csv(self, rows: list[Any]) -> bool:
        return self.write(serialize_delimited_rows(rows, ","))

    def write_tsv(self, rows: list[Any]) -> bool:
        return self.write(serialize_delimited_rows(rows, "\t"))


@dataclass
class TmpDir:
    path: Path
    session: Session = field(repr=False)

    @classmethod
    def create(cls, session: Session, prefix: str) -> TmpDir:
        return cls(Path(tempfile.mkdtemp(prefix=prefix)), session)

    def __str__(self) -> str:
        return str(self.path)

    def __repr__(self) -> str:
        return f"TmpDir({self.path!s})"

    def cleanup(self) -> bool:
        self.session.require_approval(
            "tmp.dir.cleanup",
            f"Remove temporary directory {self.path}",
            {"path": str(self.path)},
        )
        shutil.rmtree(self.path, ignore_errors=True)
        return True


class HttpNamespace:
    def __init__(self, session: Session) -> None:
        self._session = session

    def request(
        self, method: str, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return HttpRequestBuilder(self._session, method.upper(), url, options or {})

    def get(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("GET", url, options)

    def post(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("POST", url, options)

    def put(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PUT", url, options)

    def patch(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PATCH", url, options)

    def delete(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("DELETE", url, options)

    def head(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("HEAD", url, options)

    def session(self, options: dict[str, Any] | None = None) -> HttpClient:
        return HttpClient.from_options(self._session, options or {})


@dataclass(frozen=True)
class HttpClient:
    session: Session
    base_url: str | None
    headers: dict[str, str]

    @classmethod
    def from_options(cls, session: Session, options: dict[str, Any]) -> HttpClient:
        headers = {
            str(key): str(value) for key, value in options.get("headers", {}).items()
        }
        base_url = options.get("base_url")
        return cls(session, str(base_url) if base_url is not None else None, headers)

    def request(
        self, method: str, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        merged = merge_http_options(self.headers, options or {})
        return HttpRequestBuilder(
            self.session, method.upper(), join_base_url(self.base_url, url), merged
        )

    def get(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("GET", url, options)

    def post(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("POST", url, options)

    def put(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PUT", url, options)

    def patch(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("PATCH", url, options)

    def delete(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("DELETE", url, options)

    def head(
        self, url: str, options: dict[str, Any] | None = None
    ) -> HttpRequestBuilder:
        return self.request("HEAD", url, options)


def merge_http_options(
    default_headers: dict[str, str], options: dict[str, Any]
) -> dict[str, Any]:
    merged = dict(options)
    request_headers = {
        str(key): str(value) for key, value in options.get("headers", {}).items()
    }
    merged["headers"] = {**default_headers, **request_headers}
    return merged


def join_base_url(base_url: str | None, url: str) -> str:
    if base_url is None or urllib.parse.urlparse(url).scheme:
        return url
    return urllib.parse.urljoin(base_url.rstrip("/") + "/", url.lstrip("/"))


@dataclass(frozen=True)
class HttpRequestBuilder:
    session: Session
    method: str
    url: str
    options: dict[str, Any]

    def run(self) -> HttpResponse:
        self.session.require_approval(
            "http.request",
            f"{self.method} {self.url}",
            {"method": self.method, "url": self.url},
        )
        request = build_url_request(self.method, self.url, self.options)
        try:
            with urllib.request.urlopen(request) as response:
                return http_response_from(
                    response.status, response.headers.items(), response.read()
                )
        except urllib.error.HTTPError as error:
            return http_response_from(error.code, error.headers.items(), error.read())

    def text(self) -> str:
        return self.run().text()

    def json(self) -> Any:
        return self.run().json()

    def bytes(self) -> bytes:
        return self.run().body

    def to_file(self, path: str | os.PathLike[str]) -> str:
        response = self.run()
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.body)
        return str(target)

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.session.cwd / candidate
        return candidate.resolve()


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def text(self) -> str:
        return self.body.decode()

    def json(self) -> Any:
        return json.loads(self.text())


def build_url_request(
    method: str, url: str, options: dict[str, Any]
) -> urllib.request.Request:
    headers = {
        str(key): str(value) for key, value in options.get("headers", {}).items()
    }
    data = encode_request_body(options, headers)
    return urllib.request.Request(url, data=data, headers=headers, method=method)


def encode_request_body(
    options: dict[str, Any], headers: dict[str, str]
) -> bytes | None:
    if "json" in options:
        headers.setdefault("Content-Type", "application/json")
        return json.dumps(options["json"]).encode()
    if "form" in options:
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        return urllib.parse.urlencode(options["form"]).encode()
    if "body" in options:
        body = options["body"]
        return body if isinstance(body, bytes) else str(body).encode()
    return None


def http_response_from(status: int, headers: Any, body: bytes) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={str(key): str(value) for key, value in headers},
        body=body,
    )


_process_ids = itertools.count(1)


def validate_command_stream_name(stream: str) -> None:
    if stream not in {"stdout", "stderr"}:
        raise ValueError("command stream must be 'stdout' or 'stderr'")


def select_command_output(result: CommandResult, stream: str) -> str:
    validate_command_stream_name(stream)
    return result.stdout if stream == "stdout" else result.stderr


@dataclass(frozen=True)
class CommandStream:
    builder: CommandBuilder
    stream: str = "stdout"

    def __post_init__(self) -> None:
        validate_command_stream_name(self.stream)


@dataclass(frozen=True)
class CommandBuilder:
    session: Session
    program: str
    args: tuple[str, ...] = ()
    working_dir: Path | None = None
    stdin: str | None = None
    env_overrides: dict[str, str] = field(default_factory=dict)
    stdin_source: CommandStream | CommandResult | None = None
    inherit_env: bool = True
    timeout_seconds: float | None = None
    output_path: Path | None = None
    tmux_name: str | None = None
    capture_result: bool = False

    def __call__(self, *args: object) -> CommandBuilder:
        return self._copy(args=self.args + tuple(str(arg) for arg in args))

    def timeout(self, seconds: float | None) -> CommandBuilder:
        return self._copy(timeout_seconds=seconds)

    def tmux(self, name: str) -> CommandBuilder:
        validate_tmux_session_name(name)
        return self._copy(tmux_name=name)

    def cwd(self, cwd: str | os.PathLike[str]) -> CommandBuilder:
        return self._copy(working_dir=self._resolve(cwd))

    def in_(self, cwd: str | os.PathLike[str]) -> CommandBuilder:
        return self.cwd(cwd)

    def env(
        self, name_or_values: str | dict[Any, Any], value: object | None = None
    ) -> CommandBuilder:
        updates = normalize_env_updates(name_or_values, value)
        return self._copy(env_overrides={**self.env_overrides, **updates})

    def env_inherit(self, enabled: bool) -> CommandBuilder:
        return self._copy(inherit_env=bool(enabled))

    def env_clear(self) -> CommandBuilder:
        return self.env_inherit(False)

    def stream(self, stream: str = "stdout") -> CommandStream:
        return CommandStream(self, stream)

    def stdout_stream(self) -> CommandStream:
        return self.stream("stdout")

    def stderr_stream(self) -> CommandStream:
        return self.stream("stderr")

    def input(
        self,
        source: CommandBuilder | CommandStream | CommandResult | str | bytes,
        stream: str = "stdout",
    ) -> CommandBuilder:
        return self.stdin_from(source, stream=stream)

    def output(self, path: str | os.PathLike[str]) -> CommandBuilder:
        return self._copy(output_path=self._resolve(path))

    def capture(self) -> CommandBuilder:
        return self._copy(capture_result=True)

    def stdin_text(self, text: str) -> CommandBuilder:
        return self._copy(stdin=text, stdin_source=None)

    def stdin_from(
        self,
        source: CommandBuilder | CommandStream | CommandResult | str | bytes,
        stream: str = "stdout",
    ) -> CommandBuilder:
        validate_command_stream_name(stream)
        if isinstance(source, CommandBuilder):
            return self._copy(stdin=None, stdin_source=source.stream(stream))
        if isinstance(source, CommandStream):
            return self._copy(stdin=None, stdin_source=source)
        if isinstance(source, CommandResult):
            return self._copy(
                stdin=select_command_output(source, stream), stdin_source=source
            )
        if isinstance(source, bytes):
            return self.stdin_text(source.decode())
        return self.stdin_text(str(source))

    def stdin_file(self, path: str | os.PathLike[str]) -> CommandBuilder:
        return self.stdin_text(self._resolve(path).read_text())

    def stdin_json(self, value: Any) -> CommandBuilder:
        return self.stdin_text(json.dumps(value) + "\n")

    def stdin_lines(self, lines: list[Any]) -> CommandBuilder:
        return self.stdin_text("\n".join(str(line) for line in lines) + "\n")

    def stdin_csv(self, rows: list[Any]) -> CommandBuilder:
        return self.stdin_text(serialize_delimited_rows(rows, ","))

    def stdin_tsv(self, rows: list[Any]) -> CommandBuilder:
        return self.stdin_text(serialize_delimited_rows(rows, "\t"))

    def run(self, timeout: float | None = None) -> int | CommandResult:
        effective_timeout = self._effective_timeout(timeout)
        if self.capture_result:
            result = self._run(merge_stderr=False, timeout=effective_timeout)
        else:
            result = self._run_forwarded_result(timeout=effective_timeout)
        self._record_result(result)
        return result if self.capture_result else result.exit_code

    def pipe_to(
        self, next_builder: CommandBuilder, stream: str = "stdout"
    ) -> CommandResult:
        return next_builder.stdin_from(self.stream(stream))._capture_run()

    def text(self) -> str:
        return self._capture_run().text()

    def lines(self) -> list[str]:
        return self._capture_run().lines()

    def json(self) -> Any:
        return self._capture_run().json()

    def stderr_text(self) -> str:
        return self._capture_run().stderr

    def stderr_lines(self) -> list[str]:
        return self.stderr_text().splitlines()

    def stderr_json(self) -> Any:
        return json.loads(self.stderr_text())

    def combined_text(self, timeout: float | None = None) -> str:
        result = self._run(merge_stderr=True, timeout=self._effective_timeout(timeout))
        self._record_result(result)
        return result.stdout

    def stderr_to_file(self, path: str | os.PathLike[str]) -> CommandResult:
        result = self._copy(output_path=None)._capture_run()
        if self.output_path is not None:
            write_text_file(self.output_path, result.stdout)
        write_text_file(self._resolve(path), result.stderr)
        return result

    def combined_to_file(
        self, path: str | os.PathLike[str], timeout: float | None = None
    ) -> CommandResult:
        result = self._copy(output_path=None)._run(
            merge_stderr=True, timeout=self._effective_timeout(timeout)
        )
        self._record_result(result)
        if self.output_path is not None:
            write_text_file(self.output_path, result.stdout)
        write_text_file(self._resolve(path), result.stdout)
        return result

    def tee(self, path: str | os.PathLike[str]) -> CommandResult:
        result = self._copy(output_path=None)._capture_run()
        write_text_file(self._resolve(path), result.stdout)
        return result

    def stderr_tee(self, path: str | os.PathLike[str]) -> CommandResult:
        return self.stderr_to_file(path)

    def combined_tee(
        self, path: str | os.PathLike[str], timeout: float | None = None
    ) -> CommandResult:
        return self.combined_to_file(path, timeout=timeout)

    def spawn(self) -> ProcessHandle | TmuxProcessHandle:
        self._require_approval()
        stdin, upstream_results = self._resolve_stdin()
        if self.tmux_name is not None:
            if stdin is not None:
                raise ValueError("tmux commands do not support composed stdin")
            return spawn_tmux_command(self, upstream_results)
        process = subprocess.Popen(
            [self.program, *self.args],
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.working_dir or self.session.cwd,
            env=self._subprocess_env(),
            shell=False,
            **command_process_options(),
        )
        return ProcessHandle(
            id=next(_process_ids),
            pid=process.pid,
            program=self.program,
            args=self.args,
            stdin=stdin,
            process=process,
            upstream_results=upstream_results,
            timeout_seconds=self.timeout_seconds,
            output_path=self.output_path,
        )

    def _run(self, merge_stderr: bool, timeout: float | None = None) -> CommandResult:
        self._require_approval()
        stdin, upstream_results = self._resolve_stdin()
        completed, output_error = self._run_streaming(
            stdin, merge_stderr, timeout=timeout
        )
        if output_error is not None:
            raise output_error
        result = CommandResult(
            stdout=completed.stdout,
            stderr="" if merge_stderr else completed.stderr,
            exit_code=completed.returncode,
            upstream_results=upstream_results,
        )
        return result

    def _capture_run(self, timeout: float | None = None) -> CommandResult:
        result = self.capture().run(timeout)
        assert isinstance(result, CommandResult)
        return result

    def _run_forwarded_result(self, timeout: float | None = None) -> CommandResult:
        self._require_approval()
        stdin, upstream_results = self._resolve_stdin()
        completed = self._run_forwarded(stdin, timeout=timeout)
        result = CommandResult(
            stdout=completed.stdout,
            stderr=completed.stderr,
            exit_code=completed.returncode,
            upstream_results=upstream_results,
        )
        return result

    def _run_streaming(
        self, stdin: str | None, merge_stderr: bool, timeout: float | None = None
    ) -> tuple[subprocess.CompletedProcess[str], OSError | None]:
        streams = CommandStreamIO(self.output_path, merge_stderr)
        try:
            process = subprocess.Popen(
                [self.program, *self.args],
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                cwd=self.working_dir or self.session.cwd,
                env=self._subprocess_env(),
                shell=False,
                **command_process_options(),
            )
            deadline = None if timeout is None else time.monotonic() + timeout
            streams.start(process, stdin)
            command = [self.program, *self.args]
            returncode = streams.wait(process, command, timeout, deadline)
            if streams.input_errors:
                raise streams.input_errors[0]
            completed = subprocess.CompletedProcess(
                args=command,
                returncode=returncode,
                stdout=streams.stdout.text(),
                stderr=streams.stderr_text(),
            )
        finally:
            output_error = streams.close(sys.exception())
        return completed, output_error

    def _run_forwarded(
        self, stdin: str | None, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        completed, output_error = self._run_streaming(
            stdin, merge_stderr=False, timeout=timeout
        )
        sys.stdout.write(completed.stdout)
        sys.stdout.flush()
        sys.stderr.write(completed.stderr)
        sys.stderr.flush()
        if output_error is not None:
            raise output_error
        return completed

    def _require_approval(self) -> None:
        self.session.require_approval(
            f"cli.{Path(self.program).name}",
            "Run command " + " ".join([self.program, *self.args]),
            {
                "program": self.program,
                "args": list(self.args),
                "cwd": str(self.working_dir or self.session.cwd),
            },
        )

    def _resolve_stdin(self) -> tuple[str | None, tuple[CommandResult, ...]]:
        if isinstance(self.stdin_source, CommandStream):
            upstream = self.stdin_source.builder._capture_run()
            return select_command_output(upstream, self.stdin_source.stream), (
                upstream,
            )
        if isinstance(self.stdin_source, CommandResult):
            return self.stdin, (self.stdin_source,)
        return self.stdin, ()

    def _subprocess_env(self) -> dict[str, str]:
        base = dict(os.environ) if self.inherit_env else {}
        return {**base, **self.env_overrides}

    def _copy(self, **changes: Any) -> CommandBuilder:
        values = {
            "session": self.session,
            "program": self.program,
            "args": self.args,
            "working_dir": self.working_dir,
            "stdin": self.stdin,
            "env_overrides": self.env_overrides,
            "stdin_source": self.stdin_source,
            "inherit_env": self.inherit_env,
            "timeout_seconds": self.timeout_seconds,
            "output_path": self.output_path,
            "tmux_name": self.tmux_name,
            "capture_result": self.capture_result,
        }
        values.update(changes)
        return CommandBuilder(**values)

    def _record_result(self, result: CommandResult) -> None:
        self.session.command_history.append(result)

    def _effective_timeout(self, timeout: float | None) -> float | None:
        return self.timeout_seconds if timeout is None else timeout

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.session.cwd / candidate
        return candidate.resolve()


def validate_tmux_session_name(name: str) -> None:
    if not name or re.fullmatch(r"[A-Za-z0-9_.-]+", name) is None:
        raise ValueError(
            "tmux session name must contain only letters, numbers, '.', '_', or '-'"
        )


@dataclass
class TmuxProcessHandle:
    id: int
    pid: int
    program: str
    args: tuple[str, ...]
    session_name: str
    token: str
    marker: str
    capture_path: Path
    coordinator: TmuxCommandCoordinator
    upstream_results: tuple[CommandResult, ...] = ()
    timeout_seconds: float | None = None
    output_path: Path | None = None
    shell_command: str = ""
    _done: threading.Event = field(default_factory=threading.Event)
    _result: CommandResult | None = None
    _active: bool = False
    _capture_offset: int = 0
    _capture_decoder: Any = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")(errors="replace")
    )
    _capture_pending: str = ""
    _capture_started: bool = False
    _capture_finished: bool = False
    _sanitize_pending: str = ""
    _clean_chunks: list[str] = field(default_factory=list)
    _read_chunk_index: int = 0
    _state_lock: threading.RLock = field(default_factory=threading.RLock)

    def read(self, timeout: float | None = None) -> str:
        deadline = None if timeout is None else time.monotonic() + timeout
        done_deadline: float | None = None
        while True:
            self.coordinator.capture_output(self)
            with self._state_lock:
                if len(self._clean_chunks) > self._read_chunk_index:
                    chunk = "".join(self._clean_chunks[self._read_chunk_index :])
                    self._read_chunk_index = len(self._clean_chunks)
                    return chunk
                if self._done.is_set() and self._result is not None:
                    if done_deadline is None:
                        done_deadline = time.monotonic() + 0.25
                    elif time.monotonic() >= done_deadline:
                        return ""
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired([self.program, *self.args], timeout)
            time.sleep(0.05)

    def poll(self) -> int | None:
        if not self._done.is_set() or self._result is None:
            return None
        return self._result.exit_code

    def wait(self, timeout: float | None = None) -> CommandResult:
        effective_timeout = self.timeout_seconds if timeout is None else timeout
        if not self._done.wait(effective_timeout):
            self.kill()
            raise subprocess.TimeoutExpired([self.program, *self.args], effective_timeout)
        assert self._result is not None
        return self._result

    def kill(self) -> bool:
        return self.coordinator.kill(self)

    def text(self, timeout: float | None = None) -> str:
        return self.wait(timeout).text()

    def lines(self, timeout: float | None = None) -> list[str]:
        return self.wait(timeout).lines()

    def json(self, timeout: float | None = None) -> Any:
        return self.wait(timeout).json()

    def _complete(self, exit_code: int) -> None:
        if self._done.is_set():
            return
        stdout, errors = self._collect_final_output()
        with self._state_lock:
            self._result = CommandResult(
                stdout=stdout,
                stderr="\n".join(errors) + ("\n" if errors else ""),
                exit_code=exit_code,
                upstream_results=self.upstream_results,
            )
            self._done.set()
        self.capture_path.unlink(missing_ok=True)
        subprocess.run(
            [
                "tmux",
                "set-option",
                "-u",
                "-t",
                self.session_name,
                f"@pyrun_status_{self.marker}",
            ],
            capture_output=True,
            check=False,
        )

    def _collect_final_output(self) -> tuple[str, list[str]]:
        """Read the remaining pane output and copy it to output_path; return it with any errors."""
        stdout = ""
        errors: list[str] = []
        try:
            stdout = self.coordinator.capture_output(self, final=True)
        except Exception as exc:
            errors.append(f"failed to read command output: {exc}")
        if self.output_path is not None:
            try:
                write_text_file(self.output_path, stdout)
            except Exception as exc:
                errors.append(f"failed to write command output: {exc}")
        return stdout, errors


class TmuxCommandCoordinator:
    def __init__(self, session_name: str) -> None:
        self.session_name = session_name
        self._condition = threading.Condition()
        self._queue: list[TmuxProcessHandle] = []
        self._active: TmuxProcessHandle | None = None
        self._active_waiter: subprocess.Popen[bytes] | None = None
        self._pane_id: str | None = None
        self._ensure_session()
        threading.Thread(target=self._dispatch, daemon=True).start()

    def enqueue(self, handle: TmuxProcessHandle) -> None:
        with self._condition:
            self._queue.append(handle)
            self._condition.notify()

    def capture_output(
        self, handle: TmuxProcessHandle, final: bool = False
    ) -> str:
        with handle._state_lock:
            try:
                with handle.capture_path.open("rb") as capture:
                    capture.seek(handle._capture_offset)
                    chunk = capture.read()
                    handle._capture_offset = capture.tell()
            except FileNotFoundError:
                chunk = b""
            decoded = handle._capture_decoder.decode(chunk, final=final)
            consume_tmux_capture(handle, decoded, final=final)
            return "".join(handle._clean_chunks)

    def kill(self, handle: TmuxProcessHandle) -> bool:
        with self._condition:
            if handle._done.is_set():
                return False
            if handle is self._active:
                pane_id = self._pane_id
                if pane_id is not None:
                    subprocess.run(
                        ["tmux", "send-keys", "-t", pane_id, "C-c"],
                        capture_output=True,
                        check=False,
                    )
                threading.Thread(
                    target=self._force_kill_after_grace,
                    args=(handle, pane_id),
                    daemon=True,
                ).start()
                return True
            if handle in self._queue:
                self._queue.remove(handle)
                handle._complete(-9)
                return True
            return False

    def _force_kill_after_grace(
        self, handle: TmuxProcessHandle, pane_id: str | None
    ) -> None:
        time.sleep(0.25)
        with self._condition:
            if handle._done.is_set() or handle is not self._active:
                return
            if pane_id is not None:
                subprocess.run(
                    ["tmux", "respawn-pane", "-k", "-t", pane_id],
                    capture_output=True,
                    check=False,
                )
            if self._active_waiter is not None:
                self._active_waiter.kill()
            handle._complete(-9)

    def _ensure_session(self) -> None:
        if self._session_exists():
            return
        created = subprocess.run(
            ["tmux", "new-session", "-d", "-s", self.session_name],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0 and not self._session_exists():
            raise RuntimeError(created.stderr.strip() or "failed to create tmux session")

    def _session_exists(self) -> bool:
        return (
            subprocess.run(
                ["tmux", "has-session", "-t", self.session_name],
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )

    def _show_option(self, option: str) -> str:
        return subprocess.run(
            ["tmux", "show-option", "-qv", "-t", self.session_name, option],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()

    def _resolve_pane(self) -> str:
        stored = self._show_option("@pyrun_pane")
        if stored and pane_exists(stored):
            return stored
        panes = subprocess.run(
            ["tmux", "list-panes", "-t", self.session_name, "-F", "#{pane_id}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        pane_id = panes[0]
        subprocess.run(
            [
                "tmux",
                "set-option",
                "-t",
                self.session_name,
                "@pyrun_pane",
                pane_id,
            ],
            capture_output=True,
            check=True,
        )
        return pane_id

    def _dispatch(self) -> None:
        while True:
            with self._condition:
                while not self._queue:
                    self._condition.wait()
                handle = self._queue.pop(0)
                self._active = handle
                handle._active = True
            try:
                exit_code = self._run(handle)
                handle._complete(exit_code)
            except Exception:
                handle._complete(127)
            finally:
                with self._condition:
                    handle._active = False
                    self._active = None
                    self._active_waiter = None
                    self._pane_id = None

    def _run(self, handle: TmuxProcessHandle) -> int:
        lock = self._acquire_lock(handle)
        if lock is None:
            return -9
        pane_id: str | None = None
        try:
            if handle._done.is_set():
                return -9
            self._ensure_session()
            pane_id = self._resolve_pane()
            self._pane_id = pane_id
            if not self._wait_for_shell_idle(handle, pane_id):
                return -9 if handle._done.is_set() else 127
            return self._run_in_pane(handle, pane_id)
        finally:
            if pane_id is not None:
                subprocess.run(
                    ["tmux", "pipe-pane", "-t", pane_id],
                    capture_output=True,
                    check=False,
                )
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def _run_in_pane(self, handle: TmuxProcessHandle, pane_id: str) -> int:
        start_pane_capture(handle, pane_id)
        waiter = subprocess.Popen(
            ["tmux", "wait-for", handle.token],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._active_waiter = waiter
        if not send_pane_command(pane_id, build_tmux_shell_command(handle)):
            stop_process(waiter)
            return 127
        interrupted_exit_code = self._wait_for_command_signal(handle, waiter)
        if interrupted_exit_code is not None:
            return interrupted_exit_code
        self._wait_for_capture_done(handle)
        if handle._done.is_set() and handle._result is not None:
            return handle._result.exit_code
        try:
            return int(self._show_option(f"@pyrun_status_{handle.marker}"))
        except ValueError:
            return 127

    def _wait_for_command_signal(
        self, handle: TmuxProcessHandle, waiter: subprocess.Popen[bytes]
    ) -> int | None:
        """Wait for the command's tmux signal; return an exit code if the wait was cut short."""
        while waiter.poll() is None:
            if handle._done.is_set():
                stop_process(waiter)
                return handle._result.exit_code if handle._result is not None else -9
            if not self._session_exists():
                stop_process(waiter)
                return 127
            time.sleep(0.05)
        return None

    def _acquire_lock(self, handle: TmuxProcessHandle) -> io.TextIOWrapper | None:
        lock_path = Path(tempfile.gettempdir()) / "pyrun-tmux" / f"{self.session_name}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = lock_path.open("a+")
        while not handle._done.is_set():
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return lock
            except BlockingIOError:
                time.sleep(0.05)
        lock.close()
        return None

    def _wait_for_shell_idle(
        self, handle: TmuxProcessHandle, pane_id: str
    ) -> bool:
        while not handle._done.is_set():
            current = subprocess.run(
                ["tmux", "display-message", "-p", "-t", pane_id, "#{pane_current_command}"],
                capture_output=True,
                text=True,
                check=False,
            )
            if current.returncode != 0:
                return False
            if self._shell_is_idle(pane_id, current.stdout.strip()):
                return True
            time.sleep(0.05)
        return False

    def _shell_is_idle(self, pane_id: str, current_name: str) -> bool:
        """True when the pane runs its login shell; clears a stale @pyrun_active marker."""
        active = self._show_option("@pyrun_active")
        shell = self._show_option("@pyrun_shell")
        if not shell or shell.startswith("tmux"):
            shell = self._learn_shell_name(pane_id, current_name)
            if not shell:
                return False
        if current_name != shell:
            return False
        if active:
            subprocess.run(
                ["tmux", "set-option", "-u", "-t", self.session_name, "@pyrun_active"],
                capture_output=True,
                check=False,
            )
        return True

    def _learn_shell_name(self, pane_id: str, current_name: str) -> str:
        """Store the pane's shell name in @pyrun_shell; return "" while it is not known yet."""
        if current_name == "tmux":
            return ""
        resolved = self._pane_shell_name(pane_id)
        if not resolved or resolved.startswith("tmux"):
            return ""
        subprocess.run(
            ["tmux", "set-option", "-t", self.session_name, "@pyrun_shell", resolved],
            capture_output=True,
            check=False,
        )
        return resolved

    def _pane_shell_name(self, pane_id: str) -> str:
        pane_pid = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane_id, "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if not pane_pid.isdigit():
            return ""
        try:
            return Path(f"/proc/{pane_pid}/comm").read_text().strip()
        except OSError:
            return ""

    def _wait_for_capture_done(self, handle: TmuxProcessHandle) -> None:
        start = f"\x1ePYRUN_START_{handle.marker}\x1e"
        done = f"\x1ePYRUN_DONE_{handle.marker}:"
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                captured = handle.capture_path.read_text(errors="replace")
            except FileNotFoundError:
                captured = ""
            start_index = captured.rfind(start)
            if start_index >= 0 and captured.find(done, start_index) >= 0:
                return
            time.sleep(0.01)


def pane_exists(pane_id: str) -> bool:
    return (
        subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane_id, "#{pane_id}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def start_pane_capture(handle: TmuxProcessHandle, pane_id: str) -> None:
    handle.capture_path.parent.mkdir(parents=True, exist_ok=True)
    handle.capture_path.write_text("")
    pipe_command = f"cat >> {shlex.quote(str(handle.capture_path))}"
    subprocess.run(["tmux", "pipe-pane", "-t", pane_id, pipe_command], check=True)


def send_pane_command(pane_id: str, command: str) -> bool:
    sent = subprocess.run(
        ["tmux", "send-keys", "-t", pane_id, "-l", command],
        capture_output=True,
        check=False,
    )
    if sent.returncode == 0:
        sent = subprocess.run(
            ["tmux", "send-keys", "-t", pane_id, "Enter"],
            capture_output=True,
            check=False,
        )
    return sent.returncode == 0


def stop_process(process: subprocess.Popen[Any]) -> None:
    process.kill()
    process.wait()


_tmux_coordinators: dict[str, TmuxCommandCoordinator] = {}
_tmux_coordinators_lock = threading.Lock()


def tmux_coordinator_for(session_name: str) -> TmuxCommandCoordinator:
    with _tmux_coordinators_lock:
        coordinator = _tmux_coordinators.get(session_name)
        if coordinator is None:
            coordinator = TmuxCommandCoordinator(session_name)
            _tmux_coordinators[session_name] = coordinator
    return coordinator


def tmux_pane_pid(session_name: str) -> int:
    pane = subprocess.run(
        ["tmux", "display-message", "-p", "-t", session_name, "#{pane_pid}"],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return int(pane.stdout.strip())
    except ValueError:
        return 0


def spawn_tmux_command(
    builder: CommandBuilder, upstream_results: tuple[CommandResult, ...]
) -> TmuxProcessHandle:
    assert builder.tmux_name is not None
    coordinator = tmux_coordinator_for(builder.tmux_name)
    process_id = next(_process_ids)
    pid = tmux_pane_pid(builder.tmux_name)
    marker = uuid.uuid4().hex
    handle = TmuxProcessHandle(
        id=process_id,
        pid=pid,
        program=builder.program,
        args=builder.args,
        session_name=builder.tmux_name,
        token=f"pyrun-{marker}",
        marker=marker,
        capture_path=Path(tempfile.gettempdir()) / "pyrun-tmux" / f"{marker}.log",
        coordinator=coordinator,
        upstream_results=upstream_results,
        timeout_seconds=builder.timeout_seconds,
        output_path=builder.output_path,
    )
    handle.shell_command = build_command_argv(builder)
    coordinator.enqueue(handle)
    return handle


def build_command_argv(builder: CommandBuilder) -> str:
    command = shlex.join([builder.program, *builder.args])
    for key in builder.env_overrides:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is None:
            raise ValueError(f"invalid environment variable name: {key!r}")
    environment = [
        shlex.quote(f"{key}={value}") for key, value in builder.env_overrides.items()
    ]
    if not builder.inherit_env:
        command = " ".join(["env", "-i", "--", *environment, command])
    elif environment:
        command = " ".join(["env", "--", *environment, command])
    working_dir = builder.working_dir or builder.session.cwd
    return f"cd {shlex.quote(str(working_dir))} && {command}"


def build_tmux_shell_command(handle: TmuxProcessHandle) -> str:
    start = f"PYRUN_START_{handle.marker}"
    done = f"PYRUN_DONE_{handle.marker}"
    status_option = f"@pyrun_status_{handle.marker}"
    active_option = "@pyrun_active"
    command = handle.shell_command
    return (
        f"tmux set-option -t {shlex.quote(handle.session_name)} {active_option} {shlex.quote(handle.marker)}; "
        f"printf '\\036%s\\036' {shlex.quote(start)}; "
        f"({command}); __pyrun_status=$?; "
        f"printf '\\036%s:%s\\036' {shlex.quote(done)} \"$__pyrun_status\"; "
        f"tmux set-option -t {shlex.quote(handle.session_name)} {status_option} \"$__pyrun_status\"; "
        f"tmux set-option -u -t {shlex.quote(handle.session_name)} {active_option}; "
        f"tmux wait-for -S {shlex.quote(handle.token)}"
    )


def consume_tmux_capture(
    handle: TmuxProcessHandle, decoded: str, final: bool = False
) -> None:
    if handle._capture_finished:
        return
    handle._capture_pending += decoded
    if not handle._capture_started and not skip_to_capture_start(handle):
        return
    done_index = handle._capture_pending.find(f"\x1ePYRUN_DONE_{handle.marker}:")
    if done_index >= 0:
        handle._capture_finished = True
        flush_tmux_capture(handle, handle._capture_pending[:done_index])
        return
    if final:
        flush_tmux_capture(handle, handle._capture_pending)
        return
    content, handle._capture_pending = split_before_last_record_separator(
        handle._capture_pending
    )
    if content:
        append_sanitized_tmux_output(handle, content, final=False)


def skip_to_capture_start(handle: TmuxProcessHandle) -> bool:
    """Drop pending pane output up to the start marker; return whether it was found."""
    start = f"\x1ePYRUN_START_{handle.marker}\x1e"
    start_index = handle._capture_pending.find(start)
    if start_index < 0:
        handle._capture_pending = handle._capture_pending[-len(start) :]
        return False
    handle._capture_pending = handle._capture_pending[start_index + len(start) :]
    handle._capture_started = True
    return True


def flush_tmux_capture(handle: TmuxProcessHandle, content: str) -> None:
    handle._capture_pending = ""
    append_sanitized_tmux_output(handle, content, final=True)


def split_before_last_record_separator(text: str) -> tuple[str, str]:
    """Split text so a possibly incomplete \\x1e marker stays pending."""
    marker_index = text.rfind("\x1e")
    if marker_index < 0:
        return text, ""
    return text[:marker_index], text[marker_index:]


def append_sanitized_tmux_output(
    handle: TmuxProcessHandle, content: str, final: bool
) -> None:
    text = handle._sanitize_pending + content
    clean, consumed = strip_terminal_controls(text)
    handle._sanitize_pending = "" if final else text[consumed:]
    if clean:
        handle._clean_chunks.append(clean)


def strip_terminal_controls(text: str) -> tuple[str, int]:
    """Drop escape sequences and carriage returns.

    Return the clean text and how many characters were consumed; an incomplete
    escape sequence at the end stays unconsumed.
    """
    clean: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "\x1b":
            end = terminal_escape_end(text, index)
            if end is None:
                break
            index = end
            continue
        if text[index] != "\r":
            clean.append(text[index])
        index += 1
    return "".join(clean), index


def terminal_escape_end(text: str, index: int) -> int | None:
    """Return the index after the escape sequence at text[index], or None if it is incomplete."""
    if index + 1 >= len(text):
        return None
    kind = text[index + 1]
    if kind == "[":
        return control_sequence_end(text, index)
    if kind in ("P", "]"):
        return control_string_end(text, index, kind)
    return index + 2


def control_sequence_end(text: str, index: int) -> int | None:
    """CSI: parameters run until a final byte in the @..~ range."""
    end = index + 2
    while end < len(text) and not ("@" <= text[end] <= "~"):
        end += 1
    if end >= len(text):
        return None
    return end + 1


def control_string_end(text: str, index: int, kind: str) -> int | None:
    """DCS (P) ends at ESC \\; OSC (]) ends at BEL or ESC \\."""
    bell = text.find("\x07", index + 2) if kind == "]" else -1
    terminator = text.find("\x1b\\", index + 2)
    candidates = [position for position in (bell, terminator) if position >= 0]
    if not candidates:
        return None
    end = min(candidates)
    return end + (1 if text[end] == "\x07" else 2)


@dataclass
class ProcessHandle:
    id: int
    pid: int
    program: str
    args: tuple[str, ...]
    stdin: str | None
    process: subprocess.Popen[str]
    upstream_results: tuple[CommandResult, ...] = ()
    timeout_seconds: float | None = None
    output_path: Path | None = None
    _result: CommandResult | None = None

    def wait(self, timeout: float | None = None) -> CommandResult:
        if self._result is not None:
            return self._result
        effective_timeout = self.timeout_seconds if timeout is None else timeout
        try:
            stdout, stderr = self.process.communicate(
                input=self.stdin,
                timeout=effective_timeout,
            )
        except subprocess.TimeoutExpired as exc:
            kill_command_process_group(self.process)
            stdout, stderr = self.process.communicate()
            self._store_result(stdout, stderr)
            raise subprocess.TimeoutExpired(
                [self.program, *self.args],
                exc.timeout,
                output=stdout,
                stderr=stderr,
            ) from exc
        return self._store_result(stdout, stderr)

    def _store_result(self, stdout: str, stderr: str) -> CommandResult:
        self._result = CommandResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=self.process.returncode,
            upstream_results=self.upstream_results,
        )
        self._write_output()
        return self._result

    def _write_output(self) -> None:
        if self.output_path is not None and self._result is not None:
            write_text_file(self.output_path, self._result.stdout)

    def kill(self) -> bool:
        return kill_command_process_group(self.process)

    def text(self, timeout: float | None = None) -> str:
        return self.wait(timeout).text()

    def lines(self, timeout: float | None = None) -> list[str]:
        return self.wait(timeout).lines()

    def json(self, timeout: float | None = None) -> Any:
        return self.wait(timeout).json()


def normalize_env_updates(
    name_or_values: str | dict[Any, Any], value: object | None
) -> dict[str, str]:
    if isinstance(name_or_values, dict):
        return {str(key): str(item) for key, item in name_or_values.items()}
    if value is None:
        raise ValueError("env requires a value when name is provided")
    return {str(name_or_values): str(value)}


def required_commit_subject(options: dict[str, Any]) -> str:
    value = str(options.get("subject", options.get("message", "")))
    if not value:
        raise ValueError("subject or message is required")
    if "\n" in value or "\r" in value:
        raise ValueError("subject must be a single line")
    return value


def commit_message(subject: str, options: dict[str, Any]) -> str:
    body_parts: list[str] = []
    if body := options.get("body"):
        body_parts.append(str(body))
    if body_lines := options.get("body_lines", options.get("bodyLines")):
        body_parts.append("\n".join(str(line) for line in body_lines))
    body = "\n\n".join(part for part in body_parts if part)
    return f"{subject}\n\n{body}\n" if body else f"{subject}\n"


def append_commit_flags(
    builder: CommandBuilder, options: dict[str, Any]
) -> CommandBuilder:
    flag_map = {
        "amend": "--amend",
        "no_edit": "--no-edit",
        "noEdit": "--no-edit",
        "allow_empty": "--allow-empty",
        "allowEmpty": "--allow-empty",
        "no_verify": "--no-verify",
        "noVerify": "--no-verify",
        "signoff": "--signoff",
        "all": "--all",
    }
    for key, flag in flag_map.items():
        if options.get(key):
            builder = builder(flag)
    return builder


def normalize_paths(options: dict[str, Any]) -> list[str]:
    values: list[Any] = []
    for key in ("paths", "files"):
        item = options.get(key)
        if item:
            values.extend(item if isinstance(item, list | tuple) else [item])
    for key in ("path", "file"):
        if item := options.get(key):
            values.append(item)
    return [str(value) for value in values]


def append_options(builder: CommandBuilder, options: dict[str, Any]) -> CommandBuilder:
    for key, value in options.items():
        flag = "--" + str(key).replace("_", "-")
        if isinstance(value, bool):
            if value:
                builder = builder(flag)
        elif isinstance(value, list | tuple):
            builder = builder(flag, ",".join(str(item) for item in value))
        elif value is not None:
            builder = builder(flag, value)
    return builder


def gh_builder(
    session: Session,
    prefix: list[str],
    target: int | str | None,
    options: dict[str, Any] | None,
) -> CommandBuilder:
    builder = CommandBuilder(session, "gh")(*prefix)
    if target is not None:
        builder = builder(str(target))
    return append_options(builder, options or {})


def ssh_base_args(options: dict[str, Any]) -> list[str]:
    host = options.get("host")
    if not host:
        raise ValueError("ssh host is required")
    destination = f"{options['user']}@{host}" if options.get("user") else str(host)
    args = ["ssh"]
    if port := options.get("port"):
        args.extend(["-p", str(port)])
    args.append(destination)
    return args


class CommandNamespace:
    def __init__(self, session: Session, immediate: bool) -> None:
        self._session = session
        self._immediate = immediate

    def __getattr__(self, program: str) -> Any:
        command = CommandBuilder(self._session, program.replace("_", "-"))
        if self._immediate:
            return ImmediateCommand(command)
        return command

    def command(self, program: object, *args: object) -> CommandBuilder | int:
        builder = self._build_command(program, args)
        if self._immediate:
            return ImmediateCommand(builder)()
        return builder

    def cmd(self, program: object, *args: object) -> CommandBuilder | int:
        return self.command(program, *args)

    def _build_command(
        self,
        program: object,
        args: tuple[object, ...],
    ) -> CommandBuilder:
        if isinstance(program, (list, tuple)):
            if args:
                raise TypeError("argv list form does not accept additional arguments")
            if not program:
                raise ValueError("argv list must include a program")
            builder = CommandBuilder(self._session, str(program[0]))(*program[1:])
        else:
            builder = CommandBuilder(self._session, str(program))(*args)
        return builder

    def history(self) -> list[CommandResult]:
        return list(self._session.command_history)

    def last(self, index: int = -1) -> CommandResult:
        try:
            return self._session.command_history[index]
        except IndexError as exc:
            raise IndexError("no previous command results are available") from exc


class ImmediateCommand:
    def __init__(self, command: CommandBuilder) -> None:
        self._command = command

    def __call__(self, *args: object) -> int:
        command = self._command(*args)
        result = command.run()
        assert isinstance(result, int)
        return result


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

    def wait(self, params: Any) -> Any:
        if isinstance(params, str):
            params = {"agentId": params}
        return self._request_handler("agents.wait", params)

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


class PiBridge:
    def __init__(self, snapshot: Any, request_handler: PiRequestHandler) -> None:
        footer = snapshot.get("footer") if isinstance(snapshot, dict) else None
        self.footer = PiFooter(footer)
        self.agents = PiAgents(request_handler)
        self.messages = PiMessages(request_handler)
        self.models = PiModels(request_handler)
        self.tools = PiTools(request_handler)
        self.commands = PiCommands(request_handler)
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


def evaluation_result(
    kind: str, code: str, console_history: list[str], **fields: Any
) -> dict[str, Any]:
    return {"type": kind, "executed": code, "console": console_history, **fields}


class SessionStore:
    def __init__(self, auto_approve: bool = True) -> None:
        self._auto_approve = auto_approve
        self._sessions: dict[str, Session] = {}

    @classmethod
    def pending_approval(cls) -> SessionStore:
        return cls(auto_approve=False)

    @classmethod
    def new_auto_approve(cls) -> SessionStore:
        return cls(auto_approve=True)

    def evaluate(
        self,
        code: str,
        session_id: str = "default",
        pi: Any | None = None,
        pi_bridge: bool = False,
        pi_request_handler: PiRequestHandler | None = None,
        console_writer: ConsoleWriter | None = None,
    ) -> dict[str, Any]:
        session = self._session(session_id)
        console_history: list[str] = []
        stdout, stderr = build_streaming_consoles(console_history, console_writer)
        pi_global = self._build_pi_global(pi, pi_bridge, pi_request_handler)
        try:
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
                session_local_os_cwd(session),
            ):
                value = evaluate_python(code, session.build_globals(pi_global))
                flush_streaming_consoles(stdout, stderr)
        except ApprovalRequired as exc:
            flush_streaming_consoles(stdout, stderr)
            return evaluation_result(
                "needs_approval", code, console_history, approval=exc.approval
            )
        except Exception as exc:  # noqa: BLE001 - error is returned to JSONL caller.
            flush_streaming_consoles(stdout, stderr)
            return evaluation_result("error", code, console_history, error=f"Error: {exc}")
        return evaluation_result(
            "completed", code, console_history, value=to_json_value(value)
        )

    def _build_pi_global(
        self,
        snapshot: Any | None,
        pi_bridge: bool,
        pi_request_handler: PiRequestHandler | None,
    ) -> PiBridge | None:
        if not pi_bridge:
            return None
        if pi_request_handler is None:
            raise ValueError("pi_bridge requires a Pi request handler")
        return PiBridge(snapshot or {}, pi_request_handler)

    def _session(self, session_id: str) -> Session:
        if not session_id:
            raise ValueError("session_id must not be empty")
        if session_id not in self._sessions:
            self._sessions[session_id] = Session(auto_approve=self._auto_approve)
        return self._sessions[session_id]


DIRECT_PROCESS_MODULES = {"subprocess"}
DIRECT_PROCESS_OS_CALLS = {"system", "popen"}
DIRECT_PROCESS_OS_PREFIXES = ("exec", "spawn")
DIRECT_PROCESS_GUIDANCE = "Use run.<program>(*args) for routine command execution, or cli.<program>(*args) when you need the advanced command builder (cwd, env, stdin, streams, piping, or inspection). Command names are resolved dynamically, so dir(run) and dir(cli) may be empty even when run.<program> works."


class DirectProcessExecutionVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.subprocess_aliases: set[str] = set()
        self.os_aliases: set[str] = set()
        self.imported_process_functions: dict[str, str] = {}
        self.violations: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root_name = alias.name.split(".", 1)[0]
            local_name = alias.asname or root_name
            if root_name in DIRECT_PROCESS_MODULES:
                self.subprocess_aliases.add(local_name)
            elif root_name == "os":
                self.os_aliases.add(local_name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "subprocess":
            for alias in node.names:
                local_name = alias.asname or alias.name
                self.imported_process_functions[local_name] = f"subprocess.{alias.name}"
        elif node.module == "os":
            for alias in node.names:
                if is_direct_os_process_call(alias.name):
                    local_name = alias.asname or alias.name
                    self.imported_process_functions[local_name] = f"os.{alias.name}"
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        call_name = direct_process_call_name(
            node.func,
            self.subprocess_aliases,
            self.os_aliases,
            self.imported_process_functions,
        )
        if call_name is not None:
            self.violations.append(call_name)
        self.generic_visit(node)


def reject_direct_process_execution(code: str) -> None:
    try:
        module = ast.parse(code, mode="exec")
    except SyntaxError:
        return
    visitor = DirectProcessExecutionVisitor()
    visitor.visit(module)
    if visitor.violations:
        call_name = visitor.violations[0]
        raise ValueError(
            f"Direct process execution via {call_name} is not allowed in pyrun_eval. {DIRECT_PROCESS_GUIDANCE}"
        )


def direct_process_call_name(
    func: ast.expr,
    subprocess_aliases: set[str],
    os_aliases: set[str],
    imported_process_functions: dict[str, str],
) -> str | None:
    if isinstance(func, ast.Name):
        return imported_process_functions.get(func.id)
    if not isinstance(func, ast.Attribute):
        return None
    owner = func.value
    if isinstance(owner, ast.Name):
        if owner.id in subprocess_aliases:
            return f"subprocess.{func.attr}"
        if owner.id in os_aliases and is_direct_os_process_call(func.attr):
            return f"os.{func.attr}"
    return None


def is_direct_os_process_call(name: str) -> bool:
    return name in DIRECT_PROCESS_OS_CALLS or name.startswith(
        DIRECT_PROCESS_OS_PREFIXES
    )


def evaluate_python(code: str, globals_map: dict[str, Any]) -> Any:
    reject_direct_process_execution(code)
    try:
        compiled = compile(code, "<pyrun>", "eval")
    except SyntaxError:
        return evaluate_statements(code, globals_map)
    return eval(compiled, globals_map)  # noqa: S307 - prototype intentionally evaluates caller code.


def evaluate_statements(code: str, globals_map: dict[str, Any]) -> Any:
    module = ast.parse(code, mode="exec")
    accelerate_path_searches(module)
    if module.body and isinstance(module.body[-1], ast.Expr):
        return evaluate_exec_with_trailing_expr(module, globals_map)
    compiled = compile(module, "<pyrun>", "exec")
    exec(compiled, globals_map)  # noqa: S102 - prototype intentionally executes caller code.
    return None


def evaluate_exec_with_trailing_expr(
    module: ast.Module, globals_map: dict[str, Any]
) -> Any:
    prefix = ast.Module(body=module.body[:-1], type_ignores=module.type_ignores)
    ast.fix_missing_locations(prefix)
    if prefix.body:
        exec(compile(prefix, "<pyrun>", "exec"), globals_map)  # noqa: S102
    expression = ast.Expression(module.body[-1].value)
    ast.fix_missing_locations(expression)
    return eval(compile(expression, "<pyrun>", "eval"), globals_map)  # noqa: S307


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
    (dict, lambda value: {str(key): to_json_value(item) for key, item in value.items()}),
    ((list, tuple), lambda value: [to_json_value(item) for item in value]),
)
