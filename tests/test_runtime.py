import contextlib
import gc
import io
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from pyrun import command_io, runtime
from pyrun.runtime import CommandBuilder, Session, SessionStore, Tools
from tests.process_helpers import is_running, wait_until


@contextlib.contextmanager
def isolated_executable_path(path):
    original_path = os.environ.get("PATH")
    os.environ["PATH"] = str(path)
    try:
        yield
    finally:
        if original_path is None:
            del os.environ["PATH"]
        else:
            os.environ["PATH"] = original_path


def write_python_executable(path: Path, source: str) -> None:
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(0o755)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()

    def eval(self, code, session_id="default"):
        return self.store.evaluate(code, session_id=session_id)

    def test_named_evaluation_releases_temporary_globals_without_collection(self):
        if gc.isenabled():
            self.addCleanup(gc.enable)
            gc.disable()
        result = self.eval(
            "import types, weakref\n"
            "temporary = types.ModuleType('temporary')\n"
            "ctx.probe = weakref.ref(temporary)\n"
            "ctx.saved = 42"
        )
        self.assertEqual(result["type"], "completed")
        result = self.eval("[ctx.probe() is None, ctx.saved]")
        self.assertEqual(result["value"], [True, 42])

    def test_pi_imports_see_current_evaluation_globals(self):
        result = self.eval(
            "answer = 41\n"
            "from pi import answer as first\n"
            "answer += 1\n"
            "[first, __import__('pi').answer]"
        )
        self.assertEqual(result["value"], [41, 42])

    def test_from_pi_star_import_exposes_command_helpers(self):
        result = self.eval(
            "from pi import *\n"
            "res = cli.git('log', '--oneline', '--all', '-20', '--', 'packages/agent-core/src/agent-loop.ts').capture().run()\n"
            "print(res.stdout)"
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["console"], [""])

    def test_from_pi_star_import_preserves_pi_bridge_access(self):
        result = self.store.evaluate(
            "from pi import *\npi.footer.snapshot()",
            pi={"footer": {"cwd": "/repo"}},
            pi_bridge=True,
            pi_request_handler=lambda method, params: None,
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], {"cwd": "/repo"})

    def test_expression_eval_returns_value(self):
        result = self.eval("1 + 2")
        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], 3)

    def test_ctx_persists_and_supports_attribute_access(self):
        first = self.eval("ctx.count = 41")
        second = self.eval("ctx.count += 1\nctx.count")
        third = self.eval("ctx['count']")

        self.assertEqual(first["type"], "completed")
        self.assertEqual(second["value"], 42)
        self.assertEqual(third["value"], 42)

    def test_host_cwd_and_cd_are_session_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = self.eval("host.cwd()", session_id="a")["value"]
            changed = self.eval(f"host.cd({tmp!r})\nhost.cwd()", session_id="a")[
                "value"
            ]
            other = self.eval("host.cwd()", session_id="b")["value"]

        self.assertNotEqual(original, changed)
        self.assertEqual(changed, tmp)
        self.assertEqual(other, os.getcwd())

    def test_os_chdir_updates_session_cwd_for_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.eval(
                "import os\n"
                f"os.chdir({tmp!r})\n"
                "[host.cwd(), os.getcwd(), cli.python3('-c', 'import os; print(os.getcwd())').text().strip()]"
            )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], [tmp, tmp, tmp])

    def test_os_chdir_is_session_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            changed = self.eval(
                "import os\n"
                f"os.chdir({tmp!r})\n"
                "os.getcwd()",
                session_id="a",
            )["value"]
            other = self.eval("import os\nos.getcwd()", session_id="b")["value"]

        self.assertEqual(changed, tmp)
        self.assertEqual(other, os.getcwd())

    def test_fs_read_write_exists_remove_and_glob_use_session_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.write('note.txt', 'hello')")
            exists = self.eval("fs.exists('note.txt')")["value"]
            content = self.eval("fs.read('note.txt')")["value"]
            matches = self.eval("fs.glob('*.txt')")["value"]
            removed = self.eval("fs.remove('note.txt')")["value"]
            missing = self.eval("fs.exists('note.txt')")["value"]

        self.assertTrue(exists)
        self.assertEqual(content, "hello")
        self.assertEqual(matches, ["note.txt"])
        self.assertTrue(removed)
        self.assertFalse(missing)

    def test_fs_remove_deletes_a_link_and_keeps_its_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "target.txt").write_text("keep")
            Path(tmp, "link").symlink_to("target.txt")
            Path(tmp, "broken").symlink_to("absent")
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.remove('link')\nfs.remove('broken')")

            self.assertEqual(os.listdir(tmp), ["target.txt"])

    def test_fs_glob_double_star_matches_every_directory_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a/b").mkdir(parents=True)
            for name in ("top.txt", "a/one.txt", "a/b/two.txt"):
                Path(tmp, name).write_text("x")
            self.eval(f"host.cd({tmp!r})")
            matches = self.eval("fs.glob('**/*.txt')")["value"]

        self.assertEqual(matches, ["a/b/two.txt", "a/one.txt", "top.txt"])

    def test_fs_glob_double_star_does_not_enter_linked_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a/b").mkdir(parents=True)
            Path(tmp, "a/b/f.txt").write_text("x")
            Path(tmp, "a/b/up").symlink_to("..")
            self.eval(f"host.cd({tmp!r})")
            matches = self.eval("fs.glob('a/**/f.txt')")["value"]

        self.assertEqual(matches, ["a/b/f.txt"])

    def test_rg_refuses_options_given_as_paths(self):
        result = self.eval("rg.search('x', {'glob': '*.py'})")

        self.assertEqual(result["type"], "error")
        self.assertIn("options={...}", result["error"])

    def test_pending_approval_fs_write_returns_needs_approval_without_creating_file(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore.pending_approval()
            store.evaluate(f"host.cd({tmp!r})")
            result = store.evaluate("print('before')\nfs.write('note.txt', 'hello')")

            self.assertEqual(result["type"], "needs_approval")
            self.assertEqual(
                result["executed"], "print('before')\nfs.write('note.txt', 'hello')"
            )
            self.assertEqual(result["console"], ["before"])
            self.assertEqual(result["approval"]["tool"], "fs.write")
            self.assertEqual(
                result["approval"]["args"]["path"], str(Path(tmp, "note.txt"))
            )
            self.assertFalse(Path(tmp, "note.txt").exists())

    def test_pending_approval_read_web_returns_needs_approval_without_fetching(self):
        store = SessionStore.pending_approval()
        result = store.evaluate(
            "tools.read_web('https://example.test/page', "
            "{'width': 100, 'timeout': 5, 'max_chars': 2000})"
        )

        self.assertEqual(result["type"], "needs_approval")
        self.assertEqual(result["approval"]["tool"], "tools.read_web")
        self.assertEqual(
            result["approval"]["args"],
            {
                "url": "https://example.test/page",
                "options": {"width": 100, "timeout": 5, "max_chars": 2000},
            },
        )

    def test_pending_approval_read_web_includes_default_options(self):
        store = SessionStore.pending_approval()
        result = store.evaluate("tools.read_web('https://example.test/page')")

        self.assertEqual(result["type"], "needs_approval")
        self.assertEqual(
            result["approval"]["args"]["options"],
            {"width": 120, "timeout": 30, "max_chars": 100_000},
        )

    def test_read_web_uses_requested_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_python_executable(
                Path(tmp, "w3m"), "import time\ntime.sleep(0.2)\n"
            )
            with isolated_executable_path(tmp):
                result = self.eval(
                    "tools.read_web('https://example.test/page', "
                    "{'timeout': 0.01})"
                )

        self.assertEqual(result["type"], "error")
        self.assertIn(
            "tools.read_web timed out after 0.01 seconds while reading "
            "https://example.test/page",
            result["error"],
        )

    def test_read_web_rejects_invalid_options_before_execution(self):
        cases = [
            ({"width": 0}, "width must be a positive integer"),
            ({"width": True}, "width must be a positive integer"),
            ({"timeout": 0}, "timeout must be a positive number"),
            ({"timeout": False}, "timeout must be a positive number"),
            ({"max_chars": 0}, "max_chars must be a positive integer"),
            ({"max_chars": 1.5}, "max_chars must be a positive integer"),
            ({"unexpected": 1}, "unsupported tools.read_web option: unexpected"),
            ("invalid", "tools.read_web options must be a dictionary"),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp, "executed")
            write_python_executable(
                Path(tmp, "w3m"),
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('ran')\n",
            )
            with isolated_executable_path(tmp):
                for options, expected_error in cases:
                    with self.subTest(options=options):
                        result = self.eval(
                            "tools.read_web('https://example.test/page', "
                            f"{options!r})"
                        )
                        self.assertEqual(result["type"], "error")
                        self.assertIn(expected_error, result["error"])
                        self.assertFalse(marker.exists())
                for timeout_expression in ("float('nan')", "float('inf')"):
                    with self.subTest(timeout=timeout_expression):
                        result = self.eval(
                            "tools.read_web('https://example.test/page', "
                            f"{{'timeout': {timeout_expression}}})"
                        )
                        self.assertEqual(result["type"], "error")
                        self.assertIn(
                            "timeout must be a positive finite number",
                            result["error"],
                        )
                        self.assertFalse(marker.exists())

    def test_read_web_rejects_non_web_urls_before_execution(self):
        urls = ["", "example.test/page", "file:///etc/passwd", 123]

        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp, "executed")
            write_python_executable(
                Path(tmp, "w3m"),
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('ran')\n",
            )
            with isolated_executable_path(tmp):
                for url in urls:
                    with self.subTest(url=url):
                        result = self.eval(f"tools.read_web({url!r})")
                        self.assertEqual(result["type"], "error")
                        self.assertIn(
                            "tools.read_web url must be an absolute http or https URL",
                            result["error"],
                        )
                        self.assertFalse(marker.exists())

    def test_read_web_rejects_empty_output_with_navigation_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_python_executable(
                Path(tmp, "w3m"),
                "import sys\n"
                "print('navigation diagnostic', file=sys.stderr)\n",
            )
            with isolated_executable_path(tmp):
                result = self.eval("tools.read_web('https://example.test/page')")

        self.assertEqual(result["type"], "error")
        self.assertIn(
            "tools.read_web failed to read https://example.test/page",
            result["error"],
        )
        self.assertIn("navigation diagnostic", result["error"])

    def test_read_web_reports_missing_w3m_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            with isolated_executable_path(tmp):
                result = self.eval("tools.read_web('https://example.test/page')")

        self.assertEqual(result["type"], "error")
        self.assertIn(
            "tools.read_web requires the w3m executable",
            result["error"],
        )

    def test_read_web_reports_w3m_navigation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_python_executable(
                Path(tmp, "w3m"),
                "import sys\n"
                "print('unable to load page', file=sys.stderr)\n"
                "raise SystemExit(7)\n",
            )
            with isolated_executable_path(tmp):
                result = self.eval("tools.read_web('https://example.test/page')")

        self.assertEqual(result["type"], "error")
        self.assertIn(
            "tools.read_web failed to read https://example.test/page",
            result["error"],
        )
        self.assertIn("unable to load page", result["error"])
        self.assertIn("exit code 7", result["error"])

    def test_pending_approval_command_run_returns_needs_approval_without_execution(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp, "created.txt")
            store = SessionStore(auto_approve=False)
            script = (
                f"from pathlib import Path; Path({str(target)!r}).write_text('ran')"
            )
            code = f"run.python3('-c', {script!r}).run()"
            result = store.evaluate(code)

            self.assertEqual(result["type"], "needs_approval")
            self.assertEqual(result["approval"]["tool"], "cli.python3")
            self.assertEqual(result["approval"]["args"]["program"], "python3")
            self.assertFalse(target.exists())

    def test_direct_subprocess_execution_is_rejected_with_run_first_guidance(self):
        code = """
import subprocess
subprocess.run(['python3', '-c', 'print(123)'])
"""
        result = self.eval(code)

        self.assertEqual(result["type"], "error")
        self.assertIn("Use run.<program>(*args)", result["error"])
        self.assertIn("cli.<program>(*args)", result["error"])
        self.assertLess(
            result["error"].index("run.<program>"),
            result["error"].index("cli.<program>"),
        )
        self.assertIn("Command names are resolved dynamically", result["error"])
        self.assertIn("dir(run)", result["error"])
        self.assertIn("subprocess.run", result["error"])

    def test_direct_process_execution_rejects_aliases_and_os_escapes(self):
        cases = {
            "subprocess alias": (
                "import subprocess as sp\nsp.Popen(['python3'])",
                "subprocess.Popen",
            ),
            "from subprocess import": (
                "from subprocess import run\nrun(['python3'])",
                "subprocess.run",
            ),
            "os system": ("import os\nos.system('python3 --version')", "os.system"),
            "preloaded os": ("os.system('python3 --version')", "os.system"),
            "from os import spawn": (
                "from os import spawnv\nspawnv(0, 'python3', ['python3'])",
                "os.spawnv",
            ),
        }

        for name, (code, call_name) in cases.items():
            with self.subTest(name=name):
                result = self.eval(code)

                self.assertEqual(result["type"], "error")
                self.assertIn(call_name, result["error"])

    def test_library_subprocess_execution_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp, "helper_using_subprocess.py")
            module.write_text(
                """
import sys
import subprocess


def run_child():
    return subprocess.run(
        [sys.executable, '-c', 'print(123)'],
        text=True,
        capture_output=True,
        check=False,
    ).stdout.strip()
"""
            )
            code = f"""
import sys
sys.path.insert(0, {tmp!r})
import helper_using_subprocess
helper_using_subprocess.run_child()
"""
            result = self.eval(code)

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], "123")

    def test_pi_models_set_bridge_requests_model_and_optional_thinking_level(self):
        handled = []

        result = self.store.evaluate(
            "[pi.models.set('openai-codex', 'gpt-5.6-terra'), pi.models.set('openai-codex', 'gpt-5.6-sol', 'medium')]",
            pi={},
            pi_bridge=True,
            pi_request_handler=lambda method, params: handled.append((method, params)) or {"switched": True},
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], [{"switched": True}, {"switched": True}])
        self.assertEqual(
            handled,
            [
                ("models.set", {"provider": "openai-codex", "id": "gpt-5.6-terra"}),
                (
                    "models.set",
                    {
                        "provider": "openai-codex",
                        "id": "gpt-5.6-sol",
                        "thinkingLevel": "medium",
                    },
                ),
            ],
        )

    def test_pi_web_search_bridge_requests_query(self):
        handled = []

        result = self.store.evaluate(
            "pi.web_search('current Pi release')",
            pi={},
            pi_bridge=True,
            pi_request_handler=lambda method, params: handled.append((method, params)) or {"text": "Pi release notes"},
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], {"text": "Pi release notes"})
        self.assertEqual(
            handled,
            [("tools.call", {"name": "web_search", "params": {"query": "current Pi release"}})],
        )

    def test_pending_approval_read_only_fs_and_ctx_still_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "note.txt").write_text("hello")
            store = SessionStore.pending_approval()
            store.evaluate(f"host.cd({tmp!r})")
            result = store.evaluate(
                "ctx.answer = 42\n[fs.read('note.txt'), fs.exists('note.txt'), ctx.answer]"
            )

            self.assertEqual(result["type"], "completed")
            self.assertEqual(result["value"], ["hello", True, 42])

    def test_fs_write_and_open_json_jsonl_csv_tsv_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.write_json('data.json', {'b': 2, 'a': 1})")
            self.eval("fs.write_json_lines('items.jsonl', [{'id': 1}, {'id': 2}])")
            self.eval("fs.write_csv('dicts.csv', [{'a': '1'}, {'b': '2', 'a': '3'}])")
            self.eval("fs.write_tsv('rows.tsv', [['name', 'count'], ['apples', 2]])")
            self.eval("fs.write('note.txt', 'plain text')")
            json_text = Path(tmp, "data.json").read_text()
            opened = self.eval(
                "[fs.open('data.json'), fs.open('items.jsonl'), fs.open('dicts.csv'), fs.open('rows.tsv'), fs.open('note.txt')]"
            )["value"]

        self.assertEqual(json_text, '{\n  "b": 2,\n  "a": 1\n}\n')
        self.assertEqual(opened[0], {"b": 2, "a": 1})
        self.assertEqual(opened[1], [{"id": 1}, {"id": 2}])
        self.assertEqual(opened[2], [{"a": "1", "b": ""}, {"a": "3", "b": "2"}])
        self.assertEqual(opened[3], [{"name": "apples", "count": "2"}])
        self.assertEqual(opened[4], "plain text")

    def test_read_json_does_not_depend_on_the_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            result = self.eval(
                "fs.write_json('data', {'values': [1, None]})\nfs.read_json('data')"
            )
            self.assertEqual(result["value"], {"values": [1, None]})
            Path(tmp, "invalid").write_text("{")
            self.assertIn(
                "JSONDecodeError", self.eval("fs.read_json('invalid')")["error"]
            )

    def test_fs_write_jsonl_alias_and_list_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.write_jsonl('alias.jsonl', [1, {'two': 2}])")
            self.eval("fs.write_csv('rows.csv', [['a', 'b'], [1, 2]])")
            jsonl_text = Path(tmp, "alias.jsonl").read_text()
            csv_text = Path(tmp, "rows.csv").read_text()

        self.assertEqual(jsonl_text, '1\n{"two": 2}\n')
        self.assertEqual(csv_text, "a,b\n1,2\n")

    def test_fs_open_rejects_unsupported_format_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.write('config.yaml', 'a: 1')")
            result = self.eval("fs.open('config.yaml')")

        self.assertEqual(result["type"], "error")
        self.assertIn("Unsupported file format", result["error"])

    def test_tools_file_replace_requires_single_match_and_supports_all_and_occurrence(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            self.eval("fs.write('note.txt', 'one two one two one')")
            default_error = self.eval("tools.file.replace('note.txt', 'one', 'ONE')")
            second = self.eval(
                "tools.file.replace('note.txt', {'from': 'one', 'to': 'ONE', 'occurrence': 2})"
            )["value"]
            after_second = Path(tmp, "note.txt").read_text()
            all_result = self.eval(
                "tools.file.replace('note.txt', {'from': 'two', 'to': 'TWO', 'all': True})"
            )["value"]
            after_all = Path(tmp, "note.txt").read_text()

        self.assertEqual(default_error["type"], "error")
        self.assertIn("expected exactly one match", default_error["error"])
        self.assertEqual(second, {"replacements": 1})
        self.assertEqual(after_second, "one two ONE two one")
        self.assertEqual(all_result, {"replacements": 2})
        self.assertEqual(after_all, "one TWO ONE TWO one")

    def test_tools_file_patch_explicit_path_with_hunk(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("one\ntwo\nthree\n")
            patch = """@@ -1,3 +1,3 @@
 one
-two
+TWO
 three
"""
            result = self.eval(f"tools.file.patch('note.txt', {patch!r})")["value"]
            text = Path(tmp, "note.txt").read_text()

        self.assertEqual(result, [{"path": str(Path(tmp, "note.txt")), "hunks": 1}])
        self.assertEqual(text, "one\nTWO\nthree\n")

    def test_tools_file_patch_multi_file_diff_with_ab_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "alpha.txt").write_text("a\nb\nc\n")
            Path(tmp, "beta.txt").write_text("x\ny\nz\n")
            patch = """--- a/alpha.txt
+++ b/alpha.txt
@@ -1,3 +1,3 @@
 a
-b
+B
 c
--- a/beta.txt
+++ b/beta.txt
@@ -1,3 +1,3 @@
 x
-y
+Y
 z
"""
            result = self.eval(f"tools.file.patch({patch!r})")["value"]
            alpha_text = Path(tmp, "alpha.txt").read_text()
            beta_text = Path(tmp, "beta.txt").read_text()

        self.assertEqual(
            result,
            [
                {"path": str(Path(tmp, "alpha.txt")), "hunks": 1},
                {"path": str(Path(tmp, "beta.txt")), "hunks": 1},
            ],
        )
        self.assertEqual(alpha_text, "a\nB\nc\n")
        self.assertEqual(beta_text, "x\nY\nz\n")

    def test_tools_file_patch_creates_new_file_from_dev_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            patch = """--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+hello
+world
"""
            result = self.eval(f"tools.file.patch({patch!r})")["value"]
            text = Path(tmp, "new.txt").read_text()

        self.assertEqual(result, [{"path": str(Path(tmp, "new.txt")), "hunks": 1}])
        self.assertEqual(text, "hello\nworld\n")

    def test_tools_file_patch_context_mismatch_returns_error_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("one\nwrong\nthree\n")
            patch = """@@ -1,3 +1,3 @@
 one
-two
+TWO
 three
"""
            result = self.eval(f"tools.file.patch('note.txt', {patch!r})")

        self.assertEqual(result["type"], "error")
        self.assertIn("patch mismatch", result["error"])
        self.assertIn("note.txt", result["error"])

    def test_tools_file_patch_creation_keeps_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("old\n")
            patch = "--- /dev/null\n+++ b/note.txt\n@@ -0,0 +1 @@\n+new\n"
            result = self.eval(f"tools.file.patch({patch!r})")
            text = Path(tmp, "note.txt").read_text()

        self.assertEqual(result["type"], "error")
        self.assertIn("note.txt", result["error"])
        self.assertIn("already exists", result["error"])
        self.assertEqual(text, "old\n")

    def test_tools_file_patch_inserts_after_the_line_of_an_empty_old_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("1\n2\n3\n")
            self.eval("tools.file.patch('note.txt', '@@ -1,0 +2 @@\\n+new\\n')")
            text = Path(tmp, "note.txt").read_text()

        self.assertEqual(text, "1\nnew\n2\n3\n")

    def test_tools_file_patch_keeps_a_missing_final_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("a\nb")
            patch = "@@ -1,2 +1,2 @@\n a\n-b\n\\ No newline at end of file\n+B\n\\ No newline at end of file\n"
            result = self.eval(f"tools.file.patch('note.txt', {patch!r})")
            text = Path(tmp, "note.txt").read_text()

        self.assertEqual(result["type"], "completed", result)
        self.assertEqual(text, "a\nB")

    def test_tools_file_patch_applies_a_git_diff_of_two_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "a").write_text("-- 1\n")
            Path(tmp, "b").write_text("2\n")
            patch = "".join(
                f"diff --git a/{name} b/{name}\nindex 1..2 100644\n--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-{old}\n+{new}\n"
                for name, old, new in (("a", "-- 1", "one"), ("b", "2", "two"))
            )
            result = self.eval(f"tools.file.patch({patch!r})")
            texts = [Path(tmp, name).read_text() for name in ("a", "b")]

        self.assertEqual(result["type"], "completed", result)
        self.assertEqual(texts, ["one\n", "two\n"])

    def test_fs_glob_does_not_recurse_into_a_linked_directory_matched_by_a_wildcard(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "outside", "sub").mkdir(parents=True)
            Path(tmp, "outside", "sub", "a.txt").write_text("")
            Path(tmp, "root").mkdir()
            Path(tmp, "root", "link").symlink_to(Path(tmp, "outside"))
            self.eval("host.cd('root')")
            found = self.eval("[fs.glob('*/**/*.txt'), fs.glob('**/*/**/*.txt'), fs.glob('link/**/*.txt')]")["value"]

        self.assertEqual(found, [[], [], ["link/sub/a.txt"]])

    def test_timeout_holds_when_a_detached_process_keeps_the_output_pipe(self):
        start = time.monotonic()
        result = self.eval("cli.sh('-c', 'setsid sleep 5 & echo x').timeout(0.5).capture().run()")

        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(result["type"], "error", result)
        self.assertIn("timed out", result["error"])

    def test_second_wait_repeats_the_failure_of_the_first(self):
        result = self.eval("""
p = cli.sh('-c', 'sleep 4 & exit 0').spawn()
failures = []
for _ in range(2):
    try:
        p.wait(0.3)
    except Exception as error:
        failures.append(type(error).__name__)
failures
""")

        self.assertEqual(result["value"], ["TimeoutExpired", "TimeoutExpired"])

    def test_truncated_stderr_is_not_piped_as_input(self):
        with mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", 10), tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(command_io, "SPILL_DIR", Path(tmp)):
                result = self.eval(
                    "p = cli.sh('-c', 'echo 0123456789abcdef >&2')\n"
                    "cli.cat().stdin_from(p.stderr_stream()).capture().run()"
                )

        self.assertEqual(result["type"], "error", result)
        self.assertIn("too long to pipe", result["error"])

    def test_recursive_result_is_an_evaluation_error(self):
        result = self.eval("print('before')\na = []\na.append(a)\na")

        self.assertEqual(result["type"], "error", result)
        self.assertEqual(result["console"], ["before"])
        self.assertIn("recursion", result["error"])

    def test_result_keys_that_collide_as_json_strings_are_an_error(self):
        result = self.eval("{123: 'int', '123': 'str'}")

        self.assertEqual(result["type"], "error", result)
        self.assertIn("same JSON key", result["error"])

    def test_fixed_case_insensitive_search_offsets_index_the_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "i.txt").write_text("\u0130x\n")
            result = self.eval(
                "rg.search('x', ['i.txt'], {'fixed': True, 'ignore_case': True, 'json': True}).json()"
            )

        self.assertEqual(
            result["value"][0]["data"]["submatches"],
            [{"text": "x", "start": 1, "end": 2}],
        )

    def test_tools_file_patch_rejects_deletion_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            Path(tmp, "note.txt").write_text("delete me\n")
            patch = """--- a/note.txt
+++ /dev/null
@@ -1 +0,0 @@
-delete me
"""
            result = self.eval(f"tools.file.patch({patch!r})")

        self.assertEqual(result["type"], "error")
        self.assertIn("deletion is not supported", result["error"])

    def test_tmp_file_and_dir_handles_write_and_cleanup(self):
        result = self.eval("""
f = tmp.file(prefix='pyrun-', suffix='.json')
d = tmp.dir(prefix='pyrun-dir-')
f.write_json({'ok': True})
file_exists_before = fs.exists(str(f))
dir_exists_before = fs.exists(str(d))
contents = fs.open(str(f))
f.cleanup()
d.cleanup()
[file_exists_before, dir_exists_before, fs.exists(str(f)), fs.exists(str(d)), contents, repr(f).startswith('TmpFile('), repr(d).startswith('TmpDir(')]
""")["value"]

        self.assertEqual(result, [True, True, False, False, {"ok": True}, True, True])

    def test_cli_builder_run_forwards_output_and_returns_exit_code(self):
        result = self.eval(
            "cli.python3('-c', 'import sys; print(123); print(456, file=sys.stderr)').run()"
        )

        self.assertEqual(result["console"], ["123", "456"])
        self.assertEqual(result["value"], 0)

    def test_cli_builder_run_with_output_path_shows_only_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "out.txt")
            result = self.eval(
                "cli.python3('-c', 'import sys; print(123); print(456, file=sys.stderr)')"
                f".output({str(path)!r}).run()"
            )

            self.assertEqual(result["console"], ["456"])
            self.assertEqual(result["value"], 0)
            self.assertEqual(path.read_text(), "123\n")

    def test_cli_builder_capture_suppresses_output_and_returns_result(self):
        result = self.eval(
            "cli.python3('-c', 'import sys; print(123); print(456, file=sys.stderr)').capture().run()"
        )

        self.assertEqual(result["console"], [])
        self.assertEqual(
            result["value"],
            {"stdout": "123\n", "stderr": "456\n", "exit_code": 0, "upstream_results": []},
        )

    def test_output_of_finished_commands_does_not_stay_in_memory(self):
        code = """
import re
def rss():
    return int(re.search(r'VmRSS:\\s+([0-9]+)', Path('/proc/self/status').read_text()).group(1)) // 1024
start = rss()
for _ in range(10):
    size = len(cli.head('-c', str(20 << 20), '/dev/zero').capture().run().stdout)
[size, rss() - start < 100]
"""
        self.assertEqual(self.eval(code)["value"], [20 << 20, True])

    def test_cli_capture_helpers_execute_without_forwarding(self):
        text_result = self.eval("cli.python3('-c', 'print(456)').text()")

        self.assertEqual(text_result["console"], [])
        self.assertEqual(text_result["value"], "456\n")

    def test_run_namespace_executes_commands_without_explicit_run(self):
        result = self.eval("run.python3('-c', 'print(789)')")["value"]

        self.assertEqual(result, 0)

    def test_cli_command_builds_command_from_program_argument(self):
        result = self.eval("cli.command('python3', '-c', 'print(321)').capture().run()")[
            "value"
        ]

        self.assertEqual(result["stdout"], "321\n")
        self.assertEqual(result["stderr"], "")
        self.assertEqual(result["exit_code"], 0)

    def test_run_command_executes_program_argument_immediately(self):
        result = self.eval("run.command('python3', '-c', 'print(654)')")["value"]

        self.assertEqual(result, 0)

    def test_run_cmd_alias_rejects_context_kwargs(self):
        result = self.eval(
            "run.cmd(['python3', '-c', 'print(1)'], cwd='/tmp')"
        )

        self.assertEqual(result["type"], "error")
        self.assertIn("unexpected keyword argument", result["error"])

    def test_run_command_rejects_context_kwargs(self):
        result = self.eval(
            "run.command(['python3', '-c', 'print(1)'], cwd='/tmp')"
        )

        self.assertEqual(result["type"], "error")
        self.assertIn("unexpected keyword argument", result["error"])

    def test_run_namespace_rejects_timeout_for_immediate_commands(self):
        result = self.eval("run.python3('-c', 'print(789)', timeout=5)")

        self.assertEqual(result["type"], "error")
        self.assertIn("unexpected keyword argument", result["error"])

    def test_run_namespace_rejects_cwd_for_immediate_commands(self):
        result = self.eval(
            "run.python3('-c', 'import pathlib; print(pathlib.Path.cwd())', cwd='/tmp')"
        )

        self.assertEqual(result["type"], "error")
        self.assertIn("unexpected keyword argument", result["error"])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux process status")
    def test_command_builder_timeout_kills_descendants_holding_output_pipes(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "child.pid"
            code = (
                "import pathlib, subprocess, sys, time; "
                f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"pathlib.Path({str(pid_path)!r}).write_text(str(child.pid)); "
                "time.sleep(30)"
            )
            started_at = time.monotonic()

            with self.assertRaises(subprocess.TimeoutExpired):
                CommandBuilder(Session(), sys.executable)("-c", code).capture().run(
                    timeout=0.5
                )

            self.assertLess(time.monotonic() - started_at, 2)
            child_pid = int(pid_path.read_text())
            wait_until(lambda: not is_running(child_pid))

    @unittest.skipUnless(sys.platform == "linux", "requires Linux process status")
    def test_process_handle_timeout_kills_descendants_holding_output_pipes(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "child.pid"
            code = (
                "import pathlib, subprocess, sys, time; "
                f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"pathlib.Path({str(pid_path)!r}).write_text(str(child.pid)); "
                "time.sleep(30)"
            )
            handle = CommandBuilder(Session(), sys.executable)("-c", code).spawn()

            started_at = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                handle.wait(timeout=0.1)

            self.assertLess(time.monotonic() - started_at, 2)
            child_pid = int(pid_path.read_text())
            wait_until(lambda: not is_running(child_pid))

    def test_cli_namespace_enforces_chainable_timeout(self):
        code = "import time; time.sleep(5)"

        result = self.eval(f"cli.python3('-c', {code!r}).timeout(0.01).run()")

        self.assertEqual(result["type"], "error")
        self.assertIn("timed out", result["error"])

    def test_run_namespace_surfaces_stdout_and_stderr(self):
        code = (
            "import sys; "
            "print('OUT'); "
            "print('ERR', file=sys.stderr)"
        )

        result = self.eval(f"run.python3('-c', {code!r})")

        self.assertEqual(result["console"], ["OUT", "ERR"])
        self.assertEqual(result["value"], 0)

    def test_run_namespace_console_shows_only_last_300_lines(self):
        code = "for i in range(305): print(f'line-{i}')"

        result = self.eval(f"run.python3('-c', {code!r})")

        self.assertEqual(len(result["console"]), 300)
        self.assertEqual(result["console"][0], "line-5")
        self.assertEqual(result["console"][-1], "line-304")
        self.assertEqual(result["value"], 0)

    def test_command_result_helpers(self):
        lines = self.eval("cli.python3('-c', 'print(1); print(2)').lines()")["value"]
        data = self.eval(
            "cli.python3('-c', 'import json; print(json.dumps({\"a\": 1}))').json()"
        )["value"]
        returncode = self.eval("cli.python3('-c', 'print(1)').capture().run().returncode")["value"]

        self.assertEqual(lines, ["1", "2"])
        self.assertEqual(data, {"a": 1})
        self.assertEqual(returncode, 0)

    def test_command_builder_in_runs_command_in_provided_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import os; print(os.getcwd())",
                )
                .in_(tmp)
                .capture()
                .run()
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, f"{tmp}\n")

    def test_command_builder_without_input_closes_child_stdin(self):
        read_fd, write_fd = os.pipe()
        original_stdin = os.dup(0)
        try:
            os.dup2(read_fd, 0)
            result = CommandBuilder(Session(), sys.executable)(
                "-c",
                "import sys; sys.stdout.write(sys.stdin.read())",
            ).capture().run(timeout=0.1)
        finally:
            os.dup2(original_stdin, 0)
            os.close(original_stdin)
            os.close(read_fd)
            os.close(write_fd)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, "")

    def test_spawn_without_input_closes_child_stdin(self):
        read_fd, write_fd = os.pipe()
        original_stdin = os.dup(0)
        try:
            os.dup2(read_fd, 0)
            process = CommandBuilder(Session(), sys.executable)(
                "-c",
                "import sys; sys.stdout.write(sys.stdin.read())",
            ).spawn()
            result = process.wait(timeout=0.1)
        finally:
            os.dup2(original_stdin, 0)
            os.close(original_stdin)
            os.close(read_fd)
            os.close(write_fd)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, "")

    def test_command_builder_cwd_alias_is_chainable(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import os; print(os.getcwd())",
                )
                .cwd(tmp)
                .capture()
                .run()
            )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, f"{tmp}\n")

    def test_command_builder_input_and_output_are_composable(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            result = (
                CommandBuilder(session, sys.executable)(
                    "-c",
                    "import sys; sys.stdout.write(sys.stdin.read().upper())",
                )
                .input("hello from stdin")
                .output("stdout.txt")
                .capture()
                .run()
            )

            output = Path(tmp, "stdout.txt").read_text()

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, "HELLO FROM STDIN")
        self.assertEqual(output, "HELLO FROM STDIN")

    def test_command_namespace_command_rejects_context_kwargs(self):
        cwd_result = self.eval("cli.command('python3', cwd='/tmp')")
        timeout_result = self.eval("cli.command('python3', timeout=1)")

        self.assertEqual(cwd_result["type"], "error")
        self.assertIn("unexpected keyword argument", cwd_result["error"])
        self.assertEqual(timeout_result["type"], "error")
        self.assertIn("unexpected keyword argument", timeout_result["error"])

    def test_command_builder_stdin_text_passes_stdin_to_command(self):
        result = (
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import sys; sys.stdout.write(sys.stdin.read().upper())",
            )
            .stdin_text("hello from stdin")
            .capture()
            .run()
        )

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, "HELLO FROM STDIN")

    def test_command_builder_env_override_is_visible_to_child(self):
        result = (
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import os; print(os.environ['PYRUN_TEST_ENV'])",
            )
            .env("PYRUN_TEST_ENV", "visible")
            .capture()
            .run()
        )
        inherited = (
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import os; print(os.environ['PATH'] != '')",
            )
            .env({"PYRUN_TEST_ENV": "dict-value"})
            .capture()
            .run()
        )

        self.assertEqual(result.stdout, "visible\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(inherited.stdout, "True\n")

    def test_command_builder_env_accepts_keywords(self):
        printenv = CommandBuilder(Session(), "printenv")("A", "B")

        self.assertEqual(printenv.env(A="1", B=2).text(), "1\n2\n")
        self.assertEqual(printenv.env({"A": "0", "B": "2"}, A="1").text(), "1\n2\n")
        self.assertEqual(printenv.env("A", "1").env(B="2").text(), "1\n2\n")
        with self.assertRaisesRegex(ValueError, "or keywords"):
            printenv.env()

    def test_command_builder_env_clear_removes_parent_environment(self):
        key = "PYRUN_TEST_ENV_CLEAR_UNIQUE"
        old_value = os.environ.get(key)
        os.environ[key] = "parent-only"
        try:
            result = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    f"import os; print({key!r} in os.environ)",
                )
                .env_clear()
                .capture()
                .run()
            )
        finally:
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value

        self.assertEqual(result.stdout, "False\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_env_override_works_without_inheritance(self):
        key = "PYRUN_TEST_ENV_OVERRIDE_NO_INHERIT"
        old_value = os.environ.get(key)
        os.environ[key] = "parent-value"
        try:
            result = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    f"import os; print(os.environ[{key!r}])",
                )
                .env_inherit(False)
                .env(key, "override-value")
                .capture()
                .run()
            )
        finally:
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value

        self.assertEqual(result.stdout, "override-value\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_stdin_file_json_lines_csv_and_tsv(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            Path(tmp, "input.txt").write_text("from file")
            file_result = (
                CommandBuilder(session, sys.executable)(
                    "-c", "import sys; print(sys.stdin.read())"
                )
                .stdin_file("input.txt")
                .text()
            )
            json_result = (
                CommandBuilder(session, sys.executable)(
                    "-c", "import json, sys; print(json.load(sys.stdin)['ok'])"
                )
                .stdin_json({"ok": True})
                .text()
            )
            lines_result = (
                CommandBuilder(session, sys.executable)(
                    "-c", "import sys; print(repr(sys.stdin.read()))"
                )
                .stdin_lines(["a", "b"])
                .text()
            )
            csv_result = (
                CommandBuilder(session, sys.executable)(
                    "-c", "import sys; print(repr(sys.stdin.read()))"
                )
                .stdin_csv([{"a": 1}, {"b": 2, "a": 3}])
                .text()
            )
            tsv_result = (
                CommandBuilder(session, sys.executable)(
                    "-c", "import sys; print(repr(sys.stdin.read()))"
                )
                .stdin_tsv([["a", "b"], [1, 2]])
                .text()
            )

        self.assertEqual(file_result, "from file\n")
        self.assertEqual(json_result, "True\n")
        self.assertEqual(lines_result, "'a\\nb\\n'\n")
        self.assertEqual(csv_result, "'a,b\\n1,\\n3,2\\n'\n")
        self.assertEqual(tsv_result, "'a\\tb\\n1\\t2\\n'\n")

    def test_command_builder_stderr_and_combined_helpers(self):
        builder = CommandBuilder(Session(), sys.executable)(
            "-c",
            "import sys; print('{\"out\": 1}', flush=True); print('{\"err\": 2}', file=sys.stderr)",
        )

        self.assertEqual(builder.stderr_text(), '{"err": 2}\n')
        self.assertEqual(builder.stderr_lines(), ['{"err": 2}'])
        self.assertEqual(builder.stderr_json(), {"err": 2})
        self.assertEqual(builder.combined_text(), '{"out": 1}\n{"err": 2}\n')

    def test_command_builder_has_no_terminal_to_file_helper(self):
        builder = CommandBuilder(Session(), sys.executable)

        self.assertFalse(hasattr(builder, "to_file"))

    def test_command_builder_output_redirects_and_tee(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            builder = CommandBuilder(session, sys.executable)(
                "-c",
                "import sys; print('out', flush=True); print('err', file=sys.stderr)",
            )
            stdout_result = builder.output("stdout.txt").capture().run()
            stderr_result = builder.stderr_to_file("stderr.txt").capture().run()
            combined_result = builder.combined_to_file("combined.txt").capture().run()
            tee_result = builder.tee("tee.txt").capture().run()
            stderr_tee_result = builder.stderr_tee("stderr-tee.txt").capture().run()
            combined_tee_result = builder.combined_tee("combined-tee.txt").capture().run()

            stdout_text = Path(tmp, "stdout.txt").read_text()
            stderr_text = Path(tmp, "stderr.txt").read_text()
            combined_text = Path(tmp, "combined.txt").read_text()
            tee_text = Path(tmp, "tee.txt").read_text()
            stderr_tee_text = Path(tmp, "stderr-tee.txt").read_text()
            combined_tee_text = Path(tmp, "combined-tee.txt").read_text()

        self.assertEqual(stdout_text, "out\n")
        self.assertEqual(stderr_text, "err\n")
        self.assertEqual(combined_text, "out\nerr\n")
        self.assertEqual(tee_text, "out\n")
        self.assertEqual(stderr_tee_text, "err\n")
        self.assertEqual(combined_tee_text, "out\nerr\n")
        self.assertEqual(stdout_result.stdout, "out\n")
        self.assertEqual(stderr_result.stderr, "err\n")
        self.assertEqual(combined_result.stdout, "out\nerr\n")
        self.assertEqual(tee_result.stderr, "err\n")
        self.assertEqual(stderr_tee_result.stdout, "out\n")
        self.assertEqual(combined_tee_result.stdout, "out\nerr\n")

    def test_file_method_starts_once_and_only_with_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = (
                "host.cd(" + repr(tmp) + ")\n"
                "c = cli.sh('-c', 'echo x >> count; echo out; echo err >&2; exit 3')\n"
            )
            store = SessionStore.new_auto_approve()
            count = Path(tmp, "count")
            for method in ("tee", "stderr_tee", "combined_tee", "stderr_to_file", "combined_to_file"):
                with self.subTest(method):
                    count.unlink(missing_ok=True)
                    for use in ("", ".exit_code", "; sys.exit(0)", "; 1 / 0"):
                        result = store.evaluate(f"{command}c.{method}('f'){use}")
                        self.assertEqual(result["type"], "error")
                        self.assertIn(f"not started: cli.sh(...).{method}('f'); add .run()", result["error"])
                    self.assertFalse(count.exists())
                    result = store.evaluate(f"{command}c.{method}('f').run()")
                    self.assertEqual(result["value"], 3)
                    result = store.evaluate(f"{command}c.{method}('f').capture().run().exit_code")
                    self.assertEqual(result["value"], 3)
                    self.assertEqual(count.read_text(), "x\nx\n")
                    result = store.evaluate(f"{command}c.{method}('f').run().stdout")
                    self.assertEqual(result["type"], "error")
                    self.assertEqual(count.read_text(), "x\nx\nx\n")

    def test_run_shows_only_the_stream_without_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = f"host.cd({tmp!r})\ncli.sh('-c', 'echo out; echo err >&2')"
            store = SessionStore.new_auto_approve()
            for chain, console in (
                (".tee('f')", ["err"]),
                (".stderr_to_file('f')", ["out"]),
                (".combined_to_file('f')", []),
                (".tee('f').stderr_tee('g')", []),
            ):
                self.assertEqual(store.evaluate(f"{command}{chain}.run()")["console"], console, chain)

    def test_output_with_stderr_file_preserves_binary_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = bytes(range(256)) + b"\r\n\xff"
            script = f"import sys; sys.stdout.buffer.write({payload!r}); sys.stderr.write('err'); sys.exit(9)"
            command = CommandBuilder(Session(cwd=Path(tmp)), sys.executable)("-c", script)
            code = command.output("out.bin").stderr_to_file("err.txt").run()

            self.assertEqual(code, 9)
            self.assertEqual(Path(tmp, "out.bin").read_bytes(), payload)
            self.assertEqual(Path(tmp, "err.txt").read_text(), "err")

    def test_command_builder_output_preserves_binary_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = b"\x1f\x8b\x08\x00\xff\r\nend"
            builder = CommandBuilder(Session(cwd=Path(tmp)), sys.executable)(
                "-c", f"import sys; sys.stdout.buffer.write({payload!r})"
            )
            result = builder.output("probe.gz").capture().run()
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(Path(tmp, "probe.gz").read_bytes(), payload)
            self.assertEqual(result.stdout, "\x1f\ufffd\x08\x00\ufffd\nend")

    def test_command_builder_output_grows_before_command_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            output_path = Path(tmp, "stdout.txt")
            release_path = Path(tmp, "release")
            results = []
            errors = []

            def run_command():
                try:
                    result = (
                        CommandBuilder(session, sys.executable)(
                            "-c",
                            "import pathlib, time\n"
                            "print('early', flush=True)\n"
                            "release = pathlib.Path('release')\n"
                            "while not release.exists():\n"
                            "    time.sleep(0.01)\n"
                            "print('late', flush=True)\n",
                        )
                        .output("stdout.txt")
                        .capture()
                        .run()
                    )
                    results.append(result)
                except BaseException as error:
                    errors.append(error)

            thread = threading.Thread(target=run_command, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if output_path.exists() and output_path.read_text() == "early\n":
                        break
                    time.sleep(0.01)

                self.assertTrue(output_path.exists())
                self.assertEqual(output_path.read_text(), "early\n")
                self.assertTrue(thread.is_alive())
            finally:
                release_path.touch()
                thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            if errors:
                raise errors[0]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].stdout, "early\nlate\n")
            self.assertEqual(output_path.read_text(), "early\nlate\n")

    def test_command_builder_capture_spills_output_beyond_limit_to_file(self):
        limit = 1024 * 1024
        line = "0123456789abcdef" * 4 + "\n"
        lines = 20 * limit // len(line)
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            command = CommandBuilder(session, sys.executable)(
                "-c",
                f"import sys\nsys.stdout.write({line!r} * {lines})",
            ).capture()
            with (
                mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", limit),
                mock.patch.object(command_io, "SPILL_DIR", Path(tmp)),
            ):
                tracemalloc.start()
                try:
                    result = command.run()
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()

            full = line * lines
            spill_paths = list(Path(tmp).glob("pyrun-stdout-*.log"))
            self.assertEqual(len(spill_paths), 1)
            self.assertEqual(spill_paths[0].read_text(), full)
            self.assertEqual(
                result.stdout,
                full[:limit]
                + f"\n[pyrun: stdout truncated to {limit} of {len(full)} characters; "
                f"full stdout: {spill_paths[0]}]\n",
            )
            self.assertLess(peak, 8 * limit)

    def test_command_builder_capture_stops_spill_file_at_spill_limit(self):
        limit = 1024
        spill_limit = 4096
        full = "y" * 10000
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            command = CommandBuilder(session, sys.executable)(
                "-c", f"import sys\nsys.stdout.write({full!r})"
            ).capture()
            with (
                mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", limit),
                mock.patch.object(command_io, "SPILL_LIMIT_CHARS", spill_limit),
                mock.patch.object(command_io, "SPILL_DIR", Path(tmp)),
            ):
                result = command.run()

            spill_paths = list(Path(tmp).glob("pyrun-stdout-*.log"))
            self.assertEqual(len(spill_paths), 1)
            self.assertEqual(spill_paths[0].read_text(), full[:spill_limit])
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(
                result.stdout,
                full[:limit]
                + f"\n[pyrun: stdout truncated to {limit} of {len(full)} characters; "
                f"first {spill_limit} characters of stdout: {spill_paths[0]}]\n",
            )

    def test_command_builder_capture_prunes_stale_spills_when_spilling(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_time = time.time() - 2 * 3600
            old_spill = tmp_path / "pyrun-stdout-old.log"
            old_spill.write_text("old stdout\n")
            os.utime(old_spill, (old_time, old_time))
            old_stderr_spill = tmp_path / "pyrun-stderr-old.log"
            old_stderr_spill.write_text("old stderr\n")
            os.utime(old_stderr_spill, (old_time, old_time))
            fresh_spill = tmp_path / "pyrun-stdout-fresh.log"
            fresh_spill.write_text("fresh\n")
            unrelated = tmp_path / "other.log"
            unrelated.write_text("unrelated\n")
            os.utime(unrelated, (old_time, old_time))

            session = Session(cwd=tmp_path)
            command = CommandBuilder(session, sys.executable)(
                "-c",
                "import sys\nsys.stdout.write('x' * 2048)",
            ).capture()
            with (
                mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", 1024),
                mock.patch.object(command_io, "SPILL_DIR", tmp_path),
            ):
                result = command.run()

            self.assertFalse(old_spill.exists())
            self.assertFalse(old_stderr_spill.exists())
            self.assertTrue(fresh_spill.exists())
            self.assertTrue(unrelated.exists())
            spill_paths = [
                path
                for path in tmp_path.glob("pyrun-stdout-*.log")
                if path != fresh_spill
            ]
            self.assertEqual(len(spill_paths), 1)
            self.assertEqual(spill_paths[0].read_text(), "x" * 2048)
            self.assertIn(str(spill_paths[0]), result.stdout)

    def test_command_builder_capture_preserves_old_in_use_spill_when_spilling(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            in_use_path = tmp_path / "pyrun-stdout-in-use.log"
            in_use_path.write_text("in use\n")
            old_time = time.time() - 2 * 3600
            os.utime(in_use_path, (old_time, old_time))

            in_use = runtime.StreamCapture("stdout")
            try:
                with (
                    mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", 8),
                    mock.patch.object(command_io, "SPILL_DIR", tmp_path),
                ):
                    in_use.add("x" * 9)
                self.assertIsNotNone(in_use.spill_path)
                assert in_use.spill_path is not None
                in_use_path = in_use.spill_path
                moved_path = tmp_path / "pyrun-stdout-in-use.log"
                in_use_path.replace(moved_path)
                in_use.spill_path = moved_path
                os.utime(moved_path, (old_time, old_time))

                session = Session(cwd=tmp_path)
                command = CommandBuilder(session, sys.executable)(
                    "-c",
                    "import sys\nsys.stdout.write('y' * 2048)",
                ).capture()
                with (
                    mock.patch.object(command_io, "CAPTURE_LIMIT_CHARS", 1024),
                    mock.patch.object(command_io, "SPILL_DIR", tmp_path),
                ):
                    result = command.run()
                    in_use.add("z")
            finally:
                in_use.close()

            self.assertTrue(moved_path.exists())
            self.assertEqual(moved_path.read_text(), "x" * 9 + "z")
            self.assertIn("y" * 1024, result.stdout)
            self.assertTrue(
                any(
                    path != moved_path
                    for path in tmp_path.glob("pyrun-stdout-*.log")
                )
            )

    def test_command_builder_tee_remains_completion_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            tee_path = Path(tmp, "tee.txt")
            release_path = Path(tmp, "release")
            results = []

            def run_command():
                results.append(
                    CommandBuilder(session, sys.executable)(
                        "-c",
                        "import pathlib, time\n"
                        "print('early', flush=True)\n"
                        "release = pathlib.Path('release')\n"
                        "while not release.exists():\n"
                        "    time.sleep(0.01)\n",
                    ).tee("tee.txt").capture().run()
                )

            thread = threading.Thread(target=run_command, daemon=True)
            thread.start()
            try:
                time.sleep(0.1)
                self.assertTrue(thread.is_alive())
                self.assertFalse(tee_path.exists())
            finally:
                release_path.touch()
                thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].stdout, "early\n")
            self.assertEqual(tee_path.read_text(), "early\n")

    def test_command_builder_tee_replaces_existing_output_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            result = (
                CommandBuilder(session, sys.executable)("-c", "print('out')")
                .output("unused.txt")
                .tee("tee.txt").capture().run()
            )

            self.assertFalse(Path(tmp, "unused.txt").exists())
            self.assertEqual(Path(tmp, "tee.txt").read_text(), "out\n")
            self.assertEqual(result.stdout, "out\n")

    def test_command_builder_stderr_file_helper_writes_its_file_at_completion_with_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            side_path = Path(tmp, "side.txt")
            stderr_path = Path(tmp, "stderr.txt")
            release_path = Path(tmp, "release")
            results = []

            def run_command():
                results.append(
                    CommandBuilder(session, sys.executable)(
                        "-c",
                        "import pathlib, sys, time\n"
                        "print('out', flush=True)\n"
                        "print('err', file=sys.stderr, flush=True)\n"
                        "release = pathlib.Path('release')\n"
                        "while not release.exists():\n"
                        "    time.sleep(0.01)\n",
                    )
                    .output("side.txt")
                    .stderr_to_file("stderr.txt").capture().run()
                )

            thread = threading.Thread(target=run_command, daemon=True)
            thread.start()
            try:
                time.sleep(0.1)
                self.assertTrue(thread.is_alive())
                self.assertFalse(stderr_path.exists())
            finally:
                release_path.touch()
                thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertEqual(results[0].stdout, "out\n")
            self.assertEqual(results[0].stderr, "err\n")
            self.assertEqual(side_path.read_text(), "out\n")
            self.assertEqual(stderr_path.read_text(), "err\n")

    def test_command_builder_combined_file_helper_writes_its_file_at_completion_with_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(cwd=Path(tmp))
            side_path = Path(tmp, "side.txt")
            combined_path = Path(tmp, "combined.txt")
            release_path = Path(tmp, "release")
            results = []

            def run_command():
                results.append(
                    CommandBuilder(session, sys.executable)(
                        "-c",
                        "import pathlib, sys, time\n"
                        "print('out', flush=True)\n"
                        "print('err', file=sys.stderr, flush=True)\n"
                        "release = pathlib.Path('release')\n"
                        "while not release.exists():\n"
                        "    time.sleep(0.01)\n",
                    )
                    .output("side.txt")
                    .combined_to_file("combined.txt").capture().run()
                )

            thread = threading.Thread(target=run_command, daemon=True)
            thread.start()
            try:
                time.sleep(0.1)
                self.assertTrue(thread.is_alive())
                self.assertFalse(combined_path.exists())
            finally:
                release_path.touch()
                thread.join(timeout=5)

            self.assertFalse(thread.is_alive())
            self.assertEqual(results[0].stdout, "out\nerr\n")
            self.assertEqual(side_path.read_text(), "out\nerr\n")
            self.assertEqual(combined_path.read_text(), "out\nerr\n")

    @unittest.skipUnless(Path("/dev/full").exists(), "/dev/full is required")
    def test_command_builder_output_write_failure_still_drains_child(self):
        builder = CommandBuilder(Session(), sys.executable)(
            "-c", "import sys; sys.stdout.write('x' * (2 * 1024 * 1024)); sys.stdout.flush()"
        )

        started_at = time.monotonic()
        with self.assertRaises(OSError) as raised:
            builder.output("/dev/full").capture().run(timeout=2)

        self.assertEqual(raised.exception.errno, 28)
        self.assertLess(time.monotonic() - started_at, 1)

    @unittest.skipUnless(Path("/dev/full").exists(), "/dev/full is required")
    def test_command_builder_shows_stderr_before_output_write_error(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        builder = CommandBuilder(Session(), sys.executable)(
            "-c",
            "import sys; print('out', flush=True); print('err', file=sys.stderr, flush=True)",
        ).output("/dev/full")

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(OSError):
                builder.run()

        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "err\n")

    def test_command_builder_timeout_is_not_masked_by_output_close_failure(self):
        class CloseFailingOutput:
            def write(self, content):
                return len(content)

            def flush(self):
                return None

            def close(self):
                raise OSError("close failed")

        builder = CommandBuilder(Session(), sys.executable)(
            "-c", "import time; time.sleep(1)"
        ).output("unused.txt")

        original_open = Path.open

        def open_path(path, *args, **kwargs):
            if path.name == "unused.txt":
                return CloseFailingOutput()
            return original_open(path, *args, **kwargs)

        Path.open = open_path
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                builder.capture().run(timeout=0.05)
        finally:
            Path.open = original_open

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_reads_output_before_command_finishes(self):
        session_name = f"pyrun-test-{os.getpid()}-read"
        try:
            handle = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import time; print('activation-code', flush=True); time.sleep(30)",
                )
                .tmux(session_name)
                .spawn()
            )

            output = handle.read(timeout=5)

            self.assertEqual(output, "activation-code\n")
            self.assertIsNone(handle.poll())
            self.assertTrue(handle.kill())
            self.assertNotEqual(handle.wait(timeout=5).exit_code, 0)
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_reuses_session_and_queues_commands(self):
        session_name = f"pyrun-test-{os.getpid()}-queue"
        try:
            first = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import time; print('first-start', flush=True); time.sleep(0.3); print('first-done')",
                )
                .tmux(session_name)
                .spawn()
            )
            second = (
                CommandBuilder(Session(), sys.executable)(
                    "-c", "print('second-done')"
                )
                .tmux(session_name)
                .spawn()
            )

            second_result = second.wait(timeout=5)
            first_result = first.wait(timeout=5)
            session_exists = subprocess.run(
                ["tmux", "has-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

            self.assertEqual(first_result.stdout, "first-start\nfirst-done\n")
            self.assertEqual(first_result.exit_code, 0)
            self.assertEqual(second_result.stdout, "second-done\n")
            self.assertEqual(second_result.exit_code, 0)
            self.assertEqual(session_exists.returncode, 0)
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_read_returns_only_new_output(self):
        session_name = f"pyrun-test-{os.getpid()}-incremental"
        try:
            handle = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import time; print('first', flush=True); time.sleep(1); print('second', flush=True); time.sleep(0.3)",
                )
                .tmux(session_name)
                .spawn()
            )

            first = handle.read(timeout=5)
            second = handle.read(timeout=5)

            self.assertEqual(first, "first\n")
            self.assertEqual(second, "second\n")
            self.assertEqual(handle.wait(timeout=5).stdout, "first\nsecond\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_kill_releases_queued_command(self):
        session_name = f"pyrun-test-{os.getpid()}-hard-kill"
        try:
            blocker = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); print('blocking', flush=True); time.sleep(30)",
                )
                .tmux(session_name)
                .spawn()
            )
            queued = (
                CommandBuilder(Session(), sys.executable)("-c", "print('released')")
                .tmux(session_name)
                .spawn()
            )
            self.assertEqual(blocker.read(timeout=5), "blocking\n")

            self.assertTrue(blocker.kill())

            self.assertNotEqual(blocker.wait(timeout=5).exit_code, 0)
            self.assertEqual(queued.wait(timeout=5).stdout, "released\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_recreates_killed_session(self):
        session_name = f"pyrun-test-{os.getpid()}-recreate"
        try:
            first = CommandBuilder(Session(), "printf")("first\\n").tmux(session_name).spawn()
            self.assertEqual(first.wait(timeout=5).stdout, "first\n")
            subprocess.run(["tmux", "kill-session", "-t", session_name], check=True)

            second = CommandBuilder(Session(), "printf")("second\\n").tmux(session_name).spawn()

            self.assertEqual(second.wait(timeout=5).stdout, "second\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_preserves_long_output_beyond_history(self):
        session_name = f"pyrun-test-{os.getpid()}-history"
        try:
            handle = (
                CommandBuilder(Session(), sys.executable)(
                    "-c", "for n in range(3000): print(f'line-{n}')"
                )
                .tmux(session_name)
                .spawn()
            )

            result = handle.wait(timeout=10)

            self.assertTrue(result.stdout.startswith("line-0\n"))
            self.assertTrue(result.stdout.endswith("line-2999\n"))
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_serializes_across_pyrun_processes(self):
        session_name = f"pyrun-test-{os.getpid()}-cross-process"
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp, "events.txt")
            script = """
import sys
from pathlib import Path
from pyrun.runtime import CommandBuilder, Session
name, label, events = sys.argv[1:]
code = "import sys, time; from pathlib import Path; path=Path(sys.argv[1]); label=sys.argv[2]; path.open('a').write(label + '-start\\\\n'); time.sleep(0.4); path.open('a').write(label + '-end\\\\n')"
CommandBuilder(Session(), sys.executable)("-c", code, events, label).tmux(name).spawn().wait(timeout=10)
"""
            try:
                first = subprocess.Popen(
                    [sys.executable, "-c", script, session_name, "a", str(events)],
                    cwd=ROOT,
                )
                second = subprocess.Popen(
                    [sys.executable, "-c", script, session_name, "b", str(events)],
                    cwd=ROOT,
                )
                self.assertEqual(first.wait(timeout=15), 0)
                self.assertEqual(second.wait(timeout=15), 0)

                lines = events.read_text().splitlines()

                self.assertIn(
                    lines,
                    [
                        ["a-start", "a-end", "b-start", "b-end"],
                        ["b-start", "b-end", "a-start", "a-end"],
                    ],
                )
            finally:
                subprocess.run(
                    ["tmux", "kill-session", "-t", session_name],
                    capture_output=True,
                    check=False,
                )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_waits_for_existing_busy_shell(self):
        session_name = f"pyrun-test-{os.getpid()}-busy-shell"
        try:
            subprocess.run(["tmux", "new-session", "-d", "-s", session_name], check=True)
            subprocess.run(
                [
                    "tmux",
                    "send-keys",
                    "-t",
                    session_name,
                    f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(1)'",
                    "Enter",
                ],
                check=True,
            )

            handle = CommandBuilder(Session(), "printf")("after-busy\\n").tmux(session_name).spawn()

            self.assertEqual(handle.wait(timeout=5).stdout, "after-busy\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_waits_for_command_after_owner_process_dies(self):
        session_name = f"pyrun-test-{os.getpid()}-owner-death"
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp, "events.txt")
            owner_script = """
import sys, time
from pyrun.runtime import CommandBuilder, Session
name, events = sys.argv[1:]
code = "import sys, time; from pathlib import Path; path=Path(sys.argv[1]); path.open('a').write('owner-start\\\\n'); time.sleep(1); path.open('a').write('owner-end\\\\n')"
CommandBuilder(Session(), sys.executable)("-c", code, events).tmux(name).spawn()
time.sleep(30)
"""
            next_script = """
import sys
from pyrun.runtime import CommandBuilder, Session
name, events = sys.argv[1:]
code = "import sys; from pathlib import Path; path=Path(sys.argv[1]); path.open('a').write('next-start\\\\n'); path.open('a').write('next-end\\\\n')"
result = CommandBuilder(Session(), sys.executable)("-c", code, events).tmux(name).spawn().wait(timeout=10)
raise SystemExit(0 if result.exit_code == 0 else 1)
"""
            try:
                owner = subprocess.Popen(
                    [sys.executable, "-c", owner_script, session_name, str(events)],
                    cwd=ROOT,
                )
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if events.exists() and "owner-start" in events.read_text():
                        break
                    time.sleep(0.05)
                else:
                    self.fail("owner command did not start")
                owner.terminate()
                owner.wait(timeout=5)

                queued = subprocess.run(
                    [sys.executable, "-c", next_script, session_name, str(events)],
                    cwd=ROOT,
                    timeout=15,
                    check=False,
                )

                self.assertEqual(queued.returncode, 0)
                self.assertEqual(
                    events.read_text().splitlines(),
                    ["owner-start", "owner-end", "next-start", "next-end"],
                )
            finally:
                subprocess.run(
                    ["tmux", "kill-session", "-t", session_name],
                    capture_output=True,
                    check=False,
                )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_preserves_split_utf8_output(self):
        session_name = f"pyrun-test-{os.getpid()}-utf8"
        try:
            handle = (
                CommandBuilder(Session(), sys.executable)(
                    "-c",
                    "import os, time; os.write(1, b'\\xe2'); time.sleep(0.2); os.write(1, b'\\x82\\xac\\n'); time.sleep(0.2)",
                )
                .tmux(session_name)
                .spawn()
            )

            self.assertEqual(handle.read(timeout=5), "€\n")
            self.assertEqual(handle.wait(timeout=5).stdout, "€\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_output_failure_does_not_block_queue(self):
        session_name = f"pyrun-test-{os.getpid()}-output-failure"
        with tempfile.TemporaryDirectory() as tmp:
            try:
                failed = (
                    CommandBuilder(Session(), "printf")("failed-output\\n")
                    .output(tmp)
                    .tmux(session_name)
                    .spawn()
                )
                queued = CommandBuilder(Session(), "printf")("queued\\n").tmux(session_name).spawn()

                failed_result = failed.wait(timeout=5)
                queued_result = queued.wait(timeout=5)

                self.assertIn("failed to write command output", failed_result.stderr)
                self.assertEqual(queued_result.stdout, "queued\n")
            finally:
                subprocess.run(
                    ["tmux", "kill-session", "-t", session_name],
                    capture_output=True,
                    check=False,
                )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_recovers_when_active_session_is_destroyed(self):
        session_name = f"pyrun-test-{os.getpid()}-active-destroy"
        try:
            active = (
                CommandBuilder(Session(), sys.executable)(
                    "-c", "import time; print('started', flush=True); time.sleep(30)"
                )
                .tmux(session_name)
                .spawn()
            )
            self.assertEqual(active.read(timeout=5), "started\n")
            subprocess.run(["tmux", "kill-session", "-t", session_name], check=True)

            self.assertNotEqual(active.wait(timeout=5).exit_code, 0)
            recovered = CommandBuilder(Session(), "printf")("recovered\\n").tmux(session_name).spawn()
            self.assertEqual(recovered.wait(timeout=5).stdout, "recovered\n")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_closing_the_active_pane_releases_the_queue(self):
        session_name = f"pyrun-test-{os.getpid()}-pane"
        try:
            active = (
                CommandBuilder(Session(), "sh")("-c", "echo started; sleep 20")
                .tmux(session_name)
                .spawn()
            )
            self.assertEqual(active.read(timeout=5), "started\n")
            pane_id = active.coordinator._pane_id
            subprocess.run(["tmux", "new-window", "-d", "-t", session_name], check=True)
            queued = CommandBuilder(Session(), "echo")("next").tmux(session_name).spawn()
            subprocess.run(["tmux", "kill-pane", "-t", pane_id], check=True)

            self.assertEqual(queued.wait(timeout=8).stdout, "next\n")
            self.assertNotEqual(active.poll(), 0)
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_read_returns_eof_on_a_completed_handle(self):
        session_name = f"pyrun-test-{os.getpid()}-eof"
        try:
            handle = CommandBuilder(Session(), "echo")("hi").tmux(session_name).spawn()
            handle.wait(timeout=5)
            self.assertEqual(handle.read(timeout=5), "hi\n")

            self.assertEqual(handle.read(timeout=0), "")
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_delivers_a_record_that_starts_with_a_separator(self):
        session_name = f"pyrun-test-{os.getpid()}-record"
        try:
            handle = (
                CommandBuilder(Session(), sys.executable)(
                    "-c", "import time; print(chr(30) + '{}', flush=True); time.sleep(30)"
                )
                .tmux(session_name)
                .spawn()
            )

            self.assertEqual(handle.read(timeout=5), "\x1e{}\n")
            handle.kill()
            handle.wait(timeout=5)
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    def test_command_builder_tmux_rejects_option_shaped_environment_names(self):
        with self.assertRaises(ValueError):
            (
                CommandBuilder(Session(), "printf")("safe\\n")
                .env("--split-string", "printf INJECTED")
                .tmux("pyrun-invalid-environment")
                .spawn()
            )

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_honors_cleared_environment(self):
        session_name = f"pyrun-test-{os.getpid()}-environment"
        key = "PYRUN_TMUX_PARENT_SENTINEL"
        old_value = os.environ.get(key)
        os.environ[key] = "parent"
        try:
            result = (
                CommandBuilder(Session(), sys.executable)(
                    "-c", f"import os; print(os.environ.get({key!r}))"
                )
                .env_clear()
                .env("ONLY_THIS", "present")
                .tmux(session_name)
                .spawn()
                .wait(timeout=5)
            )

            self.assertEqual(result.stdout, "None\n")
        finally:
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    def test_command_builder_tmux_name_is_serialized(self):
        value = self.eval("cli.command('python3').tmux('groundcover-auth')")["value"]

        self.assertEqual(value["tmux"], "groundcover-auth")

    @unittest.skipUnless(shutil.which("tmux"), "tmux is required")
    def test_command_builder_tmux_ignores_pre_exec_pane_shell_name(self):
        session_name = f"pyrun-test-{os.getpid()}-preexec"
        probe_calls = []

        def fake_pane_shell_name(self_, pane_id):
            # First probe lands before exec: tmux server child.
            # Afterwards the pane has exec'd its real shell.
            probe_calls.append(pane_id)
            if len(probe_calls) == 1:
                return "tmux: server"
            # Real shell name must match pane_current_command (zsh here).
            # Resolve it from the live pane once it has exec'd.
            live = subprocess.run(
                ["tmux", "display-message", "-p", "-t", pane_id, "#{pane_pid}"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if live.isdigit():
                try:
                    return Path(f"/proc/{live}/comm").read_text().strip()
                except OSError:
                    pass
            return "zsh"

        original = runtime.TmuxCommandCoordinator._pane_shell_name
        # Ensure a fresh session so @pyrun_shell starts unset.
        subprocess.run(
            ["tmux", "kill-session", "-t", session_name],
            capture_output=True,
            check=False,
        )
        try:
            with mock.patch.object(
                runtime.TmuxCommandCoordinator, "_pane_shell_name", fake_pane_shell_name
            ):
                handle = (
                    CommandBuilder(Session(), sys.executable)(
                        "-c", "print('preexec-ok')"
                    )
                    .tmux(session_name)
                    .spawn()
                )
                result = handle.wait(timeout=10)
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(result.stdout, "preexec-ok\n")
            stored = subprocess.run(
                ["tmux", "show-option", "-qv", "-t", session_name, "@pyrun_shell"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            self.assertTrue(probe_calls, "_pane_shell_name was never probed")
            self.assertNotEqual(stored, "tmux: server")
            self.assertNotEqual(stored, "tmux")
            self.assertTrue(stored)
        finally:
            subprocess.run(
                ["tmux", "kill-session", "-t", session_name],
                capture_output=True,
                check=False,
            )

    def test_command_builder_output_applies_to_spawn_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = CommandBuilder(Session(cwd=Path(tmp)), sys.executable)(
                "-c", r"import os; os.write(1, b'out\xff\r\n'); os.write(2, b'err\r\n')"
            )
            handle = command.output("out").spawn()
            self.assertEqual(handle.lines(timeout=5), ["out�"])
            self.assertEqual(handle.text(), "out�\n")
            self.assertEqual(handle.wait().stderr, "err\n")
            self.assertEqual(handle.wait().exit_code, 0)
            self.assertEqual(Path(tmp, "out").read_bytes(), b"out\xff\r\n")
            with self.assertRaisesRegex(ValueError, r"spawn\(\) writes only"):
                command.combined_to_file("combined").spawn()
            self.assertFalse(Path(tmp, "combined").exists())

    def test_command_builder_spawn_wait_text_json_and_kill(self):
        handle = CommandBuilder(Session(), sys.executable)(
            "-c",
            "import json; print(json.dumps({'ok': True}))",
        ).spawn()
        waited = handle.wait(timeout=5)
        text_handle = CommandBuilder(Session(), sys.executable)(
            "-c", "print('a'); print('b')"
        ).spawn()
        json_handle = CommandBuilder(Session(), sys.executable)(
            "-c", "import json; print(json.dumps({'n': 3}))"
        ).spawn()
        sleeper = CommandBuilder(Session(), sys.executable)(
            "-c", "import time; time.sleep(30)"
        ).spawn()
        killed = sleeper.kill()
        killed_result = sleeper.wait(timeout=5)

        self.assertGreater(handle.pid, 0)
        self.assertEqual(handle.program, sys.executable)
        self.assertEqual(waited.stdout, '{"ok": true}\n')
        self.assertEqual(waited.exit_code, 0)
        self.assertEqual(text_handle.text(timeout=5), "a\nb\n")
        self.assertEqual(json_handle.json(timeout=5), {"n": 3})
        self.assertTrue(killed)
        self.assertNotEqual(killed_result.exit_code, 0)

    def test_spawn_drains_pipes_and_writes_output_before_wait(self):
        code = (
            "import os, sys, time; os.write(1, b'start\\n'); "
            "sys.stderr.write('x' * 400000); sys.stderr.flush(); "
            "os.write(1, b'end\\n'); time.sleep(30)"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.log"
            handle = CommandBuilder(Session(), sys.executable)("-c", code).output(path).spawn()
            try:
                deadline = time.monotonic() + 10
                while path.read_bytes() != b"start\nend\n" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(path.read_bytes(), b"start\nend\n")
                self.assertIsNone(handle.process.poll())
            finally:
                handle.kill()
            result = handle.wait(timeout=5)

        self.assertEqual(result.stdout, "start\nend\n")
        self.assertEqual(len(result.stderr), 400000)

    def test_command_builder_run_accepts_timeout(self):
        result = CommandBuilder(Session(), sys.executable)(
            "-c",
            "print('done')",
        ).capture().run(timeout=5)

        self.assertEqual(result.stdout, "done\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_timeout_sets_default_run_timeout(self):
        result = CommandBuilder(Session(), sys.executable)(
            "-c",
            "print('done')",
        ).timeout(5).capture().run()

        self.assertEqual(result.stdout, "done\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_timeout_kills_process(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import time; time.sleep(30)",
            ).timeout(0.1).run()

    def test_command_builder_run_timeout_overrides_builder_timeout(self):
        result = CommandBuilder(Session(), sys.executable)(
            "-c",
            "print('done')",
        ).timeout(0.1).capture().run(timeout=5)

        self.assertEqual(result.stdout, "done\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_timeout_is_serialized(self):
        value = self.eval("cli.command('python3').timeout(5)")["value"]

        self.assertEqual(value["program"], "python3")
        self.assertEqual(value["timeout"], 5)

    def test_command_builder_output_is_serialized(self):
        value = self.eval("cli.command('python3').output('/tmp/result.txt')")["value"]

        self.assertEqual(value["output"], "/tmp/result.txt")

    def test_command_builder_capture_is_serialized(self):
        value = self.eval("cli.command('python3').capture()")["value"]

        self.assertTrue(value["capture"])

    def test_command_builder_spawn_wait_uses_builder_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import time; time.sleep(30)",
            ).timeout(0.1).spawn().wait()

    def test_command_builder_run_timeout_kills_process(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            CommandBuilder(Session(), sys.executable)(
                "-c",
                "import time; time.sleep(30)",
            ).run(timeout=0.1)

    def test_command_builder_does_not_parse_shell_syntax(self):
        result = CommandBuilder(Session(), sys.executable)(
            "-c",
            "import sys; print(sys.argv[1])",
            "hello; echo hacked",
        ).capture().run()

        self.assertEqual(result.stdout, "hello; echo hacked\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.exit_code, 0)

    def test_command_builder_stdin_from_builder_feeds_stdout_to_next_command(self):
        session = Session()
        producer = CommandBuilder(session, sys.executable)(
            "-c", "print('hello stream')"
        )
        consumer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; sys.stdout.write(sys.stdin.read().upper())",
        )

        result = consumer.stdin_from(producer).capture().run()

        self.assertEqual(result.stdout, "HELLO STREAM\n")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.upstream_results), 1)
        self.assertEqual(result.upstream_results[0].stdout, "hello stream\n")

    def test_command_builder_stdin_from_stream_can_feed_stderr(self):
        session = Session()
        producer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; print('ignored'); print('from stderr', file=sys.stderr)",
        )
        consumer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; sys.stdout.write(sys.stdin.read().title())",
        )

        result = consumer.stdin_from(producer.stderr_stream()).capture().run()

        self.assertEqual(result.stdout, "From Stderr\n")
        self.assertEqual(result.upstream_results[0].stderr, "from stderr\n")

    def test_command_builder_stdin_from_command_result_feeds_selected_stream(self):
        session = Session()
        source = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; print('out'); print('err', file=sys.stderr)",
        ).capture().run()
        consumer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; sys.stdout.write(sys.stdin.read() + '!')",
        )

        result = consumer.stdin_from(source, stream="stderr").capture().run()

        self.assertEqual(result.stdout, "err\n!")
        self.assertEqual(result.upstream_results[0].stderr, "err\n")

    def test_capture_on_a_result_points_to_already_captured_output(self):
        for code in (
            "cli.echo('a').pipe_to(cli.cat()).capture()",
            "r = cli.echo('a').capture().run()\nr.capture()",
        ):
            self.assertIn(
                "already captured: use cli.x().pipe_to(cli.y()).text() or cli.x().capture().run()",
                self.eval(code)["error"],
            )

    def test_command_builder_pipe_to_returns_downstream_with_upstream_nonzero_metadata(
        self,
    ):
        session = Session()
        producer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; print('still useful'); sys.exit(7)",
        )
        consumer = CommandBuilder(session, sys.executable)(
            "-c",
            "import sys; sys.stdout.write(sys.stdin.read().replace('useful', 'visible'))",
        )

        result = producer.pipe_to(consumer)

        self.assertEqual(result.stdout, "still visible\n")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.upstream_results), 1)
        self.assertEqual(result.upstream_results[0].exit_code, 7)

    def test_command_input_keeps_bytes_that_are_not_text(self):
        session = Session()
        data = b"\xff\x00\r\n\x80 end"
        producer = CommandBuilder(session, sys.executable)(
            "-c", f"import sys; sys.stdout.buffer.write({data!r})"
        )
        consumer = CommandBuilder(session, sys.executable)(
            "-c", "import sys; print(sys.stdin.buffer.read().hex())"
        )
        with tempfile.TemporaryDirectory() as directory:
            saved = Path(directory, "saved")
            saved.write_bytes(data)
            results = {
                "pipe_to": producer.pipe_to(consumer),
                "pipe_to with output file": producer.output(
                    Path(directory, "copy")
                ).pipe_to(consumer),
                "bytes": consumer.input(data).capture().run(),
                "stdin_file": consumer.stdin_file(saved).capture().run(),
            }

        for name, result in results.items():
            with self.subTest(name):
                self.assertEqual(result.stdout, data.hex() + "\n")

    def test_command_stream_serializes_from_session_evaluation(self):
        value = self.eval("cli.python3('-c', 'print(1)').stderr_stream()")["value"]

        self.assertEqual(value["stream"], "stderr")
        self.assertEqual(value["command"]["program"], "python3")

    def test_command_builder_returns_json_shape_from_session_evaluation(self):
        value = self.eval(
            "cli.echo('hello').in_('/tmp').env('X_TEST', '1').stdin_text('input')"
        )["value"]

        self.assertEqual(
            value,
            {
                "program": "echo",
                "args": ["hello"],
                "cwd": "/tmp",
                "env": {"X_TEST": "1"},
                "stdin": "input",
            },
        )

    def test_tool_command_wrappers_build_safe_commands(self):
        code = """
[
    tools.sudo(cli.echo('hello')),
    tools.browser.open('https://example.test'),
    tools.browser.snapshot({'name': 'main', 'full_page': True}),
    kubectl.get('pods', {'name': 'api', 'namespace': 'prod', 'selector': 'app=api'}),
    tools.github.pr_view(12, {'json': ['number', 'title']}),
    tools.github.prView(13),
    tools.tmux.open('pyrun-test'),
    tools.tmux.send('pyrun-test', 'echo hi'),
    tools.tmux.capture('pyrun-test'),
]
"""
        value = self.eval(code)["value"]

        self.assertEqual(value[0]["program"], "authsudo")
        self.assertEqual(value[0]["args"], ["echo", "hello"])
        self.assertEqual(
            value[1],
            {
                "program": "browser-cli",
                "args": ["open", "https://example.test"],
                "cwd": None,
                "env": {},
                "stdin": None,
            },
        )
        self.assertEqual(
            value[2]["args"], ["snapshot", "--name", "main", "--full-page"]
        )
        self.assertEqual(value[3]["program"], "kubectl")
        self.assertEqual(
            value[3]["args"],
            [
                "get",
                "pods",
                "api",
                "--namespace",
                "prod",
                "--selector",
                "app=api",
                "--output",
                "json",
            ],
        )
        self.assertEqual(
            value[4]["args"], ["pr", "view", "12", "--json", "number,title"]
        )
        self.assertEqual(value[5]["args"], ["pr", "view", "13"])
        self.assertEqual(value[6]["args"], ["new-session", "-d", "-s", "pyrun-test"])
        self.assertEqual(
            value[7]["args"], ["send-keys", "-t", "pyrun-test", "echo hi", "Enter"]
        )
        self.assertEqual(value[8]["args"], ["capture-pane", "-p", "-t", "pyrun-test"])

    def test_sudo_and_ssh_wrappers_preserve_builder_context(self):
        session = Session()
        producer = CommandBuilder(session, sys.executable)("-c", "print('input')")
        source = (
            CommandBuilder(session, "echo")("hello")
            .cwd("/tmp")
            .input(producer)
            .env("NAME", "value")
            .timeout(5)
            .output("result.txt")
        )

        sudo = Tools(session).sudo(source)
        ssh = Tools(session).ssh({"host": "server.test"}).run(source)

        for wrapped in (sudo, ssh):
            self.assertEqual(wrapped.working_dir, Path("/tmp"))
            self.assertEqual(wrapped.stdin_source, source.stdin_source)
            self.assertEqual(wrapped.env_overrides, {"NAME": "value"})
            self.assertEqual(wrapped.timeout_seconds, 5)
            self.assertEqual(wrapped.output_path, source.output_path)

    def test_powershell_uses_utf16le_encoded_command(self):
        value = self.eval(
            "tools.powershell('Write-Output café', {'executable': 'powershell'})"
        )["value"]

        self.assertEqual(value["program"], "powershell")
        self.assertEqual(value["args"][:2], ["-NoProfile", "-EncodedCommand"])
        encoded = value["args"][2]
        self.assertEqual(
            __import__("base64").b64decode(encoded).decode("utf-16le"),
            "Write-Output café",
        )

    def test_ssh_builds_sshpass_and_ssh_args_without_executing(self):
        code = """
remote = tools.ssh({'host': 'server.test', 'user': 'alice', 'port': 2222, 'password': 'secret'})
[
    remote.run(cli.echo('hello')),
    remote.cli('uptime'),
    remote.run(cli.echo('hello').env({'A': 'b'})),
]
"""
        value = self.eval(code)["value"]

        self.assertEqual(value[0]["env"], {"SSHPASS": "secret"})
        self.assertEqual(value[2]["env"], {"A": "b", "SSHPASS": "secret"})
        self.assertEqual(value[0]["program"], "sshpass")
        self.assertEqual(
            value[0]["args"],
            [
                "-e",
                "ssh",
                "-p",
                "2222",
                "alice@server.test",
                "--",
                "echo",
                "hello",
            ],
        )
        self.assertEqual(
            value[1]["args"],
            ["-e", "ssh", "-p", "2222", "alice@server.test", "--", "uptime"],
        )

    def test_ssh_without_password_runs_ssh_directly(self):
        value = self.eval(
            "tools.ssh({'host': 'server.test', 'port': 2222}).cli('uptime')"
        )["value"]

        self.assertEqual(value["program"], "ssh")
        self.assertEqual(value["args"], ["-p", "2222", "server.test", "--", "uptime"])

    def test_git_status_runs_in_temp_repo_and_commit_builder_validates_message(self):
        if not shutil.which("git"):
            self.skipTest("git unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                ["git", "init"], cwd=tmp, check=True, capture_output=True, text=True
            )
            Path(tmp, "note.txt").write_text("hello\n")
            status = self.eval(f"tools.git.status({{'cwd': {tmp!r}}})")["value"]
            builder = self.eval(
                f"tools.git.build_commit({{'subject': 'Add note', 'body_lines': ['Details'], 'paths': ['note.txt'], 'cwd': {tmp!r}, 'no_verify': True}})"
            )["value"]
            bad = self.eval("tools.git.build_commit({'subject': 'Bad\\nsubject'})")

        self.assertIn("##", status)
        self.assertIn("?? note.txt", status)
        self.assertEqual(builder["program"], "git")
        self.assertEqual(
            builder["args"], ["commit", "--file", "-", "--no-verify", "--", "note.txt"]
        )
        self.assertEqual(builder["stdin"], "Add note\n\nDetails\n")
        self.assertEqual(builder["cwd"], tmp)
        self.assertEqual(bad["type"], "error")
        self.assertIn("subject must be a single line", bad["error"])

    def test_fd_find_files_and_dirs_filter_from_session_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "src").mkdir()
            Path(tmp, "src", "app.py").write_text("print('hi')")
            Path(tmp, "src", "note.txt").write_text("note")
            Path(tmp, "src", ".secret.py").write_text("hidden")
            Path(tmp, ".hidden_dir").mkdir()
            Path(tmp, ".hidden_dir", "hidden.py").write_text("hidden")
            self.eval(f"host.cd({tmp!r})")
            py_files = self.eval(
                "fd.find('*.py', {'root': 'src', 'glob': True, 'extension': 'py'})"
            )["value"]
            hidden_files = self.eval("fd.find('*.py', {'glob': True, 'hidden': True})")[
                "value"
            ]
            files = self.eval("fd.files('src')")["value"]
            dirs = self.eval("fd.dirs('.')")["value"]
            absolute = self.eval(
                "fd.find('app.py', {'root': 'src', 'absolute_path': True})"
            )["value"]

        self.assertEqual(py_files, ["src/app.py"])
        self.assertEqual(
            hidden_files, [".hidden_dir/hidden.py", "src/.secret.py", "src/app.py"]
        )
        self.assertEqual(files, ["src/app.py", "src/note.txt"])
        self.assertEqual(dirs, ["src"])
        self.assertEqual(absolute, [str(Path(tmp, "src", "app.py"))])

    def test_rg_search_files_matches_and_json_use_session_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "src").mkdir()
            Path(tmp, "src", "alpha.txt").write_text("Hello world\nhello again\n")
            Path(tmp, "src", "beta.log").write_text("HELLO log\n")
            Path(tmp, "src", ".hidden.txt").write_text("hello hidden\n")
            self.eval(f"host.cd({tmp!r})")
            result = self.eval(
                "rg.search('hello', ['src'], {'ignore_case': True, 'glob': '*.txt', 'context': 1})"
            )["value"]
            fixed = self.eval("rg.search('Hello world', ['src'], {'fixed': True})")[
                "value"
            ]
            files = self.eval("rg.files('hello', ['src'], {'ignore_case': True})")[
                "value"
            ]
            matches = self.eval(
                "rg.matches('hello', ['src'], {'ignore_case': True, 'max_count': 1})"
            )["value"]
            json_rows = self.eval(
                "rg.search('hello', ['src'], {'ignore_case': True, 'json': True}).json()"
            )["value"]

        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(
            result["lines"],
            ["src/alpha.txt:1:Hello world", "src/alpha.txt:2:hello again"],
        )
        self.assertEqual(fixed["text"], "src/alpha.txt:1:Hello world\n")
        self.assertEqual(files, ["src/alpha.txt", "src/beta.log"])
        self.assertEqual(
            matches[0],
            {
                "path": "src/alpha.txt",
                "line_number": 1,
                "line": "Hello world",
                "submatches": [{"text": "Hello", "start": 0, "end": 5}],
            },
        )
        self.assertEqual(json_rows[0]["type"], "match")
        self.assertEqual(json_rows[0]["data"]["path"], "src/alpha.txt")

    def test_rg_context_adds_lines_without_changing_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "data").write_text(
                "pre\nhit\nmid\nhit\npost\nskip\npre\nhit\nend\n"
            )
            self.eval(f"host.cd({tmp!r})")
            result = self.eval("rg.search('hit', 'data', {'context': 1})")["value"]
            self.assertEqual(
                result["lines"],
                [
                    "data-1-pre",
                    "data:2:hit",
                    "data-3-mid",
                    "data:4:hit",
                    "data-5-post",
                    "--",
                    "data-7-pre",
                    "data:8:hit",
                    "data-9-end",
                ],
            )
            code = "rg.search('hit', 'data', {'context': 1, 'json': True, 'max_count': 1}).json()"
            rows = self.eval(code)["value"]
            self.assertEqual(
                [(r["type"], r["data"]["line"]) for r in rows],
                [
                    ("context", "pre"),
                    ("match", "hit"),
                    ("context", "mid"),
                ],
            )
            self.assertEqual(
                len(self.eval("rg.matches('hit', 'data', {'context': 1})")["value"]), 3
            )
            self.assertIn(
                "non-negative integer",
                self.eval("rg.search('hit', 'data', {'context': -1})")["error"],
            )
            self.assertEqual(
                self.eval("rg.search('missing', 'data', {'context': 1})")["value"][
                    "exit_code"
                ],
                1,
            )

    def test_sqlite_query_returns_dict_rows_and_resolves_relative_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.eval(f"host.cd({tmp!r})")
            create_result = self.eval(
                "sqlite.query('items.db', 'CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)')"
            )["value"]
            insert_result = self.eval(
                "sqlite.query('items.db', \"INSERT INTO items (name) VALUES ('apple'), ('pear')\")"
            )["value"]
            rows = self.eval(
                "sqlite.query('items.db', 'SELECT id, name FROM items ORDER BY id')"
            )["value"]
            database_exists = Path(tmp, "items.db").exists()

        self.assertEqual(create_result, {"rows_affected": -1})
        self.assertEqual(insert_result, {"rows_affected": 2})
        self.assertEqual(rows, [{"id": 1, "name": "apple"}, {"id": 2, "name": "pear"}])
        self.assertTrue(database_exists)

    def test_text_helpers_cover_lines_jsonl_csv_and_bytes(self):
        code = """
[
    text.lines('a\\nb\\nc', 2, 3),
    text.lines('a\\nb\\nc', 2),
    text.range('a\\nb\\nc', 2, 3),
    text.range('a\\nb\\nc', 2),
    text.line_count('a\\nb\\nc'),
    text.word_count(' one two  three '),
    text.head('a\\nb\\nc', 2),
    text.tail('a\\nb\\nc', 2),
    text.split_row('a,b,c', ','),
    text.split_words(' one two  three '),
    text.trim('  hi  '),
    text.trimmed('  hi  '),
    text.replace_text('one two one', 'one', 'ONE'),
    text.json('{"a": 1}'),
    text.json_lines('{"a":1}\\n{"a":2}\\n'),
    text.jsonl('{"a":1}\\n{"a":2}\\n'),
    text.lower('Hi'),
    text.upper('Hi'),
    text.chars('ab'),
    text.bytes_count('é'),
    text.byte_count('é'),
    text.byte_array('é'),
    text.csv([{'a': 1}, {'a': 2, 'b': 3}]),
    text.tsv([['a', 'b'], [1, 2]]),
    text.csv('a,b\\n1,2\\n'),
    text.tsv('a\\tb\\n1\\t2\\n'),
]
"""
        result = self.eval(code)["value"]

        self.assertEqual(result[0], ["b", "c"])
        self.assertEqual(result[1], ["b"])
        self.assertEqual(result[2], ["b", "c"])
        self.assertEqual(result[3], ["b"])
        self.assertEqual(
            result[4:22],
            [
                3,
                3,
                ["a", "b"],
                ["b", "c"],
                ["a", "b", "c"],
                ["one", "two", "three"],
                "hi",
                "hi",
                "ONE two ONE",
                {"a": 1},
                [{"a": 1}, {"a": 2}],
                [{"a": 1}, {"a": 2}],
                "hi",
                "HI",
                ["a", "b"],
                2,
                2,
                [195, 169],
            ],
        )
        self.assertEqual(result[22], "a,b\n1,\n2,3\n")
        self.assertEqual(result[23], "a\tb\n1\t2\n")
        self.assertEqual(result[24], [{"a": "1", "b": "2"}])
        self.assertEqual(result[25], [{"a": "1", "b": "2"}])

    def test_seq_helpers_cover_filters_projections_and_aggregates(self):
        code = """
rows = [
    {'name': 'apple', 'kind': 'fruit', 'count': 2, 'meta': {'rank': 3}},
    {'name': 'pear', 'kind': 'fruit', 'count': 4, 'meta': {'rank': 1}},
    {'name': 'kale', 'kind': 'veg', 'count': None, 'meta': {'rank': 2}},
]
[
    seq.containing(['alpha', 'beta'], 'alp'),
    seq.not_containing(['alpha', 'beta'], 'alp'),
    seq.starts_with(['alpha', 'beta'], 'be'),
    seq.ends_with(['alpha', 'beta'], 'ha'),
    seq.matching(['a1', 'b2'], r'\\d'),
    seq.not_matching(['a1', 'bb'], r'\\d'),
    seq.glob(['a.py', 'b.txt'], '*.py'),
    seq.not_glob(['a.py', 'b.txt'], '*.py'),
    seq.first(rows),
    seq.last(rows),
    seq.take([1, 2, 3], 2),
    seq.tail([1, 2, 3], 2),
    seq.tail([1, 2, 3], 0),
    seq.join_text(['a', 'b'], ','),
    seq.join_text(['a', 'b']),
    seq.unique(['a', 'b', 'a']),
    seq.compact([0, 1, None, '', 'x', False]),
    seq.default([None, '', 'ok', 0], 'fallback'),
    seq.default([], ['fallback']),
    seq.wrap([1, 2], 'id'),
    seq.enumerate(['a', 'b']),
    seq.is_empty([]),
    seq.is_not_empty([1]),
    seq.any([0, 2], 2),
    seq.all([2, 2], 2),
    seq.sum([1, '2', 'bad', None, 4.567]),
    seq.avg([1, '2', 'bad', None, 4.567]),
    seq.min([3, '1', 'bad', None, 2]),
    seq.max([3, '1', 'bad', None, 2]),
    seq.round([1, '2', 'bad', None, 4.567], 1),
    seq.lengths(['aa', [1, 2, 3]]),
    seq.lower(['A', 'B']),
    seq.upper(['a', 'b']),
    seq.sorted([3, 1, 2]),
    seq.reversed([1, 2, 3]),
    seq.get(rows, 'meta.rank'),
    seq.pluck(rows, 'name'),
    seq.values_of(rows, 'kind'),
    seq.select(rows, 'name', 'count'),
    seq.reject(rows, 'meta'),
    seq.where(rows, {'kind': 'fruit'}),
    seq.where(rows, lambda row: (row['count'] or 0) >= 3),
    seq.to_csv(seq.select(rows, 'name', 'kind')),
    seq.to_tsv([["name", "count"], ["apple", 2]]),
    seq.to_json_lines(seq.select(rows, 'name')),
]
"""
        result = self.eval(code)["value"]

        self.assertEqual(
            result[0:8],
            [
                ["alpha"],
                ["beta"],
                ["beta"],
                ["alpha"],
                ["a1", "b2"],
                ["bb"],
                ["a.py"],
                ["b.txt"],
            ],
        )
        self.assertEqual(
            result[8],
            {"name": "apple", "kind": "fruit", "count": 2, "meta": {"rank": 3}},
        )
        self.assertEqual(
            result[9],
            {"name": "kale", "kind": "veg", "count": None, "meta": {"rank": 2}},
        )
        self.assertEqual(
            result[10:21],
            [
                [1, 2],
                [2, 3],
                [],
                "a,b",
                "ab",
                ["a", "b"],
                [1, "x"],
                ["fallback", "fallback", "ok", 0],
                [],
                [{"id": 1}, {"id": 2}],
                [{"index": 0, "item": "a"}, {"index": 1, "item": "b"}],
            ],
        )
        self.assertEqual(result[21:26], [True, True, True, True, 7.567])
        self.assertAlmostEqual(result[26], 2.522333333333333)
        self.assertEqual(
            result[27:35],
            [
                1,
                3,
                [1, 2, None, None, 4.6],
                [2, 3],
                ["a", "b"],
                ["A", "B"],
                [1, 2, 3],
                [3, 2, 1],
            ],
        )
        self.assertEqual(result[35], [3, 1, 2])
        self.assertEqual(result[36], ["apple", "pear", "kale"])
        self.assertEqual(result[37], ["fruit", "fruit", "veg"])
        self.assertEqual(
            result[38],
            [
                {"name": "apple", "count": 2},
                {"name": "pear", "count": 4},
                {"name": "kale", "count": None},
            ],
        )
        self.assertEqual(
            result[39],
            [
                {"name": "apple", "kind": "fruit", "count": 2},
                {"name": "pear", "kind": "fruit", "count": 4},
                {"name": "kale", "kind": "veg", "count": None},
            ],
        )
        self.assertEqual([row["name"] for row in result[40]], ["apple", "pear"])
        self.assertEqual([row["name"] for row in result[41]], ["pear"])
        self.assertEqual(result[42], "name,kind\napple,fruit\npear,fruit\nkale,veg\n")
        self.assertEqual(result[43], "name\tcount\napple\t2\n")
        self.assertEqual(
            result[44], '{"name": "apple"}\n{"name": "pear"}\n{"name": "kale"}\n'
        )

    def test_obj_helpers_cover_projection_update_and_merge(self):
        code = """
item = {'name': 'apple', 'count': 2, 'meta': {'rank': 3}}
[
    obj.get(item, 'meta.rank'),
    obj.select(item, 'name', 'count'),
    obj.reject(item, 'meta'),
    obj.rename(item, {'name': 'label'}),
    obj.insert(item, 'fresh', True),
    obj.update(item, 'count', lambda value: value + 1),
    obj.update(item, 'count', 10),
    obj.merge(item, {'count': 5, 'color': 'red'}),
    obj.columns(item),
    obj.values(item),
    obj.entries(item),
    obj.items(item),
]
"""
        result = self.eval(code)["value"]

        self.assertEqual(result[0], 3)
        self.assertEqual(result[1], {"name": "apple", "count": 2})
        self.assertEqual(result[2], {"name": "apple", "count": 2})
        self.assertEqual(result[3], {"label": "apple", "count": 2, "meta": {"rank": 3}})
        self.assertEqual(
            result[4], {"name": "apple", "count": 2, "meta": {"rank": 3}, "fresh": True}
        )
        self.assertEqual(result[5], {"name": "apple", "count": 3, "meta": {"rank": 3}})
        self.assertEqual(result[6], {"name": "apple", "count": 10, "meta": {"rank": 3}})
        self.assertEqual(
            result[7],
            {"name": "apple", "count": 5, "meta": {"rank": 3}, "color": "red"},
        )
        self.assertEqual(result[8], ["name", "count", "meta"])
        self.assertEqual(result[9], ["apple", 2, {"rank": 3}])
        self.assertEqual(
            result[10], [["name", "apple"], ["count", 2], ["meta", {"rank": 3}]]
        )
        self.assertEqual(
            result[11], [["name", "apple"], ["count", 2], ["meta", {"rank": 3}]]
        )

    def test_hr_wrapper_dispatches_and_returns_json_values(self):
        code = """
[
    hr('a\\nb\\nc').lines(2, 3),
    hr([{'name': 'apple'}, {'name': 'pear'}]).select('name'),
    hr({'name': 'apple', 'count': 2}).select('name'),
    hr([1, 2, 3]).where(lambda value: value > 1).sum(),
]
"""
        result = self.eval(code)["value"]

        self.assertEqual(
            result,
            [["b", "c"], [{"name": "apple"}, {"name": "pear"}], {"name": "apple"}, 5],
        )

    def test_print_output_is_captured_as_console(self):
        result = self.eval("print('hello')\n7")

        self.assertEqual(result["value"], 7)
        self.assertEqual(result["console"], ["hello"])

    def test_error_shape(self):
        result = self.eval("1 / 0")

        self.assertEqual(result["type"], "error")
        self.assertEqual(result["executed"], "1 / 0")
        self.assertIn("division by zero", result["error"])


class LocalHttpHandler(BaseHTTPRequestHandler):
    last_request_headers = {}

    def do_GET(self):
        type(self).last_request_headers = dict(self.headers.items())
        if self.path == "/read-web-plain":
            body = b"alpha\nbeta\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path in {"/read-web", "/read-web-long", "/read-web-width"}:
            if self.path == "/read-web":
                body = (
                    b"<!doctype html><html><head><title>Reader page</title></head>"
                    b"<body><h1>Reader heading</h1>"
                    b'<p>Hello <a href="/next">linked world</a>.</p></body></html>'
                )
            elif self.path == "/read-web-long":
                body = b"<html><body><p>abcdefghij</p></body></html>"
            else:
                body = b"<html><body><p>one two three four five</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/json":
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Test", "yes")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')
            return
        if self.path == "/session":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {
                "shared": self.headers.get("X-Shared"),
                "override": self.headers.get("X-Override"),
                "path": self.path,
            }
            self.wfile.write(json.dumps(payload).encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"hello")

    def do_POST(self):
        self.send_json_echo()

    def do_PUT(self):
        self.send_json_echo()

    def do_PATCH(self):
        self.send_json_echo()

    def do_DELETE(self):
        self.send_response(204)
        self.send_header("X-Deleted", "yes")
        self.end_headers()

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("X-Head", "yes")
        self.end_headers()

    def send_json_echo(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        payload = {
            "method": self.command,
            "content_type": self.headers.get("Content-Type"),
            "body": body,
        }
        self.wfile.write(json.dumps(payload).encode())

    def log_message(self, format, *args):
        return


class ReadWebTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        LocalHttpHandler.last_request_headers = {}
        self.server = HTTPServer(("127.0.0.1", 0), LocalHttpHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def eval(self, code):
        return self.store.evaluate(code)

    def test_read_web_renders_html_with_links_and_browser_headers(self):
        url = f"{self.base_url}/read-web"
        result = self.eval(
            f"page = tools.read_web({url!r})\n"
            "[page.url, page.text, page.truncated]"
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"][0], url)
        self.assertIn("Reader heading", result["value"][1])
        self.assertIn("Hello [1]linked world.", result["value"][1])
        self.assertIn(f"[1] {self.base_url}/next", result["value"][1])
        self.assertNotIn("<h1>", result["value"][1])
        self.assertFalse(result["value"][2])
        self.assertIn("w3m", LocalHttpHandler.last_request_headers["User-Agent"])
        self.assertEqual(LocalHttpHandler.last_request_headers["Accept-Encoding"], "identity")

    def test_read_web_reads_plain_text_pages(self):
        url = f"{self.base_url}/read-web-plain"
        result = self.eval(
            f"page = tools.read_web({url!r})\n"
            "[page.text, page.truncated]"
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], ["alpha\nbeta\n", False])

    def test_read_web_truncates_output_at_max_chars(self):
        url = f"{self.base_url}/read-web-long"
        result = self.eval(
            f"page = tools.read_web({url!r}, {{'max_chars': 5}})\n"
            "[page.text, page.truncated]"
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], ["abcde", True])

    def test_read_web_wraps_text_at_requested_width(self):
        url = f"{self.base_url}/read-web-width"
        result = self.eval(
            f"tools.read_web({url!r}, {{'width': 10}}).text"
        )

        self.assertEqual(result["type"], "completed")
        self.assertEqual(result["value"], "one two\nthree\nfour five\n\n")


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.server = HTTPServer(("127.0.0.1", 0), LocalHttpHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def eval(self, code, session_id="default"):
        return self.store.evaluate(code, session_id=session_id)

    def test_http_timeout_option_stops_a_silent_server(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:
            url = f"http://127.0.0.1:{silent.getsockname()[1]}/"
            result = self.eval(f"http.get({url!r}, {{'timeout': 0.2}}).run()")

        self.assertEqual(result["type"], "error")
        self.assertIn("timed out", result["error"])

    def test_helpers_reject_unknown_option_names(self):
        cases = {
            "rg.search('x', ['.'], {'ignorecase': True})": "ignorecase",
            "fd.files('.', {'extention': 'py'})": "extention",
            f"http.get({self.base_url + '/json'!r}, {{'timeoutt': 1}})": "timeoutt",
            "http.session({'timeout': 1})": "timeout",
            "sqlite.query(':memory:', 'select 1', {'params': []})": "params",
            "kubectl.get('pods', {'ns': 'prod'})": "ns",
            "tools.ssh({'host': 'h', 'username': 'u'})": "username",
            "tools.powershell('1', {'exe': 'x'})": "exe",
            "tools.git.build_commit({'subject': 's', 'dir': '.'})": "dir",
            "tools.git.status({'dir': '.'})": "dir",
            "tools.file.replace('f', {'from': 'a', 'to': 'b', 'count': 1})": "count",
        }
        for code, name in cases.items():
            with self.subTest(code=code):
                result = self.eval(code)
                self.assertEqual(result["type"], "error")
                self.assertIn(f"option: {name} (supported:", result["error"])

    def test_http_get_run_text_json_bytes_and_headers(self):
        response = self.eval(f"http.get({self.base_url + '/json'!r}).run()")["value"]
        text = self.eval(f"http.get({self.base_url + '/text'!r}).text()")["value"]
        data = self.eval(f"http.get({self.base_url + '/json'!r}).json()")["value"]
        body_bytes = self.eval(f"http.get({self.base_url + '/text'!r}).bytes()")[
            "value"
        ]

        self.assertEqual(response["status"], 201)
        self.assertEqual(response["headers"]["X-Test"], "yes")
        self.assertEqual(
            response["body"], [123, 34, 111, 107, 34, 58, 32, 116, 114, 117, 101, 125]
        )
        self.assertEqual(text, "hello")
        self.assertEqual(data, {"ok": True})
        self.assertEqual(body_bytes, [104, 101, 108, 108, 111])

    def test_pending_approval_http_request_returns_needs_approval_without_request(self):
        store = SessionStore.pending_approval()
        result = store.evaluate(
            "http.post('http://127.0.0.1:9/blocked', {'json': {'a': 1}}).run()"
        )

        self.assertEqual(result["type"], "needs_approval")
        self.assertEqual(result["approval"]["tool"], "http.request")
        self.assertEqual(result["approval"]["args"]["method"], "POST")
        self.assertEqual(
            result["approval"]["args"]["url"], "http://127.0.0.1:9/blocked"
        )

    def test_pending_approval_http_to_file_returns_needs_approval_without_creating_path(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore.pending_approval()
            target = Path(tmp, "nested", "out.txt")
            result = store.evaluate(
                f"http.get('http://127.0.0.1:1/x').to_file({str(target)!r})"
            )

            self.assertEqual(result["type"], "needs_approval")
            self.assertEqual(result["approval"]["tool"], "http.request")
            self.assertEqual(result["approval"]["args"]["method"], "GET")
            self.assertEqual(result["approval"]["args"]["url"], "http://127.0.0.1:1/x")
            self.assertFalse(target.parent.exists())
            self.assertFalse(target.exists())

    def test_pending_approval_http_to_file_relative_path_uses_session_cwd_without_creating_path(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore.pending_approval()
            result = store.evaluate(
                f"host.cd({tmp!r})\nhttp.get('http://127.0.0.1:1/x').to_file('nested/out.txt')"
            )
            target = Path(tmp, "nested", "out.txt")

            self.assertEqual(result["type"], "needs_approval")
            self.assertEqual(result["approval"]["tool"], "http.request")
            self.assertFalse(target.parent.exists())
            self.assertFalse(target.exists())

    def test_http_to_file_relative_path_uses_session_cwd(self):
        process_cwd_target = Path.cwd() / "download.txt"
        process_cwd_target.unlink(missing_ok=True)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = self.eval(
                    f"host.cd({tmp!r})\nhttp.get({self.base_url + '/text'!r}).to_file('download.txt')"
                )["value"]
                target = Path(tmp, "download.txt")

                self.assertEqual(result, str(target))
                self.assertEqual(target.read_text(), "hello")
                self.assertFalse(process_cwd_target.exists())
        finally:
            process_cwd_target.unlink(missing_ok=True)

    def test_http_post_json_form_body_and_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp, "download.txt")
            json_echo = self.eval(
                f"http.post({self.base_url + '/echo'!r}, {{'json': {{'a': 1}}}}).json()"
            )["value"]
            form_echo = self.eval(
                f"http.post({self.base_url + '/echo'!r}, {{'form': {{'a': '1', 'b': 'two'}}}}).json()"
            )["value"]
            body_echo = self.eval(
                f"http.request('POST', {self.base_url + '/echo'!r}, {{'headers': {{'Content-Type': 'text/plain'}}, 'body': 'raw'}}).json()"
            )["value"]
            to_file = self.eval(
                f"http.get({self.base_url + '/text'!r}).to_file({str(target)!r})"
            )["value"]
            saved = target.read_text()

        self.assertEqual(
            json_echo,
            {"method": "POST", "content_type": "application/json", "body": '{"a": 1}'},
        )
        self.assertEqual(
            form_echo,
            {
                "method": "POST",
                "content_type": "application/x-www-form-urlencoded",
                "body": "a=1&b=two",
            },
        )
        self.assertEqual(
            body_echo, {"method": "POST", "content_type": "text/plain", "body": "raw"}
        )
        self.assertEqual(to_file, str(target))
        self.assertEqual(saved, "hello")

    def test_http_put_patch_and_delete_helpers(self):
        put_echo = self.eval(
            f"http.put({self.base_url + '/echo'!r}, {{'json': {{'a': 1}}}}).json()"
        )["value"]
        patch_echo = self.eval(
            f"http.patch({self.base_url + '/echo'!r}, {{'body': 'patched', 'headers': {{'Content-Type': 'text/plain'}}}}).json()"
        )["value"]
        deleted = self.eval(f"http.delete({self.base_url + '/resource'!r}).run()")[
            "value"
        ]

        self.assertEqual(
            put_echo,
            {"method": "PUT", "content_type": "application/json", "body": '{"a": 1}'},
        )
        self.assertEqual(
            patch_echo,
            {"method": "PATCH", "content_type": "text/plain", "body": "patched"},
        )
        self.assertEqual(deleted["status"], 204)
        self.assertEqual(deleted["headers"]["X-Deleted"], "yes")
        self.assertEqual(deleted["body"], [])

    def test_http_head_helper_returns_headers_without_body(self):
        response = self.eval(f"http.head({self.base_url + '/text'!r}).run()")["value"]

        self.assertEqual(response["status"], 200)
        self.assertEqual(response["headers"]["Content-Type"], "text/plain")
        self.assertEqual(response["headers"]["X-Head"], "yes")
        self.assertEqual(response["body"], [])

    def test_http_session_uses_base_url_and_overrides_headers(self):
        code = f"""
client = http.session({{'base_url': {self.base_url!r}, 'headers': {{'X-Shared': 'default', 'X-Override': 'session'}}}})
client.get('/session', {{'headers': {{'X-Override': 'request'}}}}).json()
"""
        data = self.eval(code)["value"]

        self.assertEqual(
            data, {"shared": "default", "override": "request", "path": "/session"}
        )


class JsonlRunnerTests(unittest.TestCase):
    def run_jsonl(self, requests):
        env = dict(os.environ)
        proc = subprocess.run(
            [sys.executable, "-m", "pyrun.jsonl"],
            input="".join(json.dumps(item) + "\n" for item in requests),
            text=True,
            capture_output=True,
            env=env,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_jsonl_persists_session_and_defaults_session_id(self):
        responses = self.run_jsonl(
            [
                {"session_id": "s", "code": "ctx.count = 10"},
                {"session_id": "s", "code": "ctx.count + 5"},
                {"code": "ctx.value = 'default'"},
                {"code": "ctx.value"},
            ]
        )

        self.assertEqual([item["type"] for item in responses], ["completed"] * 4)
        self.assertEqual(responses[1]["value"], 15)
        self.assertEqual(responses[3]["value"], "default")

    def test_jsonl_reports_errors(self):
        responses = self.run_jsonl([{"code": "missing_name"}])

        self.assertEqual(responses[0]["type"], "error")
        self.assertEqual(responses[0]["executed"], "missing_name")
        self.assertIn("missing_name", responses[0]["error"])


if __name__ == "__main__":
    unittest.main()
