"""Allow-listed local suite queue used by the Bench viewer page."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from evals.sandbox import check_tools


class BenchRefusal(ValueError):
    """A requested Bench action is outside the allowed queue contract."""


def load_presets(repo_root: str | Path) -> dict[str, dict[str, Any]]:
    """Load and validate the fixed Bench preset data from the repository."""
    root = Path(repo_root).resolve()
    path = root / "evals" / "bench_presets.json"
    document = json.loads(path.read_text())
    if document.get("schema_version") != 1 or not isinstance(document.get("presets"), list):
        raise ValueError("invalid Bench preset schema")
    result: dict[str, dict[str, Any]] = {}
    for item in document["presets"]:
        preset_id = item.get("id")
        fixtures = item.get("fixtures")
        if not isinstance(preset_id, str) or preset_id in result:
            raise ValueError("Bench preset ids must be unique strings")
        if not isinstance(item.get("label"), str) or not isinstance(fixtures, list) or not fixtures:
            raise ValueError(f"invalid Bench preset: {preset_id}")
        if not all(isinstance(fixture, str) for fixture in fixtures):
            raise ValueError(f"invalid fixtures for Bench preset: {preset_id}")
        for fixture in fixtures:
            resolved = (root / fixture).resolve()
            if not resolved.is_relative_to(root / "evals" / "tasks"):
                raise ValueError(f"Bench fixture is outside evals/tasks: {fixture}")
            if not resolved.is_dir() or not (
                (resolved / "acceptance.json").is_file()
                or (resolved / "task.json").is_file()
            ):
                raise ValueError(f"unknown Bench fixture: {fixture}")
        for field in ("attempts", "max_tokens", "timeout_seconds"):
            if not isinstance(item.get(field), int) or isinstance(item.get(field), bool) or item[field] < 1:
                raise ValueError(f"invalid Bench preset {preset_id}: {field}")
        result[preset_id] = dict(item)
    return result


class ProcessLauncher:
    """Launch and cancel an allow-listed suite process group."""

    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root).resolve()

    def launch(self, spec: Mapping[str, Any]) -> subprocess.Popen[str]:
        output_dir = Path(spec["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=False)
        log = (output_dir.parent / f"{output_dir.name}.log").open("w", encoding="utf-8")
        try:
            return subprocess.Popen(
                spec["argv"],
                cwd=self.repo_root,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        finally:
            log.close()

    def cancel(self, process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGINT)
        except ProcessLookupError:
            pass


class BenchRunController:
    """Serialize fixed suite presets against one resident endpoint slot."""

    def __init__(
        self,
        probe: Callable[[], Mapping[str, Any]],
        launcher: Any | None = None,
        *,
        repo_root: str | Path,
        presets: Mapping[str, Mapping[str, Any]] | None = None,
        output_root: str | Path | None = None,
        tool_check: Callable[[], object] | None = None,
        machine_id: Callable[[], str | None] | None = None,
    ) -> None:
        self.probe = probe
        self.machine_id = machine_id or (lambda: None)
        if tool_check is None:
            def tool_check() -> object:
                return check_tools(self.repo_root).raise_first_failure()
        self.tool_check = tool_check
        self.repo_root = Path(repo_root).resolve()
        self.launcher = launcher or ProcessLauncher(self.repo_root)
        self.presets = dict(presets or load_presets(self.repo_root))
        self.output_root = (
            Path(output_root) if output_root is not None else self.repo_root / "results" / "runs" / "bench"
        )
        if not self.output_root.is_absolute():
            self.output_root = self.repo_root / self.output_root
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._runs: list[dict[str, Any]] = []
        self._processes: dict[str, Any] = {}
        self._closed = False
        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()

    def _snapshot(self, run: dict[str, Any]) -> dict[str, Any]:
        started = run.get("started_monotonic")
        ended = run.get("finished_monotonic", time.monotonic())
        elapsed = round(max(0.0, ended - started), 1) if started is not None else None
        progress = self._progress(Path(run["output_dir"]))
        position = sum(item.get("state") in {"queued", "running"} for item in self._runs[:self._runs.index(run)])
        return {
            "id": run["id"],
            "preset_id": run["preset_id"],
            "label": run["label"],
            "setup_label": run.get("setup_label"),
            "state": run["state"],
            "created_at": run["created_at"],
            "started_at": run.get("started_at"),
            "finished_at": run.get("finished_at"),
            "elapsed_seconds": elapsed,
            "queue_position": position if run["state"] == "queued" else 0,
            "attempts_done": progress.get("attempts_done"),
            "attempts_total": run["attempts"] * len(run["fixtures"]),
            "tasks_done": progress.get("tasks_done"),
            "tasks_total": len(run["fixtures"]),
            "error": run.get("error"),
            "log_url": f"/run_logs/{run['id']}",
        }

    @staticmethod
    def _progress(output_dir: Path) -> dict[str, int]:
        summary_attempts = 0
        summary_tasks = 0
        summary_path = output_dir / "summary.json"
        if summary_path.is_file():
            try:
                summary = json.loads(summary_path.read_text())
                overall = summary.get("overall") or {}
                summary_attempts = int(overall.get("attempts") or 0)
                summary_tasks = int(summary.get("task_count") or len(summary.get("tasks") or []))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        marker_attempts = 0
        marker_tasks = 0
        for path in output_dir.glob(".bench-progress-*.status"):
            try:
                marker = json.loads(path.read_text())
                attempts = marker.get("attempts_done")
                if isinstance(attempts, int) and not isinstance(attempts, bool):
                    marker_attempts += max(0, attempts)
                if marker.get("state") == "complete":
                    marker_tasks += 1
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        return {
            "attempts_done": max(summary_attempts, marker_attempts),
            "tasks_done": max(summary_tasks, marker_tasks),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            runs = [self._snapshot(run) for run in self._runs]
        return {"runs": runs, "queue_depth": sum(run["state"] == "queued" for run in runs)}

    def queue(self, preset_id: str) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise BenchRefusal("run controller is shutting down")
        preset = self.presets.get(preset_id)
        if preset is None:
            raise BenchRefusal(f"unknown preset: {preset_id}")
        try:
            self.tool_check()
        except (RuntimeError, FileNotFoundError, OSError) as error:
            raise BenchRefusal(
                f"Can't run {preset['label']}: {str(error).rstrip('.')}. Run ./localgauge doctor to see every "
                "setup problem, then restart localgauge serve."
            ) from error
        endpoint = dict(self.probe())
        if not endpoint.get("reachable"):
            raise BenchRefusal(str(endpoint.get("reason") or "the server didn't answer"))
        if endpoint.get("slots") != 1:
            raise BenchRefusal(str(endpoint.get("reason") or "the server must take exactly 1 request at a time"))
        model = endpoint.get("model") or endpoint.get("alias")
        if not isinstance(model, str) or not model:
            raise BenchRefusal("the server didn't say which model is loaded")
        run_id = uuid.uuid4().hex
        output_dir = self.output_root / run_id
        argv = [
            sys.executable,
            "-m",
            "evals.run_suite",
            *preset["fixtures"],
            "--base-url",
            str(endpoint["base_url"]),
            "--model",
            model,
            "--attempts",
            str(preset["attempts"]),
            "--max-tokens",
            str(preset["max_tokens"]),
            "--timeout-seconds",
            str(preset["timeout_seconds"]),
            "--output-dir",
            str(output_dir),
        ]
        machine_id = self.machine_id()
        if machine_id:
            argv.extend(("--machine-id", machine_id))
        now = time.time()
        run = {
            "id": run_id,
            "preset_id": preset_id,
            "label": preset["label"],
            "setup_label": endpoint.get("setup_label"),
            "state": "queued",
            "created_at": now,
            "attempts": preset["attempts"],
            "fixtures": list(preset["fixtures"]),
            "output_dir": output_dir,
            "argv": argv,
        }
        with self._condition:
            if self._closed:
                raise BenchRefusal("run controller is shutting down")
            self._runs.append(run)
            self._condition.notify()
            snapshot = self._snapshot(run)
        return snapshot

    def stop(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = next((item for item in self._runs if item["id"] == run_id), None)
            if run is None:
                raise BenchRefusal(f"unknown run: {run_id}")
            if run["state"] != "running":
                raise BenchRefusal("only a running suite can be stopped")
            process = self._processes.get(run_id)
            if process is None:
                raise BenchRefusal("suite process is not started")
            run["state"] = "stopping"
            snapshot = self._snapshot(run)
        self.launcher.cancel(process)
        return snapshot

    def remove(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = next((item for item in self._runs if item["id"] == run_id), None)
            if run is None:
                raise BenchRefusal(f"unknown run: {run_id}")
            if run["state"] == "running" or run["state"] == "stopping":
                raise BenchRefusal("a running suite cannot be removed")
            if run["state"] != "queued":
                raise BenchRefusal("only a queued suite can be removed")
            self._runs.remove(run)
        return {"id": run_id, "removed": True}

    def shutdown(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            for run in self._runs:
                if run["state"] in {"queued", "running"}:
                    run["state"] = "stopping"
            processes = list(self._processes.values())
            self._condition.notify_all()
        for process in processes:
            self.launcher.cancel(process)

    @staticmethod
    def _start_failure(log_path: Path) -> str | None:
        """Extract the first failure line from a run log, if the log is readable."""
        try:
            data = log_path.read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, OSError):
            return None
        lines = data.splitlines()
        prefix = "suite stopped: "
        message = None
        for line in lines:
            if line.startswith(prefix):
                message = line[len(prefix):]
        if message is None:
            pattern = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception): ")
            for line in lines:
                if pattern.match(line):
                    message = line
        if message is None:
            for line in reversed(lines):
                if line.strip():
                    message = line
                    break
        if message is None:
            return None
        return message.strip()[:300]

    def log_text(self, run_id: str) -> str:
        with self._lock:
            run = next((item for item in self._runs if item["id"] == run_id), None)
            if run is None:
                raise BenchRefusal(f"unknown run: {run_id}")
            output_dir = Path(run["output_dir"])
            path = output_dir.parent / f"{output_dir.name}.log"
        try:
            data = path.read_bytes()
        except FileNotFoundError as error:
            raise BenchRefusal("run log is not available") from error
        return data[-256 * 1024 :].decode("utf-8", errors="replace")

    def _work(self) -> None:
        while True:
            with self._condition:
                run = next((item for item in self._runs if item["state"] == "queued"), None)
                while run is None and not self._closed:
                    self._condition.wait()
                    run = next((item for item in self._runs if item["state"] == "queued"), None)
                if self._closed:
                    return
                assert run is not None
                run["state"] = "running"
                run["started_at"] = time.time()
                run["started_monotonic"] = time.monotonic()
            with self._lock:
                if self._closed:
                    run["state"] = "stopped"
                    run["finished_at"] = time.time()
                    run["finished_monotonic"] = time.monotonic()
                    return
            returncode = 1
            try:
                process = self.launcher.launch(run)
                with self._lock:
                    self._processes[run["id"]] = process
                    shutdown_started = self._closed
                if shutdown_started:
                    self.launcher.cancel(process)
                try:
                    returncode = process.wait()
                except Exception:
                    self.launcher.cancel(process)
                    raise
            except Exception as error:  # noqa: BLE001 - worker must record launcher failures and continue
                with self._lock:
                    run["error"] = f"{type(error).__name__}: {error}"
            finally:
                with self._lock:
                    run["finished_at"] = time.time()
                    run["finished_monotonic"] = time.monotonic()
                    if run["state"] == "stopping":
                        run["state"] = "stopped"
                    elif returncode == 0:
                        run["state"] = "done"
                    else:
                        run["state"] = "failed"
                    if (
                        run["state"] == "failed"
                        and not run.get("error")
                        and self._progress(Path(run["output_dir"]))["attempts_done"] == 0
                    ):
                        output_dir = Path(run["output_dir"])
                        run["error"] = self._start_failure(output_dir.parent / f"{output_dir.name}.log")
                    self._processes.pop(run["id"], None)
