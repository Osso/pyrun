import ast
import io
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pyrun import command_io, pi_bridge, runtime
from pyrun.jsonl import EvaluationRequest, InvalidRequest, parse_request
from pyrun.path_search import optimize_guarded_loop


def capture_handle(marker: str = "m1") -> SimpleNamespace:
    """The tmux capture state that consume_tmux_capture/append_sanitized_tmux_output use."""
    return SimpleNamespace(
        marker=marker,
        _capture_finished=False,
        _capture_started=False,
        _capture_pending="",
        _sanitize_pending="",
        _clean_chunks=[],
    )


class TerminalSanitizingTests(unittest.TestCase):
    def test_strip_terminal_controls_removes_csi_osc_dcs_and_carriage_returns(self):
        cases = [
            ("a\x1b[31mred\x1b[0m\r\nb", "ared\nb"),
            ("x\x1b]0;title\x07y", "xy"),
            ("x\x1b]0;t\x1b\\y", "xy"),
            # DCS ignores BEL and ends only at ESC \.
            ("\x1bPq\x07z\x1b\\w", "w"),
            ("\x1b=z", "z"),
        ]
        for text, clean in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    runtime.strip_terminal_controls(text), (clean, len(text))
                )

    def test_strip_terminal_controls_stops_before_incomplete_sequences(self):
        self.assertEqual(runtime.strip_terminal_controls("ok\x1b[3"), ("ok", 2))
        self.assertEqual(runtime.strip_terminal_controls("ab\x1b"), ("ab", 2))
        self.assertEqual(runtime.strip_terminal_controls("t\x1b]0;open"), ("t", 1))

    def test_append_sanitized_output_joins_escape_split_across_chunks(self):
        handle = capture_handle()
        runtime.append_sanitized_tmux_output(handle, "ab\x1b[3", final=False)
        self.assertEqual(handle._sanitize_pending, "\x1b[3")
        runtime.append_sanitized_tmux_output(handle, "1mcd\r\n", final=False)
        self.assertEqual(handle._clean_chunks, ["ab", "cd\n"])
        self.assertEqual(handle._sanitize_pending, "")

    def test_append_sanitized_output_final_drops_incomplete_sequence(self):
        handle = capture_handle()
        runtime.append_sanitized_tmux_output(handle, "end\x1b]0;x", final=True)
        self.assertEqual(handle._clean_chunks, ["end"])
        self.assertEqual(handle._sanitize_pending, "")

    def test_append_sanitized_output_skips_empty_chunks(self):
        handle = capture_handle()
        runtime.append_sanitized_tmux_output(handle, "\x1b[0m\r", final=False)
        self.assertEqual(handle._clean_chunks, [])


class TmuxCaptureTests(unittest.TestCase):
    def test_consume_capture_streams_between_start_and_done_markers(self):
        handle = capture_handle()
        runtime.consume_tmux_capture(handle, "prompt$ \x1ePYRUN_START_m1\x1ehello\r\nwor")
        self.assertEqual(handle._clean_chunks, ["hello\nwor"])
        runtime.consume_tmux_capture(handle, "ld\x1ePYRUN_DO")
        self.assertEqual(handle._clean_chunks, ["hello\nwor", "ld"])
        self.assertEqual(handle._capture_pending, "\x1ePYRUN_DO")
        runtime.consume_tmux_capture(handle, "NE_m1:0\x1e")
        self.assertTrue(handle._capture_finished)
        self.assertEqual(handle._capture_pending, "")
        runtime.consume_tmux_capture(handle, "after done")
        self.assertEqual(handle._clean_chunks, ["hello\nwor", "ld"])

    def test_consume_capture_keeps_partial_start_marker(self):
        handle = capture_handle()
        start = "\x1ePYRUN_START_m1\x1e"
        runtime.consume_tmux_capture(handle, "x" * 40 + start[:5])
        self.assertFalse(handle._capture_started)
        self.assertEqual(handle._capture_pending, ("x" * 40 + start[:5])[-len(start) :])
        runtime.consume_tmux_capture(handle, start[5:] + "out")
        self.assertTrue(handle._capture_started)
        self.assertEqual(handle._clean_chunks, ["out"])

    def test_consume_capture_final_flushes_pending_without_done_marker(self):
        handle = capture_handle()
        runtime.consume_tmux_capture(handle, "\x1ePYRUN_START_m1\x1etail\x1ePYRUN_D")
        self.assertEqual(handle._clean_chunks, ["tail"])
        runtime.consume_tmux_capture(handle, "", final=True)
        self.assertEqual(handle._clean_chunks, ["tail", "\x1ePYRUN_D"])
        self.assertFalse(handle._capture_finished)

    def test_split_before_marker_start(self):
        self.assertEqual(
            runtime.split_before_marker_start("ab\x1ecd\x1ePYR", "\x1ePYRUN_DONE_1:"),
            ("ab\x1ecd", "\x1ePYR"),
        )
        self.assertEqual(
            runtime.split_before_marker_start("ab\x1eef", "\x1ePYRUN_DONE_1:"),
            ("ab\x1eef", ""),
        )


class FailingOutput:
    def __init__(self) -> None:
        self.writes = 0

    def write(self, chunk: bytes) -> None:
        self.writes += 1
        raise OSError("disk full")

    def flush(self) -> None:
        raise AssertionError("flush after failed write")


class StreamPumpTests(unittest.TestCase):
    def pump(self, data: bytes, output, read_bytes: int = 4) -> tuple[runtime.StreamCapture, list]:
        read_fd, write_fd = os.pipe()
        os.write(write_fd, data)
        os.close(write_fd)
        sink = runtime.StreamCapture("stdout")
        errors: list[OSError] = []
        with mock.patch.object(command_io, "PIPE_READ_BYTES", read_bytes):
            runtime.pump_command_stream(os.fdopen(read_fd, "rb"), sink, output, errors)
        return sink, errors

    def test_pump_keeps_read_chunk_boundaries_and_translates_newlines(self):
        output = io.BytesIO()
        sink, errors = self.pump(b"abc\r\nxy\r", output)
        self.assertEqual(sink.head, ["abc", "\nxy", "\n"])
        self.assertEqual(sink.text(), "abc\nxy\n")
        self.assertEqual(output.getvalue(), b"abc\r\nxy\r")
        self.assertEqual(errors, [])

    def test_pump_stops_writing_output_after_first_failure(self):
        output = FailingOutput()
        sink, errors = self.pump(b"one\ntwo\nthree\n", output)
        self.assertEqual(sink.text(), "one\ntwo\nthree\n")
        self.assertEqual(output.writes, 1)
        self.assertEqual([str(error) for error in errors], ["disk full"])

    def test_pump_ignores_missing_stream(self):
        sink = runtime.StreamCapture("stderr")
        runtime.pump_command_stream(None, sink, None, [])
        self.assertEqual(sink.text(), "")


class RecordingPipe:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        if self.error is not None:
            raise self.error
        self.data += data

    def close(self) -> None:
        self.closed = True


class FeedStdinTests(unittest.TestCase):
    def test_feed_writes_encoded_input_and_closes(self):
        pipe = RecordingPipe()
        errors: list[Exception] = []
        runtime.feed_command_stdin(pipe, "a\nb\n", errors)
        self.assertEqual(pipe.data, b"a\nb\n")
        self.assertTrue(pipe.closed)
        self.assertEqual(errors, [])

    def test_feed_ignores_broken_pipe(self):
        pipe = RecordingPipe(BrokenPipeError())
        errors: list[Exception] = []
        runtime.feed_command_stdin(pipe, "unread", errors)
        self.assertTrue(pipe.closed)
        self.assertEqual(errors, [])

    def test_feed_records_other_write_errors(self):
        failure = ValueError("closed file")
        pipe = RecordingPipe(failure)
        errors: list[Exception] = []
        runtime.feed_command_stdin(pipe, "x", errors)
        self.assertTrue(pipe.closed)
        self.assertEqual(errors, [failure])


class CommandStreamIOTests(unittest.TestCase):
    def test_output_file_parent_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "out.txt"
            streams = runtime.CommandStreamIO(path, merge_stderr=False)
            self.assertEqual(streams.close(None), None)
            self.assertTrue(path.is_file())

    def test_close_reports_first_output_error_before_capture_errors(self):
        streams = runtime.CommandStreamIO(None, merge_stderr=False)
        first = OSError("output write")
        streams.output_errors.append(first)
        streams.stdout.error = OSError("stdout spill")
        self.assertIs(streams.close(None), first)

    def test_close_reports_capture_error_when_no_exception_is_pending(self):
        streams = runtime.CommandStreamIO(None, merge_stderr=False)
        spill_error = OSError("stderr spill")
        streams.stderr.error = spill_error
        self.assertIs(streams.close(None), spill_error)

    def test_close_ignores_capture_error_while_exception_is_pending(self):
        streams = runtime.CommandStreamIO(None, merge_stderr=False)
        streams.stdout.error = OSError("stdout spill")
        self.assertIsNone(streams.close(RuntimeError("timeout")))

    def test_merged_stderr_text_is_empty(self):
        streams = runtime.CommandStreamIO(None, merge_stderr=True)
        streams.stderr.add("ignored")
        self.assertEqual(streams.stderr_text(), "")
        streams.close(None)

    def test_join_io_threads_raises_timeout_when_pipe_stays_open(self):
        release = threading.Event()
        thread = runtime.start_daemon_thread(release.wait)
        try:
            with self.assertRaises(subprocess.TimeoutExpired) as raised:
                runtime.join_io_threads_before_deadline(
                    [thread], time.monotonic() + 0.05, ["sleep", "9"], 0.05
                )
        finally:
            release.set()
            thread.join()
        self.assertEqual(raised.exception.cmd, ["sleep", "9"])
        self.assertEqual(raised.exception.timeout, 0.05)


class JsonValueTests(unittest.TestCase):
    def test_runtime_objects_and_containers_serialize(self):
        handle = runtime.TmuxProcessHandle(
            id=7,
            pid=42,
            program="echo",
            args=("hi",),
            session_name="work",
            token="pyrun-x",
            marker="x",
            capture_path=Path("/tmp/x.log"),
            coordinator=None,
        )
        result = runtime.CommandResult("out", "err", 3)
        value = {
            1: handle,
            "result": result,
            "bytes": b"\x00\xff",
            "tuple": (runtime.hr([1, 2]), float("nan")),
            "set": {5},
        }
        self.assertEqual(
            runtime.to_json_value(value),
            {
                "1": {"id": 7, "pid": 42, "program": "echo", "args": ["hi"], "tmux": "work"},
                "result": {
                    "stdout": "out",
                    "stderr": "err",
                    "exit_code": 3,
                    "upstream_results": [],
                },
                "bytes": [0, 255],
                "tuple": [[1, 2], "nan"],
                "set": "{5}",
            },
        )


class StreamingConsoleHistoryTests(unittest.TestCase):
    def test_consoles_share_order_and_keep_bounded_history(self):
        history: list[str] = []
        events: list[tuple[str, str]] = []
        stdout, stderr = runtime.build_streaming_consoles(
            history, lambda stream, text: events.append((stream, text))
        )
        with mock.patch.object(pi_bridge, "CONSOLE_LINE_LIMIT", 2):
            stdout.write("one\n")
            stderr.write("two\n")
            stdout.write("three\n")
        self.assertEqual(
            events, [("stdout", "one\n"), ("stderr", "two\n"), ("stdout", "three\n")]
        )
        self.assertEqual(history, ["two", "three"])


class ParseRequestTests(unittest.TestCase):
    def test_valid_request_uses_defaults(self):
        self.assertEqual(
            parse_request('{"code":"1 + 2","pi":{"a":1}}'),
            EvaluationRequest(
                code="1 + 2",
                session_id="default",
                pi={"a": 1},
                pi_bridge=False,
                stream_console=False,
            ),
        )

    def test_invalid_fields_report_first_failure_in_protocol_order(self):
        cases = [
            ("[1]", "", "request must be an object"),
            ('{"code": 3}', "", "code must be a string"),
            ('{"code":"x","session_id":5,"pi_bridge":"y"}', "x", "session_id must be a string"),
            ('{"code":"x","pi_bridge":"y","stream_console":1}', "x", "pi_bridge must be a boolean"),
            ('{"code":"x","stream_console":1}', "x", "stream_console must be a boolean"),
        ]
        for line, executed, message in cases:
            with self.subTest(line=line):
                with self.assertRaises(InvalidRequest) as raised:
                    parse_request(line)
                self.assertEqual(raised.exception.executed, executed)
                self.assertEqual(raised.exception.message, message)


GUARDED_LOOP = """
for entry in base.rglob("*"):
    if entry.is_dir() and entry.name in {"node_modules", ".git"}:
        continue
    if entry.name.lower() in {"readme.md"}:
        pass
"""


class GuardedLoopTests(unittest.TestCase):
    def rewrite(self, source: str, base: str = "base") -> str:
        loop = ast.parse(source).body[0]
        optimize_guarded_loop(loop, base)
        return ast.unparse(loop)

    def test_matching_loop_reads_basename_from_cached_path_string(self):
        rewritten = self.rewrite(GUARDED_LOOP)
        self.assertIn(
            "entry.__str__().rpartition('/')[2] in {'node_modules', '.git'}", rewritten
        )
        self.assertIn("entry.__str__().rpartition('/')[2].lower() in {'readme.md'}", rewritten)

    def test_loops_that_do_not_match_are_unchanged(self):
        unchanged = [
            (GUARDED_LOOP, "other_root"),
            (GUARDED_LOOP.replace("entry.is_dir()", "other.is_dir()"), "base"),
            (GUARDED_LOOP.replace('rglob("*")', 'rglob("*.py")'), "base"),
        ]
        for source, base in unchanged:
            with self.subTest(base=base, source=source):
                self.assertEqual(self.rewrite(source, base), ast.unparse(ast.parse(source).body[0]))


if __name__ == "__main__":
    unittest.main()
