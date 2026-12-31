import ctypes
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from pyrun import command_io
from pyrun.jsonl import handle_line, main, run_jsonl
from pyrun.runtime import SessionStore, StreamingConsole
from tests.process_helpers import is_running, wait_until


class InteractiveInput(io.StringIO):
    def isatty(self):
        return True


class JsonlProtocolTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()

    def test_runner_start_prunes_stale_spills_without_a_new_spill(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_time = time.time() - 2 * 3600
            stale = tmp_path / "pyrun-stdout-stale.log"
            stale.write_text("stale\n")
            os.utime(stale, (old_time, old_time))
            fresh = tmp_path / "pyrun-stderr-fresh.log"
            fresh.write_text("fresh\n")
            stdout = io.StringIO()

            with mock.patch.object(command_io, "SPILL_DIR", tmp_path):
                exit_code = run_jsonl(io.StringIO('{"code":"print(1)"}\n'), stdout, io.StringIO())

            self.assertEqual(exit_code, 0)
            self.assertFalse(stale.exists())
            self.assertTrue(fresh.exists())
            self.assertEqual(json.loads(stdout.getvalue())["type"], "completed")

    def handle(self, line):
        return handle_line(self.store, line, 7)

    def test_help_prints_usage_without_reading_stdin(self):
        stdin = InteractiveInput('{"code":"raise RuntimeError()"}\n')
        stdout = io.StringIO()
        stderr = io.StringIO()

        exit_code = main(["--help"], stdin=stdin, stdout=stdout, stderr=stderr)

        self.assertEqual(exit_code, 0)
        self.assertIn("usage: pyrun-jsonl", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(stdin.tell(), 0)

    def test_interactive_invocation_prints_usage_and_exits(self):
        stdin = InteractiveInput()
        stdout = io.StringIO()
        stderr = io.StringIO()

        exit_code = main([], stdin=stdin, stdout=stdout, stderr=stderr)

        self.assertEqual(exit_code, 0)
        self.assertIn("usage: pyrun-jsonl", stderr.getvalue())
        self.assertIn("expects JSONL on standard input", stderr.getvalue())

    def test_invalid_json_reports_line_number(self):
        response = self.handle("not-json")

        self.assertEqual(response["type"], "error")
        self.assertEqual(response["executed"], "")
        self.assertIn("line 7: invalid JSON", response["error"])

    def test_non_object_request_is_rejected(self):
        response = self.handle(json.dumps([{"code": "1"}]))

        self.assertEqual(response["type"], "error")
        self.assertIn("request must be an object", response["error"])

    def test_missing_or_non_string_code_is_rejected(self):
        missing = self.handle(json.dumps({"session_id": "s"}))
        wrong_type = self.handle(json.dumps({"code": 1}))

        self.assertIn("code must be a string", missing["error"])
        self.assertIn("code must be a string", wrong_type["error"])

    def test_non_string_session_id_is_rejected(self):
        response = self.handle(json.dumps({"session_id": 1, "code": "1 + 1"}))

        self.assertEqual(response["executed"], "1 + 1")
        self.assertIn("session_id must be a string", response["error"])

    def test_helper_outputs_are_json_serializable(self):
        result = self.handle(
            json.dumps(
                {
                    "code": """
[
    cli.python3('-c', 'print(123)'),
    cli.python3('-c', 'print(123)').stdout_stream(),
    run.python3('-c', 'print(123)'),
    http.get('http://example.invalid'),
    {'wrapped': hr({'a': 1}).select('a')},
]
"""
                }
            )
        )

        self.assertEqual(result["type"], "completed")
        json.dumps(result)
        builder, stream, command_result, http_builder, wrapped = result["value"]
        self.assertEqual(builder["program"], "python3")
        self.assertEqual(stream["stream"], "stdout")
        self.assertEqual(command_result, 0)
        self.assertEqual(http_builder["url"], "http://example.invalid")
        self.assertEqual(wrapped, {"wrapped": {"a": 1}})

    def test_json_is_preloaded_for_each_evaluation(self):
        requests = [
            ("shared", "json.dumps({'ok': True})", '{"ok": true}'),
            ("shared", "json.loads('{\"count\": 3}')", {"count": 3}),
            ("other", "json.loads('[1, 2]')", [1, 2]),
        ]
        for session_id, code, expected in requests:
            with self.subTest(session_id=session_id, code=code):
                result = self.handle(
                    json.dumps({"session_id": session_id, "code": code})
                )
                self.assertEqual(result["type"], "completed")
                self.assertEqual(result["value"], expected)

    def test_common_stdlib_names_are_preloaded(self):
        code = (
            "[Path('a', 'b').name, os.sep, re.sub('x', 'y', 'axa'), "
            "sys.maxsize > 0, time.time() > 0, "
            "collections.Counter('aab')['a']]"
        )
        result = self.handle(json.dumps({"code": code}))

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], ["b", "/", "aya", True, True, 2])

    def test_datetime_classes_are_preloaded_and_importable(self):
        code = "(datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(days=1)).isoformat()"
        for imports in (
            "",
            "from datetime import datetime, timedelta, timezone\n",
            "import datetime\nfrom datetime import timedelta, timezone\n",
        ):
            script = imports + (
                code.replace("datetime(", "datetime.datetime(")
                if imports.startswith("import")
                else code
            )
            result = self.handle(json.dumps({"code": script}))
            self.assertEqual(result["type"], "completed", result)
            self.assertEqual(result["value"], "2025-01-02T00:00:00+00:00")

    def test_subn_counts_template_and_callable_replacements(self):
        code = r"""from re import subn
[re.subn(r'(a)', r'<\1>', 'AaA', count=2, flags=re.I),
 subn('a$', lambda m: m[0].upper(), 'a\n'),
 re.subn('x*', '-', 'ab'), re.subn('a', 'b', 'aaa', count=-1),
 re.subn('z', 'b', 'aaa'), [list(re.subn(rb'(a)', rb'\1b', b'aa')[0]), re.subn(b'a', b'ab', b'aa')[1]]]"""
        result = self.handle(json.dumps({"code": code}))
        self.assertEqual(result["type"], "completed", result)
        self.assertEqual(
            result["value"],
            [
                ["<A><a>A", 2],
                ["A\n", 1],
                ["-a-b-", 3],
                ["aaa", 0],
                ["aaa", 0],
                [[97, 98, 97, 98], 2],
            ],
        )

    def test_modules_that_agents_use_without_an_import_are_preloaded(self):
        code = (
            "[glob.glob('/et[c]'), hashlib.sha256(b'').hexdigest()[:4], "
            "shutil.which('no-such-program'), struct.pack('>H', 258).hex(), "
            "difflib.get_close_matches('ab', ['abc'])]"
        )
        for source in (code, "import glob, struct\n" + code):
            result = self.handle(json.dumps({"code": source}))
            self.assertEqual(result["type"], "completed")
            self.assertEqual(
                result["value"], [["/etc"], "e3b0", None, "0102", ["abc"]]
            )

    def test_yaml_is_available_to_evaluations(self):
        result = self.handle(
            json.dumps({"code": "import yaml\nyaml.safe_load('enabled: true')"})
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], {"enabled": True})

    def test_jsonl_store_defaults_to_auto_approve_for_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp, "note.txt")
            result = self.handle(
                json.dumps({"code": f"fs.write({str(target)!r}, 'hello')"})
            )

            self.assertEqual(result["type"], "completed")
            self.assertEqual(target.read_text(), "hello")

    def test_pi_footer_snapshot_uses_provided_snapshot(self):
        result = self.handle(
            json.dumps(
                {
                    "code": "pi.footer.snapshot()",
                    "pi": {"footer": {"cwd": "/repo", "model": "test/model"}},
                    "pi_bridge": True,
                }
            )
        )

        self.assertEqual(result["type"], "error")
        self.assertIn("pi_bridge requires a Pi request handler", result["error"])

        handled = []
        result = self.store.evaluate(
            "pi.footer.snapshot()",
            pi={"footer": {"cwd": "/repo", "model": "test/model"}},
            pi_bridge=True,
            pi_request_handler=lambda method, params: handled.append((method, params)),
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], {"cwd": "/repo", "model": "test/model"})
        self.assertEqual(handled, [])

    def test_non_finite_floats_serialize_as_valid_json(self):
        protocol = io.StringIO()
        code = "{'nan': float('nan'), 'values': [float('inf'), -float('inf'), 1.5]}"

        run_jsonl(
            io.StringIO(json.dumps({"code": code}) + "\n"), protocol, io.StringIO()
        )

        line = protocol.getvalue().strip()
        result = json.loads(
            line, parse_constant=lambda token: self.fail(f"invalid JSON token {token}")
        )
        self.assertEqual(
            result["value"], {"nan": "nan", "values": ["inf", "-inf", 1.5]}
        )

    def test_undefined_name_error_has_error_prefix_and_exception_type(self):
        result = self.handle(json.dumps({"code": "absent_name.value"}))

        self.assertEqual(result["type"], "error")
        self.assertEqual(result["error"], "Error: NameError: name 'absent_name' is not defined")

    def test_error_without_a_message_names_the_exception_type(self):
        result = self.handle(json.dumps({"code": "raise ValueError()"}))

        self.assertEqual(result["type"], "error")
        self.assertEqual(result["error"], "Error: ValueError")

    def test_complete_lines_stream_without_explicit_flush(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps({"code": "print('line')", "stream_console": True}),
            1,
            stdout=protocol,
        )

        self.assertEqual(
            json.loads(protocol.getvalue()),
            {"type": "console", "stream": "stdout", "text": "line\n"},
        )
        self.assertEqual(result["console"], ["line"])

    def test_write_streams_complete_lines_and_buffers_trailing_partial_text(self):
        events = []
        console = StreamingConsole(
            "stdout",
            lambda stream, text: events.append((stream, text)),
        )

        console.write("line 1\nline 2\npartial")

        self.assertEqual(events, [("stdout", "line 1\n"), ("stdout", "line 2\n")])

        console.flush()

        self.assertEqual(
            events,
            [("stdout", "line 1\n"), ("stdout", "line 2\n"), ("stdout", "partial")],
        )

    def test_final_history_preserves_non_newline_separators_inside_live_event(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps(
                {
                    "code": "import sys\nsys.stdout.write('left\\rright\\n')",
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        self.assertEqual(
            json.loads(protocol.getvalue()),
            {"type": "console", "stream": "stdout", "text": "left\rright\n"},
        )
        self.assertEqual(result["console"], ["left\rright"])

    def test_explicit_flush_streams_partial_text(self):
        protocol = io.StringIO()

        handle_line(
            self.store,
            json.dumps(
                {
                    "code": "import sys\nsys.stdout.write('partial')\nsys.stdout.flush()",
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        self.assertEqual(
            json.loads(protocol.getvalue()),
            {"type": "console", "stream": "stdout", "text": "partial"},
        )

    def test_evaluation_completion_streams_partial_final_line(self):
        protocol = io.StringIO()

        handle_line(
            self.store,
            json.dumps(
                {
                    "code": "import sys\nsys.stdout.write('partial final')",
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        self.assertEqual(
            json.loads(protocol.getvalue()),
            {"type": "console", "stream": "stdout", "text": "partial final"},
        )

    def test_stderr_and_stdout_console_events_preserve_order(self):
        protocol = io.StringIO()

        handle_line(
            self.store,
            json.dumps(
                {
                    "code": (
                        "import sys\n"
                        "print('out 1')\n"
                        "print('err 1', file=sys.stderr)\n"
                        "print('out 2')"
                    ),
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        messages = [json.loads(line) for line in protocol.getvalue().splitlines()]
        self.assertEqual(
            messages,
            [
                {"type": "console", "stream": "stdout", "text": "out 1\n"},
                {"type": "console", "stream": "stderr", "text": "err 1\n"},
                {"type": "console", "stream": "stdout", "text": "out 2\n"},
            ],
        )

    def test_completion_preserves_order_of_partial_stderr_and_stdout(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps(
                {
                    "code": (
                        "import sys\n"
                        "sys.stderr.write('err partial')\n"
                        "sys.stdout.write('out partial')"
                    ),
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        messages = [json.loads(line) for line in protocol.getvalue().splitlines()]
        self.assertEqual(
            messages,
            [
                {"type": "console", "stream": "stderr", "text": "err partial"},
                {"type": "console", "stream": "stdout", "text": "out partial"},
            ],
        )
        self.assertEqual(result["console"], ["err partial", "out partial"])

    def test_exception_preserves_partial_stderr_and_stdout_order(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps(
                {
                    "code": (
                        "import sys\n"
                        "sys.stderr.write('err partial')\n"
                        "sys.stdout.write('out partial')\n"
                        "raise RuntimeError('boom')"
                    ),
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        messages = [json.loads(line) for line in protocol.getvalue().splitlines()]
        self.assertEqual(
            messages,
            [
                {"type": "console", "stream": "stderr", "text": "err partial"},
                {"type": "console", "stream": "stdout", "text": "out partial"},
            ],
        )
        self.assertEqual(result["type"], "error")
        self.assertEqual(result["console"], ["err partial", "out partial"])

    def test_interleaved_partial_flush_exception_keeps_protocol_outside_console(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps(
                {
                    "code": (
                        "import sys\n"
                        "sys.stdout.write('out partial')\n"
                        "sys.stderr.write('err complete\\n')\n"
                        "sys.stdout.flush()\n"
                        "raise RuntimeError('boom')"
                    ),
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        messages = [json.loads(line) for line in protocol.getvalue().splitlines()]
        self.assertEqual(
            messages,
            [
                {"type": "console", "stream": "stderr", "text": "err complete\n"},
                {"type": "console", "stream": "stdout", "text": "out partial"},
            ],
        )
        self.assertEqual(result["type"], "error")
        self.assertEqual(result["console"], ["err complete", "out partial"])
        self.assertNotIn('"type": "console"', "\n".join(result["console"]))

    def test_exception_streams_partial_text_before_error_result(self):
        protocol = io.StringIO()

        result = handle_line(
            self.store,
            json.dumps(
                {
                    "code": "import sys\nsys.stderr.write('before error')\nraise RuntimeError('boom')",
                    "stream_console": True,
                }
            ),
            1,
            stdout=protocol,
        )

        self.assertEqual(
            json.loads(protocol.getvalue()),
            {"type": "console", "stream": "stderr", "text": "before error"},
        )
        self.assertEqual(result["type"], "error")
        self.assertEqual(result["console"], ["before error"])

    def test_print_sleep_print_streams_first_line_before_sleep_completes(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {
                        "code": "import time\nprint('start')\ntime.sleep(1)\nprint('end')",
                        "stream_console": True,
                    }
                )
                + "\n"
            )
            process.stdin.flush()
            started_at = time.monotonic()

            first = json.loads(process.stdout.readline())
            first_elapsed = time.monotonic() - started_at
            second = json.loads(process.stdout.readline())
            second_elapsed = time.monotonic() - started_at
            result = json.loads(process.stdout.readline())

            self.assertEqual(first, {"type": "console", "stream": "stdout", "text": "start\n"})
            self.assertGreater(second_elapsed - first_elapsed, 0.5)
            self.assertEqual(second, {"type": "console", "stream": "stdout", "text": "end\n"})
            self.assertEqual(result["type"], "completed")
            self.assertEqual(result["console"], ["start", "end"])
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_agent_selection_requests_roundtrip_through_jsonl_subprocess(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {
                        "code": "[pi.agents.current(), pi.agents.select('agent-1'), pi.messages.last()]",
                        "pi": {"footer": {"cwd": "/repo"}},
                        "pi_bridge": True,
                    }
                )
                + "\n"
            )
            process.stdin.flush()

            current_request = json.loads(process.stdout.readline())
            self.assertEqual(
                current_request,
                {
                    "type": "pi_request",
                    "id": 1,
                    "method": "agents.current",
                    "params": None,
                },
            )
            process.stdin.write(
                json.dumps({"id": 1, "result": {"id": "main", "displayName": "Main thread"}})
                + "\n"
            )
            process.stdin.flush()

            select_request = json.loads(process.stdout.readline())
            self.assertEqual(
                select_request,
                {
                    "type": "pi_request",
                    "id": 2,
                    "method": "agents.select",
                    "params": {"agentId": "agent-1"},
                },
            )
            process.stdin.write(
                json.dumps({"id": 2, "result": {"id": "agent-1", "displayName": "Scout"}}) + "\n"
            )
            process.stdin.flush()

            last_message_request = json.loads(process.stdout.readline())
            self.assertEqual(
                last_message_request,
                {
                    "type": "pi_request",
                    "id": 3,
                    "method": "messages.last",
                    "params": None,
                },
            )
            process.stdin.write(
                json.dumps(
                    {
                        "id": 3,
                        "result": {
                            "entryId": "entry-1",
                            "role": "assistant",
                            "text": "done",
                        }
                    }
                )
                + "\n"
            )
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "completed")
            self.assertEqual(
                result["value"],
                [
                    {"id": "main", "displayName": "Main thread"},
                    {"id": "agent-1", "displayName": "Scout"},
                    {"entryId": "entry-1", "role": "assistant", "text": "done"},
                ],
            )
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_agent_message_and_steer_roundtrip(self):
        cases = [
            (
                "pi.agents.send_message('agent-1', 'hello')",
                "agents.send_message",
                {"toAgentId": "agent-1", "body": "hello"},
            ),
            (
                "pi.agents.send_message('main', 'hello', to_session_id='s1', to_host='host', thread_id='t1', file_refs=[{'path': '/tmp/a', 'label': 'A'}])",
                "agents.send_message",
                {
                    "toAgentId": "main",
                    "body": "hello",
                    "toSessionId": "s1",
                    "toHost": "host",
                    "threadId": "t1",
                    "fileRefs": [{"path": "/tmp/a", "label": "A"}],
                },
            ),
            (
                "pi.messages.send({'toAgentId': 'main', 'body': 'hello'})",
                "messages.send",
                {"toAgentId": "main", "body": "hello"},
            ),
            (
                "pi.sessions.resume({'id': 's1'})",
                "sessions.resume",
                {"id": "s1"},
            ),
            (
                "pi.agents.steer('agent-1', 'continue')",
                "agents.steer",
                {
                    "agentId": "agent-1",
                    "message": "continue",
                    "targetCheckpoint": "next_model_call",
                },
            ),
            (
                "pi.agents.steer('agent-1', 'continue', target_checkpoint='custom', file_refs=[{'path': '/tmp/a'}])",
                "agents.steer",
                {
                    "agentId": "agent-1",
                    "message": "continue",
                    "targetCheckpoint": "custom",
                    "fileRefs": [{"path": "/tmp/a"}],
                },
            ),
        ]
        for code, method, params in cases:
            for error in (False, True):
                with self.subTest(code=code, error=error):
                    process = subprocess.Popen(
                        [sys.executable, "-m", "pyrun.jsonl"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    assert process.stdin is not None
                    assert process.stdout is not None
                    try:
                        process.stdin.write(
                            json.dumps({"code": code, "pi": {}, "pi_bridge": True})
                            + "\n"
                        )
                        process.stdin.flush()
                        request = json.loads(process.stdout.readline())
                        self.assertEqual(
                            request,
                            {"type": "pi_request", "id": 1, "method": method, "params": params},
                        )
                        process.stdin.write(
                            json.dumps(
                                {"id": 1, "error": "denied"}
                                if error
                                else {"id": 1, "result": {"accepted": True}}
                            )
                            + "\n"
                        )
                        process.stdin.flush()
                        result = json.loads(process.stdout.readline())
                        if error:
                            self.assertEqual(result["type"], "error")
                            self.assertIn("denied", result["error"])
                        else:
                            self.assertEqual(result["type"], "completed")
                            self.assertEqual(result["value"], {"accepted": True})
                    finally:
                        process.stdin.close()
                        process.stdout.close()
                        if process.stderr is not None:
                            process.stderr.close()
                        process.terminate()
                        process.wait(timeout=5)

    def test_sys_exit_returns_a_result_and_keeps_the_runner_alive(self):
        codes = ["print('a')\nsys.exit()", "sys.exit(0)", "print('b')\nsys.exit(3)", "sys.exit('stop')", "1 + 1"]
        result = subprocess.run(
            [sys.executable, "-m", "pyrun.jsonl"],
            input="".join(json.dumps({"code": code}) + "\n" for code in codes),
            capture_output=True,
            text=True,
            timeout=30,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(
            [(item["type"], item.get("value"), item.get("error")) for item in responses],
            [
                ("completed", None, None),
                ("completed", None, None),
                ("error", None, "Error: SystemExit: 3"),
                ("error", None, "Error: SystemExit: stop"),
                ("completed", 2, None),
            ],
        )
        self.assertEqual("".join(responses[2]["console"]).strip(), "b")

    def test_spawn_group_ends_with_the_call(self):
        # Adopt the worker so the test can check its actual wait status.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        set_subreaper, get_subreaper = 36, 37
        original = ctypes.c_int()
        self.assertEqual(prctl(get_subreaper, ctypes.byref(original), 0, 0, 0), 0)
        self.assertEqual(prctl(set_subreaper, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, set_subreaper, original.value, 0, 0, 0)
        child_code = r"""[ -f /proc/self/fd/1 ] || exit 71
trap 'sleep 0.05; echo stopped; exit 0' TERM
echo first
sh -c 'trap "" TERM; echo $$ > worker; exec sleep 20' &
wait
"""
        with tempfile.TemporaryDirectory() as tmp:
            code = f"""host.cd({tmp!r})
p = cli.sh('-c', {child_code!r}).output('out').spawn()
worker_path = Path({tmp!r}, 'worker')
for _ in range(200):
    if worker_path.exists() and worker_path.read_text().endswith('\\n'):
        break
    time.sleep(0.02)
assert worker_path.read_text().endswith('\\n')
p.pid
"""
            runner = subprocess.run(
                [sys.executable, "-m", "pyrun.jsonl"],
                input=json.dumps({"code": code}) + "\n",
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            result = json.loads(runner.stdout)
            self.assertEqual(result["type"], "completed", result)
            pid = result["value"]
            worker = int(Path(tmp, "worker").read_text())
            self.assertFalse(is_running(pid))
            wait_until(lambda: not is_running(worker))
            _, status = os.waitpid(worker, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
            self.assertEqual(Path(tmp, "out").read_text(), "first\nstopped\n")
            self.assertEqual(
                result["console"],
                [
                    f"pyrun: Ending with the call: sh (pid {pid}). "
                    "Use .wait() in this call to let it finish; "
                    "Pi can move long calls to the background."
                ],
            )

    def test_spawned_commands_stop_when_the_script_fails(self):
        code = "print(cli.sleep('20').spawn().pid)\nraise ValueError('stop')"
        result = self.handle(json.dumps({"code": code}))
        self.assertEqual(result["type"], "error")
        self.assertEqual(result["error"], "Error: ValueError: stop")
        pid = int(result["console"][0])
        self.assertFalse(is_running(pid))
        self.assertIn(f"Ending with the call: sleep (pid {pid}).", result["console"][1])
        self.assertEqual(self.handle('{"code":"1"}')["console"], [])

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_tmux_session_stays_alive_after_the_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            socket = str(Path(tmp, "tmux"))
            command = ["tmux", "-S", socket]
            code = f"tools.tmux.command('-S', {socket!r}, 'new-session', '-d', '-s', 'survives', 'sleep', '20').run()"
            try:
                result = self.handle(json.dumps({"code": code}))
                self.assertEqual((result["type"], result["value"]), ("completed", 0))
                self.assertEqual(result["console"], [])
                subprocess.run([*command, "has-session", "-t", "=survives"], check=True)
            finally:
                subprocess.run(
                    [*command, "kill-server"], capture_output=True, check=False
                )

    def test_sigterm_stops_commands_started_in_their_own_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp, "pids")
            pid_file.touch()
            code = f"""
import threading
command = cli.sh('-c', 'echo $$ >> {pid_file}; exec sleep 60')
threading.Thread(target=command.run, daemon=True).start()
command.spawn()
command.run()
"""
            process = subprocess.Popen(
                [sys.executable, "-m", "pyrun.jsonl"],
                stdin=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            self.addCleanup(process.stdin.close)
            process.stdin.write(json.dumps({"code": code}) + "\n")
            process.stdin.flush()
            wait_until(lambda: len(pid_file.read_text().split()) == 3)
            pids = [int(word) for word in pid_file.read_text().split()]

            os.killpg(process.pid, signal.SIGTERM)

            self.assertEqual(process.wait(timeout=5), -signal.SIGTERM)
            wait_until(lambda: not any(is_running(pid) for pid in pids))

    def test_sigterm_ends_a_worker_whose_command_leader_exited(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "pid"
            pid_file.write_text("")
            code = f"cli.sh('-c', 'sleep 30 & echo $! > {pid_file}').capture().run()"
            process = subprocess.Popen(
                [sys.executable, "-m", "pyrun.jsonl"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                text=True,
            )
            self.addCleanup(process.kill)
            process.stdin.write(json.dumps({"code": code}) + "\n")
            process.stdin.flush()
            wait_until(lambda: pid_file.read_text().endswith("\n"))
            worker = int(pid_file.read_text())
            time.sleep(0.3)

            process.terminate()

            self.assertEqual(process.wait(timeout=5), -signal.SIGTERM)
            process.stdin.close()
            wait_until(lambda: not is_running(worker))

    def test_input_in_evaluated_code_does_not_read_the_next_request(self):
        requests = "".join(
            json.dumps({"code": code}) + "\n" for code in ("input()", "1 + 1")
        )
        stdin = io.StringIO(requests)
        stdout = io.StringIO()

        with mock.patch.object(sys, "stdin", stdin):
            run_jsonl(stdin, stdout, io.StringIO())

        events = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([event["type"] for event in events], ["error", "completed"])
        self.assertIn("EOFError", events[0]["error"])

    def test_pi_request_roundtrip_through_jsonl_subprocess(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {
                        "code": "pi.agents.wait()",
                        "pi": {"footer": {"cwd": "/repo"}},
                        "pi_bridge": True,
                    }
                )
                + "\n"
            )
            process.stdin.flush()

            request = json.loads(process.stdout.readline())
            self.assertEqual(
                request,
                {
                    "type": "pi_request",
                    "id": 1,
                    "method": "agents.wait",
                    "params": None,
                },
            )

            process.stdin.write(
                json.dumps({"id": 1, "result": {"id": "agent-1", "status": "done"}}) + "\n"
            )
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "completed")
            self.assertEqual(result["value"], {"id": "agent-1", "status": "done"})
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_request_error_response_becomes_eval_error(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps({"code": "pi.compact()", "pi": {}, "pi_bridge": True}) + "\n"
            )
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline())["method"], "compact")

            process.stdin.write(json.dumps({"id": 1, "error": "denied"}) + "\n")
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "error")
            self.assertIn("denied", result["error"])
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_models_scoped_request_round_trips(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {"code": "pi.models.scoped()", "pi": {}, "pi_bridge": True}
                )
                + "\n"
            )
            process.stdin.flush()

            request = json.loads(process.stdout.readline())
            self.assertEqual(
                request,
                {
                    "type": "pi_request",
                    "id": 1,
                    "method": "models.scoped",
                    "params": None,
                },
            )

            process.stdin.write(
                json.dumps(
                    {
                        "id": 1,
                        "result": [
                            {
                                "provider": "openai",
                                "id": "gpt-5.5",
                                "name": "GPT-5.5",
                                "thinkingLevel": "high",
                            }
                        ]
                    }
                )
                + "\n"
            )
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "completed")
            self.assertEqual(
                result["value"],
                [
                    {
                        "provider": "openai",
                        "id": "gpt-5.5",
                        "name": "GPT-5.5",
                        "thinkingLevel": "high",
                    }
                ],
            )
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_web_search_request_round_trips(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {"code": "pi.web_search('current Pi release')", "pi": {}, "pi_bridge": True}
                )
                + "\n"
            )
            process.stdin.flush()

            request = json.loads(process.stdout.readline())
            self.assertEqual(
                request,
                {
                    "type": "pi_request",
                    "id": 1,
                    "method": "tools.call",
                    "params": {"name": "web_search", "params": {"query": "current Pi release"}},
                },
            )

            process.stdin.write(json.dumps({"id": 1, "result": {"text": "Pi release notes"}}) + "\n")
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "completed")
            self.assertEqual(result["value"], {"text": "Pi release notes"})
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)

    def test_pi_commands_requests_round_trip(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "pyrun.jsonl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        try:
            process.stdin.write(
                json.dumps(
                    {"code": "[pi.commands.list(), pi.commands.run('usage', 'reset')]", "pi": {}, "pi_bridge": True}
                )
                + "\n"
            )
            process.stdin.flush()

            list_request = json.loads(process.stdout.readline())
            self.assertEqual(
                list_request,
                {"type": "pi_request", "id": 1, "method": "commands.list", "params": None},
            )
            process.stdin.write(json.dumps({"id": 1, "result": [{"name": "usage"}]}) + "\n")
            process.stdin.flush()

            run_request = json.loads(process.stdout.readline())
            self.assertEqual(
                run_request,
                {
                    "type": "pi_request",
                    "id": 2,
                    "method": "commands.run",
                    "params": {"name": "usage", "args": "reset"},
                },
            )
            process.stdin.write(json.dumps({"id": 2, "result": {"displayed": True}}) + "\n")
            process.stdin.flush()
            result = json.loads(process.stdout.readline())

            self.assertEqual(result["type"], "completed")
            self.assertEqual(result["value"], [[{"name": "usage"}], {"displayed": True}])
        finally:
            process.stdin.close()
            process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            process.terminate()
            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
