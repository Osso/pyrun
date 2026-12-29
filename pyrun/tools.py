"""The tools, sqlite, kubectl and tmp namespaces."""

from __future__ import annotations

import base64
import json
import math
import os
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .command_io import CommandResult
from .commands import (
    COMMIT_OPTIONS,
    CommandBuilder,
    append_commit_flags,
    append_options,
    commit_message,
    gh_builder,
    normalize_paths,
    required_commit_subject,
    ssh_base_args,
)
from .data_helpers import AttrDict, serialize_delimited_rows, write_text_file
from .file_patch import (
    apply_hunks,
    normalize_replace_options,
    parse_patch_input,
    replace_text,
)
from .options import reject_unknown_options
from .session_paths import approve_fs_write, resolve_session_path

if TYPE_CHECKING:
    from .file_patch import FilePatch
    from .runtime import Session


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

    reject_unknown_options("tools.read_web", options, ("width", "timeout", "max_chars"))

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
            file_targets=command.file_targets,
            file_command=command.file_command,
        )

    def powershell(
        self, script: str, options: dict[str, Any] | None = None
    ) -> CommandBuilder:
        options = options or {}
        reject_unknown_options("tools.powershell", options, ("executable",))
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
        if patch.is_new and target.exists():
            raise ValueError(f"patch creates {target}, but it already exists")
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
        import sqlite3

        reject_unknown_options("sqlite.query", options, ("json",))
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
        reject_unknown_options(
            "kubectl.get",
            options,
            ("name", "namespace", "all_namespaces", "selector", "output"),
        )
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
        reject_unknown_options("tools.git.status", options, ("cwd", "repo"))
        return self._git_builder(options or {})("status", "--short", "--branch").text()

    def build_commit(self, options: dict[str, Any]) -> CommandBuilder:
        reject_unknown_options("tools.git.commit", options, COMMIT_OPTIONS)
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

    def open(self, name: str) -> CommandBuilder:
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
        reject_unknown_options(
            "tools.ssh", options, ("host", "user", "port", "password", "password_mode")
        )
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
        password_env = {}
        if (
            self._options.get("password")
            and self._options.get("password_mode", "plain") == "plain"
        ):
            program = "sshpass"
            # Not `-p`: other users can read the arguments of a process.
            args = ["-e", "ssh", *args]
            password_env = {"SSHPASS": str(self._options["password"])}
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
                file_targets=source.file_targets,
                file_command=source.file_command,
            )
        return builder.env(password_env)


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

