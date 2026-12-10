from __future__ import annotations

import ast
import builtins
import contextlib
import glob as glob_module
import io
import itertools
import json
import math
import os
import types
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import Any

from .path_search import accelerate_path_searches

from .command_io import (
    command_process_options as command_process_options,
    kill_command_process_group as kill_command_process_group,
    TEXT_ENCODING as TEXT_ENCODING,
    PIPE_READ_BYTES as PIPE_READ_BYTES,
    CAPTURE_LIMIT_CHARS as CAPTURE_LIMIT_CHARS,
    SPILL_DIR as SPILL_DIR,
    SPILL_RETENTION_SECONDS as SPILL_RETENTION_SECONDS,
    prune_stale_spills as prune_stale_spills,
    StreamCapture as StreamCapture,
    open_command_output_file as open_command_output_file,
    remaining_seconds as remaining_seconds,
    start_daemon_thread as start_daemon_thread,
    feed_command_stdin as feed_command_stdin,
    pump_command_stream as pump_command_stream,
    copy_chunk_to_output as copy_chunk_to_output,
    join_io_threads_before_deadline as join_io_threads_before_deadline,
    CommandStreamIO as CommandStreamIO,
    CommandResult as CommandResult,
    _process_ids as _process_ids,
)
from .data_helpers import (
    TextNamespace as TextNamespace,
    SeqNamespace as SeqNamespace,
    ObjNamespace as ObjNamespace,
    HelperValue as HelperValue,
    helper_namespace_for as helper_namespace_for,
    wrap_helper_result as wrap_helper_result,
    hr as hr,
    get_path as get_path,
    get_path_part as get_path_part,
    select_fields as select_fields,
    reject_fields as reject_fields,
    matches_filter as matches_filter,
    AttrDict as AttrDict,
    write_text_file as write_text_file,
    write_json_file as write_json_file,
    write_json_lines_file as write_json_lines_file,
    write_delimited_file as write_delimited_file,
    serialize_delimited_rows as serialize_delimited_rows,
    write_delimited_rows as write_delimited_rows,
    ordered_union_keys as ordered_union_keys,
    open_data_file as open_data_file,
    detect_format as detect_format,
    read_delimited_file as read_delimited_file,
    parse_or_serialize_delimited as parse_or_serialize_delimited,
    read_toml_file as read_toml_file,
)
from .session_paths import (
    approve_fs_write as approve_fs_write,
    resolve_session_path as resolve_session_path,
    session_local_os_cwd as session_local_os_cwd,
    format_path as format_path,
)
from .file_patch import (
    FilePatch as FilePatch,
    PatchHunk as PatchHunk,
    parse_patch_input as parse_patch_input,
    parse_file_patches as parse_file_patches,
    parse_diff_path as parse_diff_path,
    choose_patch_target as choose_patch_target,
    parse_hunks as parse_hunks,
    parse_hunk_header as parse_hunk_header,
    apply_hunks as apply_hunks,
    apply_hunk_lines as apply_hunk_lines,
    copy_expected_line as copy_expected_line,
    remove_expected_line as remove_expected_line,
    ensure_expected_line as ensure_expected_line,
    normalize_replace_options as normalize_replace_options,
    replace_text as replace_text,
    find_match_offsets as find_match_offsets,
    replace_occurrence as replace_occurrence,
)
from .http_client import (
    HttpNamespace as HttpNamespace,
    HttpClient as HttpClient,
    merge_http_options as merge_http_options,
    join_base_url as join_base_url,
    HttpRequestBuilder as HttpRequestBuilder,
    HttpResponse as HttpResponse,
    build_url_request as build_url_request,
    encode_request_body as encode_request_body,
    http_response_from as http_response_from,
)
from .search import (
    FdNamespace as FdNamespace,
    normalize_fd_options as normalize_fd_options,
    walk_fd_paths as walk_fd_paths,
    fd_path_matches as fd_path_matches,
    excluded_path as excluded_path,
    relative_depth as relative_depth,
    is_hidden_name as is_hidden_name,
    RgNamespace as RgNamespace,
    SearchResult as SearchResult,
    normalize_rg_options as normalize_rg_options,
    collect_rg_matches as collect_rg_matches,
    compile_rg_pattern as compile_rg_pattern,
    find_rg_submatches as find_rg_submatches,
    iter_rg_files as iter_rg_files,
    normalize_rg_paths as normalize_rg_paths,
    walk_search_files as walk_search_files,
    rg_glob_matches as rg_glob_matches,
    read_text_lines as read_text_lines,
    render_rg_stdout as render_rg_stdout,
    rg_json_event as rg_json_event,
)
from .tmux import (
    validate_tmux_session_name as validate_tmux_session_name,
    TmuxProcessHandle as TmuxProcessHandle,
    TmuxCommandCoordinator as TmuxCommandCoordinator,
    pane_exists as pane_exists,
    start_pane_capture as start_pane_capture,
    send_pane_command as send_pane_command,
    stop_process as stop_process,
    _tmux_coordinators as _tmux_coordinators,
    _tmux_coordinators_lock as _tmux_coordinators_lock,
    tmux_coordinator_for as tmux_coordinator_for,
    tmux_pane_pid as tmux_pane_pid,
    spawn_tmux_command as spawn_tmux_command,
    build_command_argv as build_command_argv,
    build_tmux_shell_command as build_tmux_shell_command,
    consume_tmux_capture as consume_tmux_capture,
    skip_to_capture_start as skip_to_capture_start,
    flush_tmux_capture as flush_tmux_capture,
    split_before_last_record_separator as split_before_last_record_separator,
    append_sanitized_tmux_output as append_sanitized_tmux_output,
    strip_terminal_controls as strip_terminal_controls,
    terminal_escape_end as terminal_escape_end,
    control_sequence_end as control_sequence_end,
    control_string_end as control_string_end,
)
from .commands import (
    validate_command_stream_name as validate_command_stream_name,
    select_command_output as select_command_output,
    CommandStream as CommandStream,
    CommandBuilder as CommandBuilder,
    ProcessHandle as ProcessHandle,
    normalize_env_updates as normalize_env_updates,
    required_commit_subject as required_commit_subject,
    commit_message as commit_message,
    append_commit_flags as append_commit_flags,
    normalize_paths as normalize_paths,
    append_options as append_options,
    gh_builder as gh_builder,
    ssh_base_args as ssh_base_args,
    CommandNamespace as CommandNamespace,
    ImmediateCommand as ImmediateCommand,
)
from .tools import (
    normalize_read_web_url as normalize_read_web_url,
    normalize_read_web_options as normalize_read_web_options,
    positive_integer_option as positive_integer_option,
    positive_number_option as positive_number_option,
    build_read_web_command as build_read_web_command,
    execute_read_web_command as execute_read_web_command,
    web_page_from_text as web_page_from_text,
    Tools as Tools,
    FileTools as FileTools,
    SqliteNamespace as SqliteNamespace,
    KubectlNamespace as KubectlNamespace,
    GitTools as GitTools,
    GithubTools as GithubTools,
    TmuxTools as TmuxTools,
    BrowserTools as BrowserTools,
    SshTools as SshTools,
    TempNamespace as TempNamespace,
    TmpFile as TmpFile,
    TmpDir as TmpDir,
)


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

