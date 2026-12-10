from __future__ import annotations

import ast
import base64
import builtins
import contextlib
import glob as glob_module
import io
import itertools
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import urllib.error
import urllib.parse
import urllib.request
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

