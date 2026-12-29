import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pyrun import command_io, jsonl

CAPTURE = "r = cli.command('/usr/bin/seq', '1000').capture().run()\n"


class SpillCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        for name, value in (("SPILL_DIR", self.directory), ("CAPTURE_LIMIT_CHARS", 1000)):
            patch = mock.patch.object(command_io, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def spills(self):
        return sorted(self.directory.glob("pyrun-stdout-*.log"))

    def evaluate(self, code):
        out = io.StringIO()
        jsonl.run_jsonl(io.StringIO(json.dumps({"code": code}) + "\n"), out, io.StringIO())
        return out.getvalue()

    def test_unseen_spill_is_deleted_when_the_evaluation_ends(self):
        reply = self.evaluate(CAPTURE + "print(len(r.stdout))")
        self.assertIn('"completed"', reply)
        self.assertEqual(self.spills(), [])

    def test_spill_stays_when_its_path_was_printed(self):
        reply = self.evaluate(CAPTURE + "print(r.stdout[-200:])")
        [path] = self.spills()
        self.assertIn(str(path), reply)
        self.assertTrue(path.read_text().endswith("1000\n"))

    def test_total_limit_deletes_the_oldest_finished_spills(self):
        with mock.patch.object(command_io, "SPILL_TOTAL_BYTES", 10_000):
            self.evaluate(f"for _ in range(8):\n    {CAPTURE}    print(r.stdout[-200:])")
        # `seq 1000` writes 3,893 bytes: two finished files fit, and the newest was written after the last check.
        self.assertEqual(len(self.spills()), 3)
