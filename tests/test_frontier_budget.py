import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class FrontierBudgetTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_blocks_a_second_completion_before_it_reaches_the_provider(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                del format, args

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / "budget.json"
                script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
                environment = os.environ.copy()
                environment.update({
                    "NODE_OPTIONS": f"--require={script}",
                    "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                    "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "1",
                })
                url = f"http://127.0.0.1:{server.server_port}/chat/completions"
                completed = subprocess.run(
                    [
                        "node", "-e",
                        (
                            "const run=async()=>{await fetch(process.argv[1],{method:'POST',body:'{}'});"
                            "try{await fetch(process.argv[1],{method:'POST',body:'{}'});}catch(e){process.stdout.write(e.message)}};run()"
                        ),
                        url,
                    ],
                    env=environment,
                    text=True,
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                document = json.loads(state.read_text())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("request budget exhausted", completed.stdout)
        self.assertEqual(requests, ["/chat/completions"])
        self.assertEqual(document["requests"], 1)
        self.assertEqual(document["blocked_attempts"], 1)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_removes_stale_budget_lock_before_reserving(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            lock = Path(f"{state}.lock")
            lock.write_text('{"pid":99999999,"token":"stale"}\n')
            script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
            environment = os.environ.copy()
            environment.update({
                "NODE_OPTIONS": f"--require={script}",
                "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "1",
            })
            completed = subprocess.run(
                ["node", "-e", "fetch('http://127.0.0.1:1/chat/completions',{method:'POST'}).catch(()=>{})"],
                env=environment,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(lock.exists())

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_ownerless_legacy_lock_requires_manual_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            lock = state.with_suffix(".json.lock")
            lock.touch()
            script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
            environment = {**os.environ, "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                           "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "2"}
            reserve = "require(process.argv[1]).reserveRequest();"
            # End the observed wait without racing a live owner or relying on timing.
            waiting = subprocess.run(
                ["node", "-e", "Atomics.wait = () => process.exit(42); " + reserve, script],
                env=environment, timeout=5,
            )
            self.assertEqual(waiting.returncode, 42)
            self.assertTrue(lock.exists())
            self.assertFalse(state.exists())
            lock.unlink()
            subprocess.run(["node", "-e", reserve, script], env=environment, check=True, timeout=5)
            self.assertEqual(json.loads(state.read_text())["requests"], 1)

    @unittest.skipUnless(shutil.which("node") and os.name == "posix", "Node and POSIX signals are required")
    def test_killed_owner_write_never_publishes_empty_or_garbage_lock(self):
        script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
        for partial in ("", "{bad json"):
            with self.subTest(partial=partial), tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / "budget.json"
                lock = Path(f"{state}.lock")
                environment = {**os.environ, "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                               "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "1"}
                reserve = "require(process.argv[1]).reserveRequest();"
                interrupted = subprocess.run(
                    ["node", "-e", """
const fs = require('node:fs');
const write = fs.writeFileSync;
fs.writeFileSync = (file, data, options) => {
    if (JSON.parse(data).pid !== process.pid) throw new Error('expected lock owner write');
    write(file, process.argv[2], options);
    process.kill(process.pid, 'SIGKILL');
};
""" + reserve, script, partial], env=environment, capture_output=True, timeout=5,
                )
                self.assertEqual(interrupted.returncode, -9, interrupted.stderr)
                self.assertFalse(lock.exists())
                subprocess.run(["node", "-e", reserve, script], env=environment, check=True, timeout=5)
                self.assertEqual(json.loads(state.read_text())["requests"], 1)
                self.assertFalse(lock.exists())

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_concurrent_processes_cannot_exceed_shared_limit(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                del format, args

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / "budget.json"
                script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
                environment = os.environ.copy()
                environment.update({
                    "NODE_OPTIONS": f"--require={script}",
                    "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                    "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "1",
                })
                url = f"http://127.0.0.1:{server.server_port}/chat/completions"
                processes = [
                    subprocess.Popen(
                        ["node", "-e", "fetch(process.argv[1],{method:'POST'}).catch(()=>{})", url],
                        env=environment,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    for _ in range(8)
                ]
                for process in processes:
                    self.assertEqual(process.wait(timeout=10), 0)
                document = json.loads(state.read_text())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(requests, ["/chat/completions"])
        self.assertEqual(document["requests"], 1)
        self.assertEqual(document["blocked_attempts"], 7)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_latches_connection_failure_before_a_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"
            environment = os.environ.copy()
            environment.update({
                "NODE_OPTIONS": f"--require={script}",
                "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "5",
            })
            completed = subprocess.run(
                [
                    "node", "-e",
                    (
                        "const run=async()=>{try{await fetch('http://127.0.0.1:1/chat/completions',{method:'POST'});}catch{} "
                        "try{await fetch('http://127.0.0.1:1/chat/completions',{method:'POST'});}catch(e){process.stdout.write(e.message)}};run()"
                    ),
                ],
                env=environment,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            document = json.loads(state.read_text())

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("connection failure latch", completed.stdout)
        self.assertEqual(document["requests"], 1)
        self.assertEqual(document["connection_failures"], 1)

    @unittest.skipUnless(shutil.which("node"), "Node is required")
    def test_role_limit_counts_from_the_run_start(self):
        script = Path(__file__).resolve().parents[1] / "bench" / "pi_frontier_budget.cjs"

        def reserve(state, start, times):
            environment = {**os.environ, "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(state),
                           "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": "150", "LOCALGAUGE_HOSTED_BUDGET_ROLE": "executor",
                           "LOCALGAUGE_HOSTED_ROLE_LIMIT": "2"}
            if start is not None:
                environment["LOCALGAUGE_HOSTED_ROLE_START"] = str(start)
            code = ("const b=require(process.argv[1]);let n=0;"
                    f"for(let i=0;i<{times};i++){{try{{b.reserveRequest();n++}}catch{{}}}}process.stdout.write(String(n))")
            done = subprocess.run(["node", "-e", code, str(script)], env=environment, text=True,
                                  capture_output=True, timeout=10, check=True)
            return int(done.stdout)

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "budget.json"
            used = {"requests": 7, "blocked_attempts": 0, "connection_failures": 0, "connection_failure": False,
                    "roles": {"executor": 7}}
            # Earlier runs on the same ledger used 7; this run may still send its own 2.
            state.write_text(json.dumps(used))
            self.assertEqual(reserve(state, 7, 3), 2)
            document = json.loads(state.read_text())
            self.assertEqual((document["requests"], document["roles"]["executor"], document["blocked_attempts"]),
                             (9, 9, 1))
            # Without a start, the count starts at zero, as before.
            state.write_text(json.dumps(used))
            self.assertEqual(reserve(state, None, 1), 0)
            for start in ("-1", "8", "x"):
                with self.subTest(start=start):
                    state.write_text(json.dumps(used))
                    self.assertEqual(reserve(state, start, 1), 0)
                    self.assertEqual(json.loads(state.read_text()), used)


if __name__ == "__main__":
    unittest.main()
