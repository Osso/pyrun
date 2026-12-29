import io
import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from pyrun.jsonl import create_pi_channel, run_jsonl


class FakePi:
    """Answers each batch of pi_request lines in reverse order, echoing ids."""

    def __init__(self, count, batch=None):
        request_read, request_write = os.pipe()
        reply_read, reply_write = os.pipe()
        self.python_stdout = os.fdopen(request_write, "w")
        self.python_stdin = os.fdopen(reply_read, "r")
        self._requests = os.fdopen(request_read, "r")
        self._replies = os.fdopen(reply_write, "w")
        self.count = count
        self.batch = batch or count
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        answered = 0
        while answered < self.count:
            size = min(self.batch, self.count - answered)
            batch = [json.loads(self._requests.readline()) for _ in range(size)]
            answered += size
            self._answer(reversed(batch))
        self._replies.write("NEXT-EVALUATION\n")
        self._replies.flush()

    def _answer(self, batch):
        for request in batch:
            if request["method"] == "fail":
                reply = {"id": request["id"], "error": "boom"}
            else:
                reply = {"id": request["id"], "result": request["params"]}
            self._replies.write(json.dumps(reply) + "\n")
            self._replies.flush()
            time.sleep(0.005)


class PiRequestChannelTest(unittest.TestCase):
    def test_concurrent_threads_each_get_their_own_reply(self):
        pi = FakePi(8, batch=4)
        request = create_pi_channel(pi.python_stdin, pi.python_stdout).request
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda n: request("echo", {"n": n}), range(8)))
        self.assertEqual(results, [{"n": n} for n in range(8)])
        self.assertEqual(pi.python_stdin.readline(), "NEXT-EVALUATION\n")

    def test_error_reply_raises_in_its_caller_only(self):
        pi = FakePi(2)
        request = create_pi_channel(pi.python_stdin, pi.python_stdout).request
        with ThreadPoolExecutor(2) as pool:
            ok = pool.submit(request, "echo", 1)
            time.sleep(0.05)
            failed = pool.submit(request, "fail", None)
            self.assertEqual(ok.result(), 1)
            with self.assertRaisesRegex(RuntimeError, "boom"):
                failed.result()

    def test_bridge_saved_from_a_finished_evaluation_is_refused(self):
        requests = "".join(
            json.dumps({"code": code, "pi_bridge": True}) + "\n"
            for code in ("ctx.saved = pi.agents", "ctx.saved.list()")
        )
        stdout = io.StringIO()
        run_jsonl(io.StringIO(requests), stdout, io.StringIO())
        events = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([event["type"] for event in events], ["completed", "error"])
        self.assertIn("finished evaluation", events[1]["error"])

    def test_reply_without_id_fails(self):
        request = create_pi_channel(
            io.StringIO('{"result":1}\n'), io.StringIO()
        ).request
        with self.assertRaisesRegex(RuntimeError, "no id"):
            request("echo", None)

    def test_closed_stream_fails(self):
        request = create_pi_channel(io.StringIO(""), io.StringIO()).request
        with self.assertRaisesRegex(RuntimeError, "stream ended"):
            request("echo", None)


if __name__ == "__main__":
    unittest.main()
