"""Private run orchestration around the existing Localgauge runners."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from bench.metrics import extract_metrics
from bench.remote import RemoteRun
from bench.remote_tunnel import EndpointGenerationChanged
from bench.run import direct_completion
from bench.serving import ServingAdapter, serving_adapter
from bench.speed_probe import build_probe_prompt
from scripts.remote.paging_probe import phase_delta

LOCAL_HEADROOM_CHECK = "local-headroom-check.json"


def snapshot_interval_seconds(before: dict[str, Any], after: dict[str, Any]) -> float:
    """Measure the actual counter interval between two paging snapshots."""
    start = datetime.fromisoformat(str(before.get("captured_at") or "").replace("Z", "+00:00"))
    end = datetime.fromisoformat(str(after.get("captured_at") or "").replace("Z", "+00:00"))
    duration = (end - start).total_seconds()
    if duration <= 0:
        raise ValueError("paging snapshot interval must be positive")
    return duration


def residency_probe(
    operation: Callable[[bool], dict[str, Any]],
    *,
    snapshot: Callable[[], dict[str, Any]],
    adapter: ServingAdapter | None = None,
) -> list[dict[str, Any]]:
    """Run one cold, one warm and three measured warm repeats with paging deltas."""
    phases = (
        ("cold", False),
        ("warm", True),
        ("warm_repeat_1", True),
        ("warm_repeat_2", True),
        ("warm_repeat_3", True),
    )
    records: list[dict[str, Any]] = []
    before = snapshot()
    for phase, cache_prompt in phases:
        measured = operation(cache_prompt)
        after = snapshot()
        duration = snapshot_interval_seconds(before, after)
        records.append({
            "phase": phase,
            "cache_prompt": cache_prompt,
            "metrics": extract_metrics(
                measured["payload"],
                wall_seconds=measured.get("wall_seconds"),
                ttft_seconds=measured.get("ttft_seconds"),
                adapter=adapter,
            ),
            "payload": measured["payload"],
            "paging": phase_delta(
                before,
                after,
                duration_seconds=duration,
                platform=str(after.get("platform") or ""),
            ),
        })
        before = after
    return records


def collect_idle_residency_baseline(
    requests: Sequence[dict[str, Any]],
    *,
    snapshot: Callable[[], dict[str, Any]],
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[dict[str, Any]]:
    """Measure three idle windows matched to the observed warm-repeat durations."""
    repeats = [request for request in requests if str(request.get("phase") or "").startswith("warm_repeat_")]
    if len(repeats) != 3:
        raise ValueError("three warm repeats are required before measuring idle baseline")
    records: list[dict[str, Any]] = []
    before_started = monotonic()
    before = snapshot()
    for index, repeat in enumerate(repeats, start=1):
        target = ((repeat.get("paging") or {}).get("duration_seconds"))
        if not isinstance(target, (int, float)) or isinstance(target, bool) or target <= 0:
            raise ValueError(f"warm repeat {index} duration is missing or invalid")
        target_seconds = float(target)
        remaining = max(0.0, target_seconds - (monotonic() - before_started))
        sleep(remaining)
        after_started = monotonic()
        after = snapshot()
        paging = phase_delta(
            before,
            after,
            duration_seconds=snapshot_interval_seconds(before, after),
            platform=str(after.get("platform") or ""),
        )
        paging["target_duration_seconds"] = target_seconds
        records.append({"phase": f"idle_baseline_{index}", "paging": paging})
        before = after
        before_started = after_started
    return records


def paging_delta_from_timestamps(start: dict[str, Any], end: dict[str, Any]) -> dict[str, Any]:
    """Calculate a paging window directly from its measured snapshot interval."""
    return phase_delta(
        start,
        end,
        duration_seconds=snapshot_interval_seconds(start, end),
        platform=str(end.get("platform") or ""),
    )


def run_residency_step(
    run: RemoteRun,
    endpoint: Any,
    *,
    snapshot: Callable[[], dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run the prompt's fixed five-request residency sequence through a remote tunnel."""
    endpoint.assert_unchanged()
    prompt = build_probe_prompt(5000, "m6-residency")
    api_key = run.key_path.read_text(encoding="utf-8")

    def operation(cache_prompt: bool) -> dict[str, Any]:
        return direct_completion(
            endpoint.base_url,
            run.plan.document["server"]["model_alias"],
            prompt,
            api_key=api_key,
            max_tokens=int(run.plan.document["speed"]["max_tokens"]),
            temperature=0.0,
            cache_prompt=cache_prompt,
        )

    runtime = run.plan.document.get("runtime") or {}
    adapter = serving_adapter(
        runtime.get("adapter") or (
            "omlx-v1" if runtime.get("engine") == "omlx" else "llama-v1"
        ),
        model=run.plan.document["server"]["model_alias"],
        version=run.plan.document["runtime"]["build"],
        capacity=1,
    )
    requests = residency_probe(operation, snapshot=snapshot, adapter=adapter)
    idle_baseline = collect_idle_residency_baseline(requests, snapshot=snapshot)
    endpoint.assert_unchanged()
    return requests, idle_baseline


def runner_environment(run: RemoteRun, *, require_writable_runtime: bool = False) -> dict[str, str]:
    """Return a host process environment containing the one per-run key."""
    environment = os.environ.copy()
    environment.pop("PI_LOCAL_SAMPLING_PARAMS", None)
    environment["LOCALGAUGE_REMOTE_API_KEY"] = run.key_path.read_text(encoding="utf-8")
    runtime = run.plan.document.get("runtime") or {}
    environment["LOCALGAUGE_SERVING_ADAPTER"] = (
        "omlx-v1" if runtime.get("engine") == "omlx" else "llama-v1"
    )
    if runtime.get("engine") == "omlx":
        environment.update({
            "LOCALGAUGE_SERVING_ADAPTER": "omlx-v1",
            "LOCALGAUGE_SERVING_MODEL": run.plan.document["server"]["model_alias"],
            "LOCALGAUGE_SERVING_VERSION": runtime["build"],
            "LOCALGAUGE_SERVING_CAPACITY": "1",
            "PI_LOCAL_SAMPLING_PARAMS": json.dumps({"enable_thinking": False}),
        })
    if require_writable_runtime:
        if run.plan.document["runtime"].get("engine") == "omlx":
            scratch = run.run_dir / "coding-scratch"
            scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
            environment["XDG_RUNTIME_DIR"] = str(scratch)
        elif run.plan.document["machine"]["backend"] == "metal":
            runtime = environment.get("XDG_RUNTIME_DIR")
            if not runtime or not os.access(runtime, os.W_OK):
                candidate = f"/run/user/{os.getuid()}"
                if not os.access(candidate, os.W_OK):
                    raise RuntimeError("Metal coding requires a writable local runtime directory")
                environment["XDG_RUNTIME_DIR"] = candidate
    return environment


def _private_scratch_arguments(run: RemoteRun) -> tuple[str, ...]:
    """Keep oMLX attempt folders inside the private run directory."""
    if run.plan.document["runtime"].get("engine") != "omlx":
        return ()
    return ("--scratch-dir", str(run.run_dir / "coding-scratch"))


def _local_headroom_arguments(run: RemoteRun) -> tuple[str, ...]:
    """Sample this machine during the suite, and pass on an override of the check before it."""
    check = run.run_dir / LOCAL_HEADROOM_CHECK
    overridden = check.is_file() and json.loads(check.read_text()).get("override_used")
    return ("--local-headroom", *(("--local-headroom-overridden",) if overridden else ()))


def bind_output_generation(output_dir: Path, fingerprint: dict[str, Any]) -> None:
    """Bind a checkpoint directory to one observed endpoint generation."""
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (output_dir / ".endpoint-invalid").is_file():
        raise RuntimeError("coding checkpoint was invalidated by an endpoint change")
    path = output_dir / "endpoint-generation.json"
    if path.is_file():
        previous = json.loads(path.read_text())
        if previous.get("sha256") != fingerprint.get("sha256"):
            (output_dir / ".endpoint-invalid").write_text("endpoint generation changed\n")
            raise RuntimeError("coding checkpoint endpoint generation mismatch")
        return
    path.write_text(json.dumps(fingerprint, indent=2, sort_keys=True) + "\n")
    path.chmod(0o600)


def _checkpoint_is_complete(path: Path) -> bool:
    if not path.is_file():
        return False
    document = json.loads(path.read_text())
    fixtures = document.get("fixtures") or []
    completed = document.get("completed_results") or {}
    return bool(fixtures) and len(completed) >= len(fixtures)


def load_or_save_paging_start(output_dir: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Keep one paging window start across partial coding-suite resume."""
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = output_dir / "paging-start.json"
    if path.is_file():
        saved = json.loads(path.read_text())
        if saved.get("platform") == "linux" and snapshot.get("platform") == "linux" and saved.get("process_id") != snapshot.get("process_id"):
            raise RuntimeError("coding resume observed a different server process")
        return saved
    path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n")
    path.chmod(0o600)
    return snapshot


def record_cost(run: RemoteRun, *, paid_start: str, paid_stop: str, note: str) -> None:
    """Record operator-entered private timestamps; no provider automation occurs."""
    for value in (paid_start, paid_stop):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("cost timestamps must include a timezone")
    state = run.load_state()
    state["cost"]["paid_start"] = paid_start
    state["cost"]["paid_stop"] = paid_stop
    if note:
        state["cost"]["notes"].append(note)
    run.save_state(state)


def collect_private_run(run: RemoteRun) -> dict[str, Any]:
    """Hash collectable run evidence and refuse any accidental API-key copy."""
    collection_path = run.run_dir / "collection.json"
    key = run.key_path.read_bytes() if run.key_path.is_file() else None
    state = run.load_state()
    prior: dict[str, dict[str, Any]] | None = None
    if key is None:
        if not ((state.get("teardown") or {}).get("keys") or {}).get("confirmed") or not collection_path.is_file():
            raise RuntimeError("API key is missing before teardown or no pre-deletion scan exists")
        previous = json.loads(collection_path.read_text())
        prior = {item["path"]: item for item in previous.get("files") or []}
    excluded = {"api-key", "state.json", "plan.json", "collection.json"}
    files = []
    for path in sorted(run.run_dir.rglob("*")):
        if not path.is_file() or path.name in excluded or path.name.endswith(".tmp"):
            continue
        data = path.read_bytes()
        if key and key in data:
            raise RuntimeError("API key leaked into a private run artifact")
        files.append({
            "path": path.relative_to(run.run_dir).as_posix(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        })
    if prior is not None:
        current = {item["path"]: item for item in files}
        if current != prior:
            raise RuntimeError("run artifacts changed since the pre-deletion scan")
        files = list(prior.values())
    document = {
        "schema_version": 1,
        "record_type": "remote_collection",
        "plan_sha256": run.plan.plan_sha256,
        "endpoint_generation": run.load_state().get("endpoint_generation"),
        "completed_steps": run.load_state().get("completed_steps"),
        "cost": run.load_state().get("cost"),
        "teardown_complete": run.teardown_complete(),
        "files": files,
    }
    path = collection_path
    path.write_text(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    path.chmod(0o600)
    return document


def run_speed_step(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    prompt_token_targets: list[int] | None = None,
    repetitions: int | None = None,
    output_dir: Path | None = None,
    step_name: str = "speed",
) -> Path:
    """Run direct probes through the authenticated local forward."""
    endpoint.assert_unchanged()
    output_dir = output_dir or run.run_dir / "speed"
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    command = [
        sys.executable,
        "-m", "bench.speed_probe",
        "--base-url", endpoint.base_url,
        "--model", run.plan.document["server"]["model_alias"],
        "--machine-id", run.plan.document["machine"]["id"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--prompt-token-targets", *(str(value) for value in (prompt_token_targets or run.plan.document["speed"]["prompt_token_targets"])),
        "--repetitions", str(repetitions or run.plan.document["speed"]["repetitions"]),
        "--max-tokens", str(run.plan.document["speed"]["max_tokens"]),
        "--output-dir", str(output_dir),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        server = json.loads(receipt.read_text())
        if server.get("command"):
            command.extend(("--server-command", str(server["command"])))
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=8 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"speed probe failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step(step_name)
    return output_dir


def run_interference_step(run: RemoteRun, endpoint: Any, *, repo_root: Path) -> Path:
    """Run the barrier-started 20K peer probe through the same endpoint."""
    endpoint.assert_unchanged()
    output_dir = run.run_dir / "interference"
    output_dir.mkdir(mode=0o700, exist_ok=True)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "bench.interference_probe",
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--long-prompt-tokens", str(plan["speed"]["interference_prompt_tokens"]),
        "--repetitions", str(plan["speed"]["interference_repetitions"]),
        "--max-tokens", str(plan["speed"]["max_tokens"]),
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
    ]
    completed = subprocess.run(
        command,
        cwd=Path(repo_root),
        env=runner_environment(run),
        text=True,
        capture_output=True,
        timeout=8 * 60 * 60,
        check=False,
    )
    endpoint.assert_unchanged()
    if completed.returncode != 0:
        raise RuntimeError(f"interference probe failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step("interference")
    return output_dir


def run_coding_smoke(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    context_window: int,
) -> Path:
    """Run the fixed eight public tasks once at C1 through the remote tunnel."""
    endpoint.assert_unchanged()
    metadata_dir = run.run_dir / "coding-smoke"
    output_dir = metadata_dir / "suite"
    metadata_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    bind_output_generation(metadata_dir, endpoint.fingerprint)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "evals.run_suite",
        *plan["coding"]["fixtures"],
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--attempts", "1",
        "--max-tokens", str(plan["coding"]["max_tokens"]),
        "--timeout-seconds", str(plan["coding"]["timeout_seconds"]),
        "--context-window", str(context_window),
        "--concurrency", "1",
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
        *_private_scratch_arguments(run),
        *_local_headroom_arguments(run),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        command.extend(("--server-command", json.loads(receipt.read_text()).get("command", "")))
    manifest = output_dir / "suite-run.json"
    if _checkpoint_is_complete(manifest):
        raise RuntimeError("coding checkpoint is already complete; no paging window can cover a resume")
    if manifest.is_file():
        command.append("--resume")
    try:
        completed = subprocess.run(
            command,
            cwd=Path(repo_root),
            env=runner_environment(run, require_writable_runtime=True),
            text=True,
            capture_output=True,
            timeout=4 * 60 * 60,
            check=False,
        )
        endpoint.assert_unchanged()
    except EndpointGenerationChanged:
        (metadata_dir / ".endpoint-invalid").write_text("endpoint changed during coding smoke\n")
        raise
    if completed.returncode != 0:
        raise RuntimeError(f"coding smoke failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step("coding-smoke")
    return output_dir


def run_coding_step(
    run: RemoteRun,
    endpoint: Any,
    *,
    repo_root: Path,
    concurrency: int,
    context_window: int,
) -> Path:
    """Run the fixed public fixture matrix through the existing sandbox path."""
    endpoint.assert_unchanged()
    metadata_dir = run.run_dir / "coding" / f"c{concurrency}-ctx{context_window}"
    output_dir = metadata_dir / "suite"
    metadata_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    bind_output_generation(metadata_dir, endpoint.fingerprint)
    plan = run.plan.document
    command = [
        sys.executable, "-m", "evals.run_suite",
        *plan["coding"]["fixtures"],
        "--base-url", endpoint.base_url,
        "--model", plan["server"]["model_alias"],
        "--api-key-env", "LOCALGAUGE_REMOTE_API_KEY",
        "--attempts", str(plan["coding"]["attempts"]),
        "--max-tokens", str(plan["coding"]["max_tokens"]),
        "--timeout-seconds", str(plan["coding"]["timeout_seconds"]),
        "--context-window", str(context_window),
        "--concurrency", str(concurrency),
        "--machine-id", plan["machine"]["id"],
        "--output-dir", str(output_dir),
        *_private_scratch_arguments(run),
        *_local_headroom_arguments(run),
    ]
    receipt = run.run_dir / "server-receipt.json"
    if receipt.is_file():
        command.extend(("--server-command", json.loads(receipt.read_text()).get("command", "")))
    manifest = output_dir / "suite-run.json"
    if _checkpoint_is_complete(manifest):
        raise RuntimeError("coding checkpoint is already complete; no paging window can cover a resume")
    if manifest.is_file():
        command.append("--resume")
    try:
        completed = subprocess.run(
            command,
            cwd=Path(repo_root),
            env=runner_environment(run, require_writable_runtime=True),
            text=True,
            capture_output=True,
            timeout=24 * 60 * 60,
            check=False,
        )
        endpoint.assert_unchanged()
    except EndpointGenerationChanged:
        (metadata_dir / ".endpoint-invalid").write_text("endpoint changed during coding row\n")
        raise
    if completed.returncode != 0:
        raise RuntimeError(f"coding suite failed: {completed.stderr.strip() or completed.stdout.strip()}")
    run.mark_step(f"coding-c{concurrency}-ctx{context_window}")
    return output_dir
