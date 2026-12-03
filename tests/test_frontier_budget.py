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
            lock.mkdir()
            import os as os_module
            os_module.utime(lock, (1, 1))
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


if __name__ == "__main__":
    unittest.main()
