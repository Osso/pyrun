from __future__ import annotations

import builtins
import collections
import contextlib
import difflib
import glob
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import time
import types
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


from .command_io import (
    CAPTURE_LIMIT_CHARS,
    CommandResult,
    CommandStreamIO,
    PIPE_READ_BYTES,
    SPILL_DIR,
    SPILL_RETENTION_SECONDS,
    StreamCapture,
    TEXT_ENCODING,
    command_process_options,
    copy_chunk_to_output,
    feed_command_stdin,
    join_io_threads_before_deadline,
    kill_command_groups_after_grace,
    kill_command_process_group,
    open_command_output_file,
    prune_stale_spills,
    pump_command_stream,
    remaining_seconds,
    start_daemon_thread,
)
from .commands import (
    CommandBuilder,
    CommandNamespace,
    CommandStream,
    FileCommand,
    ImmediateCommand,
    ProcessHandle,
    append_commit_flags,
    append_options,
    commit_message,
    gh_builder,
    normalize_env_updates,
    normalize_paths,
    required_commit_subject,
    select_command_output,
    ssh_base_args,
    unstarted_text,
    validate_command_stream_name,
)
from .data_helpers import (
    AttrDict,
    HelperValue,
    ObjNamespace,
    SeqNamespace,
    TextNamespace,
    detect_format,
    get_path,
    get_path_part,
    helper_namespace_for,
    hr,
    matches_filter,
    open_data_file,
    ordered_union_keys,
    parse_or_serialize_delimited,
    read_delimited_file,
    read_toml_file,
    reject_fields,
    select_fields,
    serialize_delimited_rows,
    wrap_helper_result,
    write_delimited_file,
    write_delimited_rows,
    write_json_file,
    write_json_lines_file,
    write_text_file,
)
from .evaluation import (
    DIRECT_PROCESS_GUIDANCE,
    DIRECT_PROCESS_MODULES,
    DIRECT_PROCESS_OS_CALLS,
    DIRECT_PROCESS_OS_PREFIXES,
    DirectProcessExecutionVisitor,
    direct_process_call_name,
    evaluate_exec_with_trailing_expr,
    evaluate_python,
    evaluate_statements,
    is_direct_os_process_call,
    reject_direct_process_execution,
)
from .file_patch import (
    FilePatch,
    PatchHunk,
    apply_hunk_lines,
    apply_hunks,
    choose_patch_target,
    copy_expected_line,
    ensure_expected_line,
    find_match_offsets,
    normalize_replace_options,
    parse_diff_path,
    parse_file_patches,
    parse_hunk_header,
    parse_hunks,
    parse_patch_input,
    remove_expected_line,
    replace_occurrence,
    replace_text,
)
from .http_client import (
    HttpClient,
    HttpNamespace,
    HttpRequestBuilder,
    HttpResponse,
    build_url_request,
    encode_request_body,
    http_response_from,
    join_base_url,
    merge_http_options,
)
from .json_values import (
    JSON_SERIALIZERS,
    command_builder_to_json,
    command_result_to_json,
    command_stream_to_json,
    http_request_to_json,
    http_response_to_json,
    process_handle_to_json,
    search_result_to_json,
    tmux_process_handle_to_json,
    to_json_value,
)
from .path_glob import glob_paths
from .pi_bridge import (
    CONSOLE_LINE_LIMIT,
    ConsoleWriter,
    PiAgents,
    PiBridge,
    PiCommands,
    PiFooter,
    PiMessages,
    PiModels,
    PiRequestHandler,
    PiTools,
    StreamingConsole,
    build_streaming_consoles,
    flush_streaming_consoles,
)
from .search import (
    FdNamespace,
    RgNamespace,
    SearchResult,
    collect_rg_matches,
    compile_rg_pattern,
    excluded_path,
    fd_path_matches,
    find_rg_submatches,
    is_hidden_name,
    iter_rg_files,
    normalize_fd_options,
    normalize_rg_options,
    normalize_rg_paths,
    read_text_lines,
    relative_depth,
    render_rg_stdout,
    rg_glob_matches,
    rg_json_event,
    walk_fd_paths,
    walk_search_files,
)
from .session_paths import (
    approve_fs_write,
    format_path,
    resolve_session_path,
    session_local_os_cwd,
)
from .tmux import (
    TmuxCommandCoordinator,
    TmuxProcessHandle,
    append_sanitized_tmux_output,
    build_command_argv,
    build_tmux_shell_command,
    consume_tmux_capture,
    control_sequence_end,
    control_string_end,
    pane_exists,
    send_pane_command,
    skip_to_capture_start,
    spawn_tmux_command,
    split_before_marker_start,
    start_pane_capture,
    stop_process,
    strip_terminal_controls,
    terminal_escape_end,
    tmux_coordinator_for,
    tmux_pane_pid,
    validate_tmux_session_name,
)
from .tools import (
    BrowserTools,
    FileTools,
    GitTools,
    GithubTools,
    KubectlNamespace,
    SqliteNamespace,
    SshTools,
    TempNamespace,
    TmpDir,
    TmpFile,
    TmuxTools,
    Tools,
    build_read_web_command,
    execute_read_web_command,
    normalize_read_web_options,
    normalize_read_web_url,
    positive_integer_option,
    positive_number_option,
    web_page_from_text,
)

# Names importable from pyrun.runtime, including those defined in its submodules.
__all__ = [
    "CAPTURE_LIMIT_CHARS",
    "CONSOLE_LINE_LIMIT",
    "DIRECT_PROCESS_GUIDANCE",
    "DIRECT_PROCESS_MODULES",
    "DIRECT_PROCESS_OS_CALLS",
    "DIRECT_PROCESS_OS_PREFIXES",
    "JSON_SERIALIZERS",
    "PIPE_READ_BYTES",
    "SPILL_DIR",
    "SPILL_RETENTION_SECONDS",
    "TEXT_ENCODING",
    "ApprovalRequired",
    "AttrDict",
    "BrowserTools",
    "CommandBuilder",
    "CommandNamespace",
    "CommandResult",
    "CommandStream",
    "CommandStreamIO",
    "ConsoleWriter",
    "DirectProcessExecutionVisitor",
    "FdNamespace",
    "FilePatch",
    "FileSystem",
    "FileTools",
    "GitTools",
    "GithubTools",
    "HelperValue",
    "Host",
    "HttpClient",
    "HttpNamespace",
    "HttpRequestBuilder",
    "HttpResponse",
    "ImmediateCommand",
    "KubectlNamespace",
    "ObjNamespace",
    "PatchHunk",
    "PiAgents",
    "PiBridge",
    "PiCommands",
    "PiFooter",
    "PiMessages",
    "PiModels",
    "PiRequestHandler",
    "PiTools",
    "ProcessHandle",
    "RgNamespace",
    "SearchResult",
    "SeqNamespace",
    "Session",
    "SessionStore",
    "SqliteNamespace",
    "SshTools",
    "StreamCapture",
    "StreamingConsole",
    "TempNamespace",
    "TextNamespace",
    "TmpDir",
    "TmpFile",
    "TmuxCommandCoordinator",
    "TmuxProcessHandle",
    "TmuxTools",
    "Tools",
    "append_commit_flags",
    "append_options",
    "append_sanitized_tmux_output",
    "apply_hunk_lines",
    "apply_hunks",
    "approve_fs_write",
    "build_command_argv",
    "build_eval_builtins",
    "build_pi_module",
    "build_read_web_command",
    "build_streaming_consoles",
    "build_tmux_shell_command",
    "build_url_request",
    "choose_patch_target",
    "collect_rg_matches",
    "command_builder_to_json",
    "command_process_options",
    "command_result_to_json",
    "command_stream_to_json",
    "commit_message",
    "compile_rg_pattern",
    "consume_tmux_capture",
    "control_sequence_end",
    "control_string_end",
    "copy_chunk_to_output",
    "copy_expected_line",
    "detect_format",
    "direct_process_call_name",
    "encode_request_body",
    "ensure_expected_line",
    "evaluate_exec_with_trailing_expr",
    "evaluate_python",
    "evaluate_statements",
    "evaluation_result",
    "excluded_path",
    "execute_read_web_command",
    "fd_path_matches",
    "feed_command_stdin",
    "find_match_offsets",
    "find_rg_submatches",
    "flush_streaming_consoles",
    "format_path",
    "get_path",
    "get_path_part",
    "gh_builder",
    "helper_namespace_for",
    "hr",
    "http_request_to_json",
    "http_response_from",
    "http_response_to_json",
    "is_direct_os_process_call",
    "is_hidden_name",
    "iter_rg_files",
    "join_base_url",
    "join_io_threads_before_deadline",
    "kill_command_process_group",
    "matches_filter",
    "merge_http_options",
    "normalize_env_updates",
    "normalize_fd_options",
    "normalize_paths",
    "normalize_read_web_options",
    "normalize_read_web_url",
    "normalize_replace_options",
    "normalize_rg_options",
    "normalize_rg_paths",
    "open_command_output_file",
    "open_data_file",
    "ordered_union_keys",
    "pane_exists",
    "parse_diff_path",
    "parse_file_patches",
    "parse_hunk_header",
    "parse_hunks",
    "parse_or_serialize_delimited",
    "parse_patch_input",
    "positive_integer_option",
    "positive_number_option",
    "process_handle_to_json",
    "prune_stale_spills",
    "pump_command_stream",
    "read_delimited_file",
    "read_text_lines",
    "read_toml_file",
    "reject_direct_process_execution",
    "reject_fields",
    "relative_depth",
    "remaining_seconds",
    "remove_expected_line",
    "render_rg_stdout",
    "replace_occurrence",
    "replace_text",
    "required_commit_subject",
    "resolve_session_path",
    "rg_glob_matches",
    "rg_json_event",
    "search_result_to_json",
    "select_command_output",
    "select_fields",
    "send_pane_command",
    "serialize_delimited_rows",
    "session_local_os_cwd",
    "skip_to_capture_start",
    "spawn_tmux_command",
    "split_before_marker_start",
    "ssh_base_args",
    "start_daemon_thread",
    "start_pane_capture",
    "stop_process",
    "strip_terminal_controls",
    "terminal_escape_end",
    "tmux_coordinator_for",
    "tmux_pane_pid",
    "tmux_process_handle_to_json",
    "to_json_value",
    "validate_command_stream_name",
    "validate_tmux_session_name",
    "walk_fd_paths",
    "walk_search_files",
    "web_page_from_text",
    "wrap_helper_result",
    "write_delimited_file",
    "write_delimited_rows",
    "write_json_file",
    "write_json_lines_file",
    "write_text_file",
]


class ApprovalRequired(Exception):
    def __init__(self, approval: dict[str, Any]) -> None:
        super().__init__(approval.get("summary", "approval required"))
        self.approval = approval


class _EvalGlobals(dict[str, Any]):
    """Allow the import hook to refer to the live namespace without owning it."""

    __slots__ = ("__weakref__",)


@dataclass
class Session:
    cwd: Path = field(default_factory=lambda: Path.cwd())
    ctx: AttrDict = field(default_factory=AttrDict)
    auto_approve: bool = True
    approval_counter: int = 0
    # The commands of the present evaluation with a method such as tee().
    file_commands: list[FileCommand] = field(default_factory=list)
    spawned_commands: list[ProcessHandle] = field(default_factory=list)

    def stop_spawned_commands(self, stderr: StreamingConsole) -> None:
        handles, self.spawned_commands = self.spawned_commands, []
        terminated = []
        for handle in handles:
            if handle.terminate_uncollected(stderr):
                terminated.append(handle.process)
        kill_command_groups_after_grace(terminated)

    def build_globals(self, pi: Any | None = None) -> dict[str, Any]:
        host = Host(self)
        fs = FileSystem(self)
        cli = CommandNamespace(self, immediate=False)
        run = CommandNamespace(self, immediate=True)
        globals_map = _EvalGlobals(
            {
                "json": json,
                "datetime": datetime,
                "timedelta": timedelta,
                "timezone": timezone,
                "Path": Path,
                "os": os,
                "re": re,
                "sys": sys,
                "time": time,
                "collections": collections,
                "difflib": difflib,
                "glob": glob,
                "hashlib": hashlib,
                "shutil": shutil,
                "struct": struct,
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
        )
        if pi is not None:
            globals_map["pi"] = pi
        globals_map["__builtins__"] = build_eval_builtins(weakref.proxy(globals_map))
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


@contextlib.contextmanager
def empty_stdin():
    """The process stdin carries the requests, so evaluated code must not read it."""
    original = sys.stdin
    sys.stdin = io.StringIO()
    try:
        yield
    finally:
        sys.stdin = original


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

    def read_json(self, path: str | os.PathLike[str]) -> Any:
        return self.open(path, "json")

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
        entry = self._session.cwd / Path(path).expanduser()
        # Only the parent is resolved: a link itself is removed, not its target.
        target = entry.parent.resolve() / entry.name
        self._session.require_approval(
            "fs.remove", f"Remove {target}", {"path": str(target)}
        )
        target.unlink()
        return True

    def glob(self, pattern: str) -> list[str]:
        return sorted(glob_paths(pattern, self._session.cwd))

    def _resolve(self, path: str | os.PathLike[str]) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self._session.cwd / candidate
        return candidate.resolve()


def format_evaluation_error(exc: BaseException) -> str:
    """`Error: <ExceptionType>: <message>`, or `Error: <ExceptionType>` without a message."""
    message = str(exc)
    if (
        isinstance(exc, AttributeError)
        and exc.name == "capture"
        and isinstance(exc.obj, CommandResult)
    ):
        message += "; the result is already captured: use cli.x().pipe_to(cli.y()).text() or cli.x().capture().run()"
    name = type(exc).__name__
    return f"Error: {name}: {message}" if message else f"Error: {name}"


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
        session.file_commands.clear()
        console_history: list[str] = []
        stdout, stderr = build_streaming_consoles(console_history, console_writer)
        pi_global = self._build_pi_global(pi, pi_bridge, pi_request_handler)
        try:
            with (
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
                empty_stdin(),
                session_local_os_cwd(session),
            ):
                try:
                    value = evaluate_python(
                        code,
                        session.build_globals(pi_global),
                        allow_rg=session.auto_approve,
                    )
                    if unstarted := unstarted_text(session.file_commands):
                        raise RuntimeError(unstarted)
                    value = to_json_value(value)
                finally:
                    flush_streaming_consoles(stdout, stderr)
                    session.stop_spawned_commands(stderr)
        except ApprovalRequired as exc:
            return evaluation_result(
                "needs_approval", code, console_history, approval=exc.approval
            )
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - error is returned to JSONL caller.
            unstarted = unstarted_text(session.file_commands)
            if isinstance(exc, SystemExit) and exc.code in (None, 0):
                if unstarted:
                    return evaluation_result("error", code, console_history, error=f"Error: RuntimeError: {unstarted}")
                return evaluation_result("completed", code, console_history, value=None)
            error = format_evaluation_error(exc)
            if unstarted and unstarted not in error:
                error += f"\n{unstarted}"
            return evaluation_result("error", code, console_history, error=error)
        return evaluation_result("completed", code, console_history, value=value)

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

