"""The cli/run command builders, process handles, and git/gh/ssh argument helpers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import command_io
from .command_io import (
    SPILL_DIR,
    CommandResult,
    CommandStreamIO,
    _process_ids,
    kill_command_process_group,
    start_command_process,
)
from .data_helpers import serialize_delimited_rows, write_text_file
from .options import reject_unknown_options
from .tmux import spawn_tmux_command, validate_tmux_session_name

if TYPE_CHECKING:
    from .runtime import Session
    from .tmux import TmuxProcessHandle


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
    stdin: str | bytes | None = None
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
        self,
        name_or_values: str | dict[Any, Any] | None = None,
        value: object | None = None,
        /,
        **values: object,
    ) -> CommandBuilder:
        updates = normalize_env_updates(name_or_values, value, values)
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
            return self._copy(stdin=source, stdin_source=None)
        return self.stdin_text(str(source))

    def stdin_file(self, path: str | os.PathLike[str]) -> CommandBuilder:
        return self.stdin_from(self._resolve(path).read_bytes())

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
        streams = CommandStreamIO(self.output_path, merge_stderr=False)
        try:
            process = self._start_process(stdin, merge_stderr=False)
        except BaseException as exc:
            streams.close(exc)
            raise
        streams.start(process, stdin)
        return ProcessHandle(
            id=next(_process_ids),
            pid=process.pid,
            program=self.program,
            args=self.args,
            process=process,
            streams=streams,
            upstream_results=upstream_results,
            timeout_seconds=self.timeout_seconds,
        )

    def _start_process(
        self, stdin: str | bytes | None, merge_stderr: bool
    ) -> subprocess.Popen[bytes]:
        return start_command_process(
            [self.program, *self.args],
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            cwd=self.working_dir or self.session.cwd,
            env=self._subprocess_env(),
            shell=False,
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

    def _run_for_stdout_bytes(self) -> tuple[bytes, CommandResult]:
        """The captured text replaces invalid bytes; only the output file has them unchanged."""
        if self.output_path is not None:
            result = self._capture_run()
            return self.output_path.read_bytes(), result
        with tempfile.NamedTemporaryFile(prefix="pyrun-pipe-", dir=SPILL_DIR) as raw:
            result = self._copy(output_path=Path(raw.name))._capture_run()
            return raw.read(), result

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
        self, stdin: str | bytes | None, merge_stderr: bool, timeout: float | None = None
    ) -> tuple[subprocess.CompletedProcess[str], OSError | None]:
        streams = CommandStreamIO(self.output_path, merge_stderr)
        try:
            process = self._start_process(stdin, merge_stderr)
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
        self, stdin: str | bytes | None, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        completed, output_error = self._run_streaming(
            stdin, merge_stderr=False, timeout=timeout
        )
        if self.output_path is None:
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

    def _resolve_stdin(self) -> tuple[str | bytes | None, tuple[CommandResult, ...]]:
        if isinstance(self.stdin_source, CommandStream):
            builder = self.stdin_source.builder
            if self.stdin_source.stream == "stderr":
                upstream = builder._capture_run()
                # A longer text than the limit is the head with a notice.
                if len(upstream.stderr) > command_io.CAPTURE_LIMIT_CHARS:
                    raise ValueError(
                        "stderr is too long to pipe; merge it into stdout with "
                        "sh -c '... 2>&1' and pipe that"
                    )
                return upstream.stderr, (upstream,)
            stdout, upstream = builder._run_for_stdout_bytes()
            return stdout, (upstream,)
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
    process: subprocess.Popen[bytes]
    streams: CommandStreamIO
    upstream_results: tuple[CommandResult, ...] = ()
    timeout_seconds: float | None = None
    _result: CommandResult | None = None
    _failure: Exception | None = None

    def wait(self, timeout: float | None = None) -> CommandResult:
        if self._failure is not None:
            raise self._failure
        if self._result is None:
            try:
                self._result = self._wait_once(timeout)
            except Exception as error:
                self._failure = error
                raise
        return self._result

    def _wait_once(self, timeout: float | None) -> CommandResult:
        effective_timeout = self.timeout_seconds if timeout is None else timeout
        deadline = (
            None if effective_timeout is None else time.monotonic() + effective_timeout
        )
        try:
            self.streams.wait(
                self.process, [self.program, *self.args], effective_timeout, deadline
            )
        finally:
            result = CommandResult(
                stdout=self.streams.stdout.text(),
                stderr=self.streams.stderr_text(),
                exit_code=self.process.returncode,
                upstream_results=self.upstream_results,
            )
            output_error = self.streams.close(sys.exception())
        if self.streams.input_errors:
            raise self.streams.input_errors[0]
        if output_error is not None:
            raise output_error
        return result

    def kill(self) -> bool:
        return kill_command_process_group(self.process)

    def text(self, timeout: float | None = None) -> str:
        return self.wait(timeout).text()

    def lines(self, timeout: float | None = None) -> list[str]:
        return self.wait(timeout).lines()

    def json(self, timeout: float | None = None) -> Any:
        return self.wait(timeout).json()


def normalize_env_updates(
    name_or_values: str | dict[Any, Any] | None,
    value: object | None,
    values: dict[str, object],
) -> dict[str, str]:
    updates = {str(key): str(item) for key, item in values.items()}
    if name_or_values is None:
        if not updates:
            raise ValueError("env requires a name and value, a dict, or keywords")
        return updates
    if isinstance(name_or_values, dict):
        return {str(key): str(item) for key, item in name_or_values.items()} | updates
    if value is None:
        raise ValueError("env requires a value when name is provided")
    return {str(name_or_values): str(value)} | updates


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


COMMIT_FLAGS = {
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
COMMIT_OPTIONS = (
    "subject",
    "message",
    "body",
    "body_lines",
    "bodyLines",
    "paths",
    "files",
    "path",
    "file",
    "cwd",
    "repo",
    *COMMIT_FLAGS,
)


def append_commit_flags(
    builder: CommandBuilder, options: dict[str, Any]
) -> CommandBuilder:
    for key, flag in COMMIT_FLAGS.items():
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
    args = []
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


class ImmediateCommand:
    def __init__(self, command: CommandBuilder) -> None:
        self._command = command

    def __call__(self, *args: object) -> int:
        command = self._command(*args)
        result = command.run()
        assert isinstance(result, int)
        return result

