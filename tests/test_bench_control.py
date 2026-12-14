import json
import threading
import unittest
from pathlib import Path
from unittest import mock

from evals.bench_control import (
    BenchRefusal,
    BenchRunController,
    ProcessLauncher,
    load_presets,
)


class _FakeProcess:
    def __init__(self):
        self.finished = threading.Event()
        self.returncode = None

    def wait(self, timeout=None):
        if not self.finished.wait(timeout):
            raise TimeoutError
        return self.returncode

    def finish(self, returncode=0):
        self.returncode = returncode
        self.finished.set()


class _FakeLauncher:
    def __init__(self):
        self.processes = []
        self.started = threading.Event()
        self.cancelled = []

    def launch(self, spec):
        process = _FakeProcess()
        self.processes.append((spec, process))
        self.started.set()
        return process

    def cancel(self, process):
        self.cancelled.append(process)
        process.finish(130)


class BenchControlTests(unittest.TestCase):
    def setUp(self):
        self.launcher = _FakeLauncher()
        self.endpoint_calls = 0
        self.endpoint = {
            "reachable": True,
            "slots": 1,
            "alias": "example/model:Q4_K_M",
            "context": 65536,
            "setup_id": "setup-1",
            "setup_label": "Example model 64K",
            "base_url": "http://127.0.0.1:9999/v1",
            "reason": None,
        }
        self.controller = BenchRunController(
            self.probe,
            self.launcher,
            repo_root=Path("."),
            presets=load_presets(Path(".")),
            output_root=Path("results/runs/bench-test"),
            tool_check=lambda: None,
        )

    def probe(self):
        self.endpoint_calls += 1
        return dict(self.endpoint)

    def wait_for_runs(self, predicate, timeout=2):
        finished = threading.Event()
        deadline = threading.get_ident(), timeout
        del deadline
        for _ in range(200):
            if predicate():
                finished.set()
                break
            threading.Event().wait(0.01)
        self.assertTrue(finished.is_set(), self.controller.status()["runs"])

    def test_real_launcher_keeps_fresh_suite_output_empty(self):
        with self.subTest("log outside output"):
            import tempfile

            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "runs" / "run-id"
                launcher = ProcessLauncher(root)
                process = mock.Mock()
                with mock.patch("evals.bench_control.subprocess.Popen", return_value=process) as popen:
                    self.assertIs(launcher.launch({"output_dir": output, "argv": ["python"]}), process)
                self.assertTrue(output.is_dir())
                self.assertEqual(list(output.iterdir()), [])
                self.assertTrue((output.parent / "run-id.log").is_file())
                self.assertEqual(popen.call_args.args[0], ["python"])

    def test_repo_presets_are_fixed_suite_runs(self):
        presets = load_presets(Path("."))

        self.assertEqual(set(presets), {"smoke", "polyglot-10", "real-repo-10", "route-10", "both"})
        for preset in presets.values():
            self.assertEqual(preset["max_tokens"], 8192)
            self.assertEqual(preset["timeout_seconds"], 900)
            self.assertTrue(preset["fixtures"])
            self.assertTrue(all("/" in fixture for fixture in preset["fixtures"]))

        self.assertEqual(presets["smoke"]["attempts"], 1)
        self.assertEqual(len(presets["smoke"]["fixtures"]), 1)
        # route-10 is the quick start's first policy: the real-repo-10 tasks, once each.
        self.assertEqual(presets["route-10"]["attempts"], 1)
        self.assertEqual(presets["route-10"]["fixtures"], presets["real-repo-10"]["fixtures"])
        for preset_id in ("polyglot-10", "real-repo-10", "both"):
            self.assertEqual(presets[preset_id]["attempts"], 3)

        self.assertEqual(len(presets["polyglot-10"]["fixtures"]), 10)
        self.assertEqual(len(presets["real-repo-10"]["fixtures"]), 10)
        self.assertEqual(len(presets["both"]["fixtures"]), 20)

    def test_queue_runs_in_order_and_reports_done(self):
        first = self.controller.queue("polyglot-10")
        second = self.controller.queue("real-repo-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)

        states = self.controller.status()["runs"]
        self.assertEqual(states[0]["id"], first["id"])
        self.assertEqual(states[0]["state"], "running")
        self.assertEqual(states[1]["id"], second["id"])
        self.assertEqual(states[1]["state"], "queued")

        self.launcher.processes[0][1].finish()
        self.wait_for_runs(lambda: len(self.launcher.processes) == 2)
        self.launcher.processes[1][1].finish()
        self.wait_for_runs(lambda: all(row["state"] == "done" for row in self.controller.status()["runs"]))

        self.assertEqual(len(self.launcher.processes), 2)
        self.assertIn("--attempts", self.launcher.processes[0][0]["argv"])
        self.assertNotIn("/arbitrary/path", self.launcher.processes[0][0]["argv"])

    def test_the_machine_label_is_passed_to_queued_suites(self):
        controller = BenchRunController(
            self.probe,
            self.launcher,
            repo_root=Path("."),
            presets=load_presets(Path(".")),
            output_root=Path("results/runs/bench-test"),
            tool_check=lambda: None,
            machine_id=lambda: "rtx-4060-ti-16gb",
        )
        self.addCleanup(controller.shutdown)

        controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)

        argv = self.launcher.processes[0][0]["argv"]
        self.assertEqual(argv[argv.index("--machine-id") + 1], "rtx-4060-ti-16gb")
        self.launcher.processes[0][1].finish()

    def test_no_machine_label_adds_no_flag(self):
        self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)

        self.assertNotIn("--machine-id", self.launcher.processes[0][0]["argv"])
        self.launcher.processes[0][1].finish()

    def test_serve_gives_bench_the_machine_label_from_the_settings_file(self):
        import os
        import tempfile

        from evals.serve import make_server
        from evals.viewer import ViewerIndex

        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.json"
            config.write_text(json.dumps({"schema_version": 1, "machine_id": "lab-box-1"}))
            index = ViewerIndex.from_paths([], repo_root=Path("."))
            with mock.patch.dict(os.environ, {"LOCALGAUGE_CONFIG": str(config)}):
                server = make_server(index, host="127.0.0.1", port=0, no_resident_check=True)
                try:
                    self.assertEqual(server.bench_controller.machine_id(), "lab-box-1")
                    config.write_text(json.dumps({"schema_version": 1}))
                    self.assertIsNone(server.bench_controller.machine_id())
                finally:
                    server.bench_controller.shutdown()
                    server.server_close()

    def test_stop_cancels_suite_without_another_model_server_call(self):
        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        endpoint_calls_before_stop = self.endpoint_calls

        stopped = self.controller.stop(run["id"])
        self.wait_for_runs(lambda: self.controller.status()["runs"][0]["state"] == "stopped")

        self.assertEqual(stopped["state"], "stopping")
        self.assertEqual(self.endpoint_calls, endpoint_calls_before_stop)
        self.assertEqual(self.launcher.cancelled, [self.launcher.processes[0][1]])

    def test_remove_discards_queued_run_but_refuses_running_run(self):
        first = self.controller.queue("polyglot-10")
        second = self.controller.queue("real-repo-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)

        with self.assertRaisesRegex(BenchRefusal, "running"):
            self.controller.remove(first["id"])
        removed = self.controller.remove(second["id"])

        self.assertEqual(removed["removed"], True)
        self.assertNotIn(second["id"], [row["id"] for row in self.controller.status()["runs"]])
        self.launcher.processes[0][1].finish()

    def test_unknown_setup_still_queues_against_its_reported_model(self):
        self.endpoint = {
            **self.endpoint,
            "setup_id": None,
            "setup_label": "Unknown model",
            "alias": "new/model:Q4",
        }

        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)

        self.assertEqual(run["state"], "queued")
        self.assertIn("new/model:Q4", self.launcher.processes[0][0]["argv"])
        self.launcher.processes[0][1].finish()

    def test_status_reads_partial_attempt_progress_from_runner_markers(self):
        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        spec, process = self.launcher.processes[0]
        Path(spec["output_dir"]).mkdir(parents=True, exist_ok=True)
        (Path(spec["output_dir"]) / ".bench-progress-go-alphametics.status").write_text(json.dumps({
            "fixture": "evals/tasks/polyglot/go-alphametics",
            "attempts_done": 2,
            "state": "running",
        }))

        status = self.controller.status()["runs"][0]

        self.assertEqual(status["id"], run["id"])
        self.assertEqual(status["attempts_done"], 2)
        self.assertEqual(status["attempts_total"], 30)
        process.finish()

    def test_shutdown_cancels_a_running_suite_process_group(self):
        self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        process = self.launcher.processes[0][1]

        self.controller.shutdown()

        self.wait_for_runs(lambda: self.controller.status()["runs"][0]["state"] == "stopped")
        self.assertEqual(self.launcher.cancelled, [process])

    def test_shutdown_cancels_process_launched_during_shutdown_race(self):
        entered = threading.Event()
        release = threading.Event()
        process = _FakeProcess()
        cancelled = []
        class BlockingLauncher:
            def launch(self, _spec):
                entered.set()
                release.wait(2)
                return process
            def cancel(self, launched):
                cancelled.append(launched)
                launched.finish(130)

        controller = BenchRunController(
            self.probe,
            BlockingLauncher(),
            repo_root=Path("."),
            presets=load_presets(Path(".")),
            output_root=Path("results/runs/bench-race-test"),
            tool_check=lambda: None,
        )
        controller.queue("polyglot-10")
        self.assertTrue(entered.wait(1))

        controller.shutdown()
        release.set()
        self.wait_for_runs(lambda: controller.status()["runs"][0]["state"] == "stopped")

        self.assertEqual(cancelled, [process])

    def test_log_is_read_only_from_the_controller_owned_run_directory(self):
        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        spec, process = self.launcher.processes[0]
        output_dir = Path(spec["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir.parent / f"{output_dir.name}.log").write_text("suite output\n")

        self.assertEqual(self.controller.log_text(run["id"]), "suite output\n")
        with self.assertRaisesRegex(BenchRefusal, "unknown run"):
            self.controller.log_text("../../outside")
        process.finish()

    def test_elapsed_time_freezes_after_a_run_finishes(self):
        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        self.launcher.processes[0][1].finish()
        self.wait_for_runs(lambda: self.controller.status()["runs"][0]["state"] == "done")
        first = self.controller.status()["runs"][0]["elapsed_seconds"]
        threading.Event().wait(0.12)
        second = self.controller.status()["runs"][0]["elapsed_seconds"]

        self.assertEqual(first, second)
        self.assertIsNotNone(first)
        self.assertEqual(run["id"], self.controller.status()["runs"][0]["id"])

    def test_failed_process_is_reported_without_blocking_next_run(self):
        self.controller.queue("polyglot-10")
        self.controller.queue("real-repo-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        self.launcher.processes[0][1].finish(2)
        self.wait_for_runs(lambda: len(self.launcher.processes) == 2)

        self.assertEqual(self.controller.status()["runs"][0]["state"], "failed")
        self.assertEqual(self.controller.status()["runs"][1]["state"], "running")
        self.launcher.processes[1][1].finish()

    def test_queue_records_start_failure_from_log(self):
        import tempfile

        launcher = _FakeLauncher()
        with tempfile.TemporaryDirectory() as temporary:
            controller = BenchRunController(
                self.probe,
                launcher,
                repo_root=Path("."),
                presets=load_presets(Path(".")),
                output_root=Path(temporary),
                tool_check=lambda: None,
            )
            controller.queue("polyglot-10")
            self.wait_for_runs(lambda: len(launcher.processes) == 1)
            spec, process = launcher.processes[0]
            output_dir = Path(spec["output_dir"])
            (output_dir.parent / f"{output_dir.name}.log").write_text(
                "\n".join(
                    [
                        "Traceback (most recent call last):",
                        '  File "x.py", line 1',
                        "RuntimeError: pytest package pytest was not found",
                        "suite stopped: RuntimeError: pytest package pytest was not found",
                        "",
                    ]
                )
            )
            process.finish(2)
            self.wait_for_runs(lambda: controller.status()["runs"][0]["state"] == "failed")
            self.assertEqual(
                controller.status()["runs"][0]["error"],
                "RuntimeError: pytest package pytest was not found",
            )

    def test_start_failure_reads_log_lines(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "run.log"
            path.write_text("starting\nValueError: bad input\n")
            self.assertEqual(BenchRunController._start_failure(path), "ValueError: bad input")
            self.assertIsNone(BenchRunController._start_failure(Path(temporary) / "missing.log"))

    def test_queue_refuses_unreachable_endpoint_unknown_preset_and_non_single_slot(self):
        with self.assertRaisesRegex(BenchRefusal, "unknown preset"):
            self.controller.queue("../anything")

        self.endpoint = {**self.endpoint, "reachable": False, "reason": "endpoint unreachable"}
        with self.assertRaisesRegex(BenchRefusal, "unreachable"):
            self.controller.queue("polyglot-10")

        self.endpoint = {**self.endpoint, "reachable": True, "slots": 2, "reason": "requires exactly 1 slot"}
        with self.assertRaisesRegex(BenchRefusal, "exactly 1 slot"):
            self.controller.queue("polyglot-10")

        self.assertEqual(self.launcher.processes, [])

    def test_queue_refuses_when_tool_check_fails(self):
        def missing_pytest():
            raise RuntimeError("pytest package pytest was not found")

        controller = BenchRunController(
            self.probe,
            self.launcher,
            repo_root=Path("."),
            presets=load_presets(Path(".")),
            output_root=Path("results/runs/bench-toolcheck-test"),
            tool_check=missing_pytest,
        )

        with self.assertRaises(BenchRefusal) as caught:
            controller.queue("polyglot-10")

        self.assertIn("pytest package pytest was not found", str(caught.exception))
        self.assertEqual(controller.status()["runs"], [])
        self.assertEqual(self.launcher.processes, [])
        self.assertEqual(self.endpoint_calls, 0)

    def test_queue_survives_status_reads_but_not_controller_restart(self):
        run = self.controller.queue("polyglot-10")
        self.wait_for_runs(lambda: len(self.launcher.processes) == 1)
        self.controller.status()
        self.controller.status()
        self.assertEqual([row["id"] for row in self.controller.status()["runs"]], [run["id"]])

        restarted = BenchRunController(
            self.probe,
            self.launcher,
            repo_root=Path("."),
            presets=load_presets(Path(".")),
            output_root=Path("results/runs/bench-test"),
            tool_check=lambda: None,
        )
        self.assertEqual(restarted.status()["runs"], [])

        self.launcher.processes[0][1].finish()


if __name__ == "__main__":
    unittest.main()
