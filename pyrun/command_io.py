"""Subprocess pipe pumping, stream capture with spill-to-file, and command results."""

from __future__ import annotations

import codecs
import contextlib
import fcntl
import io
import itertools
import json
import locale
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .approval import is_approval_pending


def command_process_options() -> dict[str, Any]:
    if os.name == "posix":
        return {"start_new_session": True}
    creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return {"creationflags": creation_flags} if creation_flags else {}


_started_commands: weakref.WeakSet[subprocess.Popen[Any]] = weakref.WeakSet()


def start_command_process(args: list[str], **options: Any) -> subprocess.Popen[Any]:
    process = subprocess.Popen(args, **command_process_options(), **options)
    _started_commands.add(process)
    return process


def stop_commands_on_sigterm() -> None:
    """Commands run in their own sessions, so a signal to the runner's group misses them."""

    def stop(signum: int, _frame: Any) -> None:
        for process in list(_started_commands):
            # A worker can hold a pipe after the leader ended; its group is still there.
            pipes = (process.stdout, process.stderr)
            if process.poll() is None or any(p and not p.closed for p in pipes):
                kill_command_process_group(process)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    signal.signal(signal.SIGTERM, stop)


def signal_command_group(pid: int, signum: int) -> bool:
    try:
        os.killpg(pid, signum)
        return True
    except ProcessLookupError:
        return False


def kill_command_process_group(process: subprocess.Popen[Any]) -> bool:
    if os.name == "posix":
        return signal_command_group(process.pid, signal.SIGKILL)

    try:
        process.kill()
        return True
    except ProcessLookupError:
        return False


def kill_command_groups_after_grace(processes: list[subprocess.Popen[bytes]]) -> None:
    """Reap leaders and give all terminated groups the same grace period."""
    deadline = time.monotonic() + 0.5
    while processes:
        for process in processes:
            process.poll()
        processes = [p for p in processes if signal_command_group(p.pid, 0)]
        delay = min(0.005, deadline - time.monotonic())
        if not processes or delay <= 0:
            break
        time.sleep(delay)
    for process in processes:
        kill_command_process_group(process)
    for process in processes:
        process.wait()


TEXT_ENCODING = "utf-8" if sys.flags.utf8_mode else locale.getencoding()
PIPE_READ_BYTES = 64 * 1024
# In-memory limit per captured command stream. Beyond it the whole stream goes
# to a file in /var/tmp; /tmp can be RAM-backed tmpfs.
CAPTURE_LIMIT_CHARS = 64 * 1024 * 1024
# Spill file limit per stream. Unbounded searches (rg over ~/.worktrees) wrote
# 15-34 GiB spills that filled the disk; later output is drained, not kept.
SPILL_LIMIT_CHARS = 1024 * 1024 * 1024
SPILL_DIR = Path("/var/tmp")
SPILL_RETENTION_SECONDS = 3600
# Limit for all finished spill files together; the oldest go first.
SPILL_TOTAL_BYTES = 2 * 1024 * 1024 * 1024

_evaluation_spills: list[Path] = []


def remove_unseen_spills(shown: str) -> None:
    """At the end of an evaluation, keep only the spill files whose path the caller was shown."""
    for path in _evaluation_spills:
        if str(path) not in shown:
            path.unlink(missing_ok=True)
    _evaluation_spills.clear()


def prune_stale_spills(directory: Path, now: float) -> None:
    cutoff = now - SPILL_RETENTION_SECONDS
    uid = os.getuid()
    finished: list[tuple[float, int, Path]] = []
    for pattern in ("pyrun-stdout-*.log", "pyrun-stderr-*.log"):
        for path in directory.glob(pattern):
            try:
                stat = path.stat()
                if stat.st_uid != uid:
                    continue
                with path.open("a+") as candidate:
                    try:
                        fcntl.flock(candidate.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    if stat.st_mtime < cutoff:
                        path.unlink()
                    else:
                        finished.append((stat.st_mtime, stat.st_size, path))
            except OSError:
                continue
    total = sum(size for _, size, _ in finished)
    for _, size, path in sorted(finished):
        if total <= SPILL_TOTAL_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size


class StreamCapture:
    """Keep a command stream in memory up to CAPTURE_LIMIT_CHARS, then spill it whole to a file."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.head: list[str] = []
        self.size = 0
        self.spill_path: Path | None = None
        self.spill_file: io.TextIOWrapper | None = None
        self.spilled = 0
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
                _evaluation_spills.append(self.spill_path)
                chunk = "".join(self.head) + chunk
                self.head = [chunk[:CAPTURE_LIMIT_CHARS]]
            assert self.spill_file is not None
            chunk = chunk[: SPILL_LIMIT_CHARS - self.spilled]
            if chunk:
                self.spill_file.write(chunk)
                self.spill_file.flush()
                self.spilled += len(chunk)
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
        if self.spilled < self.size:
            saved = f"first {self.spilled} characters of {self.name}"
        else:
            saved = f"full {self.name}"
        return (
            f"{head}\n[pyrun: {self.name} truncated to {CAPTURE_LIMIT_CHARS} of {self.size} "
            f"characters; {saved}: {self.spill_path}]\n"
        )


def open_command_output_file(path: Path | None) -> io.BufferedWriter | None:
    if path is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("wb")


def remaining_seconds(deadline: float | None) -> float | None:
    return None if deadline is None else max(0, deadline - time.monotonic())


def start_daemon_thread(target: Any, args: tuple[Any, ...] = ()) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def feed_command_stdin(
    pipe: io.BufferedWriter, stdin: str | bytes, input_errors: list[Exception]
) -> None:
    try:
        try:
            pipe.write(
                stdin if isinstance(stdin, bytes) else stdin.encode(TEXT_ENCODING)
            )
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
    output: io.BufferedWriter | None,
    output_errors: list[OSError],
) -> None:
    if stream is None:
        return
    # Only the text view decodes and normalizes newlines.
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder(TEXT_ENCODING)(errors="replace"), translate=True
    )
    try:
        while True:
            data = os.read(stream.fileno(), PIPE_READ_BYTES)
            if data:
                output = copy_chunk_to_output(data, output, output_errors)
            chunk = decoder.decode(data, final=not data)
            if chunk:
                sink.add(chunk)
            if not data:
                break
    finally:
        stream.close()


def copy_chunk_to_output(
    chunk: bytes, output: io.BufferedWriter | None, output_errors: list[OSError]
) -> io.BufferedWriter | None:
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


# A process that left the group keeps its pipes open after the group is killed.
KILLED_PIPE_GRACE_SECONDS = 1.0
APPROVAL_POLL_SECONDS = 1.0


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

    def start(self, process: subprocess.Popen[bytes], stdin: str | bytes | None) -> None:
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
            returncode = self._wait_before_deadline(process, command, timeout, deadline)
        except BaseException as exc:
            kill_command_process_group(process)
            process.wait()
            for thread in self.threads:
                thread.join(timeout=KILLED_PIPE_GRACE_SECONDS)
            if isinstance(exc, subprocess.TimeoutExpired):
                raise subprocess.TimeoutExpired(
                    command,
                    timeout,
                    output=self.stdout.text(),
                    stderr=self.stderr_text(),
                ) from exc
            raise
        return returncode

    def _wait_before_deadline(
        self,
        process: subprocess.Popen[bytes],
        command: list[str],
        timeout: float | None,
        deadline: float | None,
    ) -> int:
        """The wait for an approval does not count; after it the command gets the full limit again."""
        while True:
            try:
                returncode = process.wait(timeout=remaining_seconds(deadline))
                join_io_threads_before_deadline(self.threads, deadline, command, timeout)
                return returncode
            except subprocess.TimeoutExpired:
                if timeout is None or not is_approval_pending(process.pid):
                    raise
            while process.poll() is None and is_approval_pending(process.pid):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=APPROVAL_POLL_SECONDS)
            deadline = time.monotonic() + timeout

    def read_redirected_stdout(self, path: Path | None) -> None:
        if path is not None and stat.S_ISREG(path.stat().st_mode):
            with path.open("rb") as stream:
                pump_command_stream(stream, self.stdout, None, self.output_errors)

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


_process_ids = itertools.count(1)

