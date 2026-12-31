#!/usr/bin/env python3
"""Run and summarize the pinned Polyglot coding-evaluation suite."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bench.http import validate_api_key, validate_endpoint_transport
from evals import compare_profile, local_headroom, pi_options, private_tasks
from evals import settings as endpoint_settings
from evals.run_task import RunControl, default_scratch_parent, ensure_slot_available, make_result_portable
from evals.run_task import evaluate as evaluate_task
from evals.run_task import parser as task_parser
from evals.sandbox import BUBBLEWRAP, SEATBELT, SandboxPaths, pi_version, sandbox_record
from evals.schema2 import adapt_result, real_task_digest
from evals.summarize_suite import markdown, summarize_suite
from evals.verdicts import wilson_interval

REPO_ROOT = Path(__file__).resolve().parents[1]
POLYGLOT_ROOT = REPO_ROOT / "evals" / "tasks" / "polyglot"
REAL_TASKS_ROOT = REPO_ROOT / "evals" / "tasks" / "real"
METADATA_PATH = POLYGLOT_ROOT / "metadata.json"
FROZEN_CONCURRENCY_FIXTURES = (
    "evals/tasks/polyglot/go-alphametics",
    "evals/tasks/polyglot/go-octal",
    "evals/tasks/polyglot/go-paasio",
    "evals/tasks/polyglot/go-poker",
    "evals/tasks/polyglot/python-list-ops",
    "evals/tasks/polyglot/python-pig-latin",
    "evals/tasks/polyglot/python-two-bucket",
    "evals/tasks/polyglot/python-zipper",
)


def discover_fixtures(root: Path = POLYGLOT_ROOT) -> list[Path]:
    """Return task directories in deterministic order."""
    return sorted(
        (path for path in root.iterdir() if path.is_dir() and (path / "acceptance.json").is_file()),
        key=lambda path: path.name,
    )


def load_suite_metadata(
    fixtures: Sequence[Path],
    *,
    metadata_path: Path = METADATA_PATH,
) -> dict[str, Any]:
    """Validate selected fixtures and return stable suite provenance."""
    canonical = [fixture.parent if fixture.name == "task.json" else fixture for fixture in fixtures]
    real = [fixture for fixture in canonical if fixture.resolve().is_relative_to(REAL_TASKS_ROOT.resolve())]
    polyglot = [fixture for fixture in canonical if fixture not in real]
    if real:
        polyglot_identity = (
            load_suite_metadata(polyglot, metadata_path=metadata_path)
            if polyglot
            else None
        )
        real_names = sorted(fixture.name for fixture in real)
        identity = {
            "real_tasks": real_names,
            "manifests": {
                fixture.name: real_task_digest(fixture / "task.json")
                for fixture in real
            },
            "polyglot": sorted(fixture.name for fixture in polyglot),
            "polyglot_version": polyglot_identity["task_set_version"] if polyglot_identity else None,
        }
        version = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        task_set_id = "polyglot-real" if polyglot else "real-tasks"
        return {
            "benchmark_commit": version,
            "selection_seed": 0,
            "task_set_id": task_set_id,
            "task_set_version": version,
            "task_names": [fixture.name for fixture in canonical],
        }

    metadata = json.loads(metadata_path.read_text())
    if metadata.get("schema_version") != 1:
        raise ValueError("suite metadata schema_version must be 1")
    commit = metadata.get("benchmark_commit")
    seed = metadata.get("selection_seed")
    if not isinstance(commit, str):
        raise TypeError("suite metadata benchmark_commit must be a string")
    if not commit:
        raise ValueError("suite metadata requires benchmark_commit")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise TypeError("suite metadata selection_seed must be an integer")
    allowed_tasks = metadata.get("tasks")
    if allowed_tasks is not None and not isinstance(allowed_tasks, list):
        raise TypeError("suite metadata tasks must be a string list")
    if allowed_tasks is not None and not all(isinstance(task, str) for task in allowed_tasks):
        raise TypeError("suite metadata tasks must be a string list")
    for fixture in canonical:
        acceptance = json.loads((fixture / "acceptance.json").read_text())
        source_commit = (acceptance.get("source") or {}).get("commit")
        if source_commit != commit:
            raise ValueError(f"fixture source commit does not match suite metadata: {fixture}")
        if allowed_tasks is not None and fixture.name not in allowed_tasks:
            raise ValueError(f"fixture is not in suite metadata: {fixture}")
    return {
        "benchmark_commit": commit,
        "selection_seed": seed,
        "task_set_id": "polyglot-10",
        "task_set_version": commit,
        "task_names": [fixture.name for fixture in canonical],
    }


def _model_slug(model: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-._")
    return slug or "model"


def default_output_dir(model: str, *, now: str | datetime | None = None) -> Path:
    """Build the default timestamped run directory."""
    if now is None:
        instant = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        instant = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    else:
        instant = datetime.fromisoformat(now.replace("Z", "+00:00"))
    instant = instant.astimezone(timezone.utc)
    return Path("results") / "runs" / f"{instant:%Y%m%dT%H%M%SZ}-{_model_slug(model)}"


def _resolve_fixture(value: Path) -> Path:
    fixture = value if value.is_absolute() else REPO_ROOT / value
    fixture = fixture.resolve()
    if fixture.name == "task.json":
        fixture = fixture.parent
    valid_polyglot = fixture.is_relative_to(POLYGLOT_ROOT.resolve()) and (fixture / "acceptance.json").is_file()
    valid_real = fixture.is_relative_to(REAL_TASKS_ROOT.resolve()) and (fixture / "task.json").is_file()
    if not (valid_polyglot or valid_real):
        raise ValueError(f"fixture is outside an allow-listed suite: {value}")
    return fixture


def _fixture_name(path: Path) -> str:
    resolved = (path if path.is_absolute() else REPO_ROOT / path).resolve()
    # Only --task-root lets in a fixture from outside the repository.
    if not resolved.is_relative_to(REPO_ROOT):
        return private_tasks.private_label(resolved.name)
    return resolved.relative_to(REPO_ROOT).as_posix()


def _settings(args: argparse.Namespace) -> dict[str, Any]:
    compare = getattr(args, "compare_profile", None)
    options = getattr(args, "pi_options", None)
    context = args.context_window
    if compare is not None and context is not None:
        context = compare_profile.context_window(context)
    return {
        "base_url": args.base_url,
        "model": args.model,
        "attempts": args.attempts,
        "max_tokens": args.max_tokens,
        "timeout_seconds": args.timeout_seconds,
        "context_window": context,
        "server_command": getattr(args, "server_command", None),
        "machine_id": getattr(args, "machine_id", None),
        **({"concurrency": int(args.concurrency)} if int(getattr(args, "concurrency", 1)) > 1 else {}),
        **({"compare": compare.identity} if compare is not None else {}),
        **({"pi_options": options.identity} if options is not None else {}),
        # A run can't be resumed in another sandbox. Bubblewrap runs keep the settings they always had.
        **({"sandbox": sandbox} if (sandbox := sandbox_record())["backend"] != BUBBLEWRAP else {}),
    }


def _runner_args(
    args: argparse.Namespace,
    fixture: Path,
    output_dir: Path,
    *,
    run_control: RunControl | None = None,
    headroom: local_headroom.Sampler | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        base_url=args.base_url,
        model=args.model,
        fixture=str(fixture),
        task_root=getattr(args, "task_root", None),
        attempts=args.attempts,
        max_tokens=args.max_tokens,
        timeout_seconds=args.timeout_seconds,
        context_window=args.context_window,
        scratch_dir=getattr(args, "scratch_dir", None),
        keep_scratch=bool(getattr(args, "keep_scratch", False)),
        cache_dir=None,
        cache_only=False,
        output_dir=str(output_dir),
        server_command=getattr(args, "server_command", None),
        machine_id=getattr(args, "machine_id", None),
        api_key_env=getattr(args, "api_key_env", None),
        concurrency=int(getattr(args, "concurrency", 1)),
        _skip_slot_check=int(getattr(args, "concurrency", 1)) > 1,
        _slot_recovery_busy_limit=max(int(getattr(args, "concurrency", 1)) - 1, 0),
        _run_control=run_control,
        _headroom=headroom,
        compare_profile=getattr(args, "compare_profile", None),
        pi_options=getattr(args, "pi_options", None),
    )


def _atomic_write_json(path: Path, document: Any) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(path)


def _atomic_write_text(path: Path, content: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content)
    temporary.replace(path)


def _portable(value: Any) -> Any:
    """Redact local paths the same way run_task does before storing a result."""
    return make_result_portable(value, repo_root=REPO_ROOT)


def _matches_settings(
    document: dict[str, Any],
    settings: dict[str, Any],
    *,
    resolved_context_window: int | None = None,
) -> bool:
    saved = document.get("settings") or {}
    document_context = (document.get("server") or {}).get("n_ctx")
    expected_context = settings["context_window"] or resolved_context_window
    context_matches = expected_context is None or document_context == expected_context
    return (
        context_matches
        and document.get("base_url") == settings["base_url"]
        and _portable(document.get("model")) == _portable(settings["model"])
        and saved.get("attempts") == settings["attempts"]
        and saved.get("max_tokens") == settings["max_tokens"]
        and saved.get("timeout_seconds") == settings["timeout_seconds"]
        and saved.get("concurrency") == settings.get("concurrency")
        and (document.get("harness") or {}).get("pi_options") == settings.get("pi_options")
    )


def _completed_documents(
    output_dir: Path,
    settings: dict[str, Any],
    *,
    expected_results: dict[str, str] | None = None,
    resolved_context_window: int | None = None,
) -> dict[str, tuple[Path, dict[str, Any]]]:
    completed: dict[str, tuple[Path, dict[str, Any]]] = {}
    if expected_results is None:
        paths = sorted(output_dir.glob("*.json"))
    else:
        paths = sorted((output_dir / filename) for filename in expected_results.values())
    for path in paths:
        if path.name in {"suite-run.json", "summary.json"} or not path.is_file():
            continue
        try:
            source = json.loads(path.read_text())
            document = adapt_result(source, path, repo_root=REPO_ROOT)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        fixture = document.get("fixture")
        attempts = document.get("attempts")
        if (
            not isinstance(fixture, str)
            or document.get("aborted") is not None
            or not isinstance(attempts, list)
            or (len(attempts) < settings["attempts"] and not document.get("skipped"))
            or not _matches_settings(
                document,
                settings,
                resolved_context_window=resolved_context_window,
            )
        ):
            continue
        try:
            name = _fixture_name(Path(fixture))
        except ValueError:
            continue
        if expected_results is not None and expected_results.get(name) != path.name:
            continue
        previous = completed.get(name)
        if previous is None or path.stat().st_mtime_ns > previous[0].stat().st_mtime_ns:
            completed[name] = (path, document)
    contexts = {
        (document.get("server") or {}).get("n_ctx")
        for _path, document in completed.values()
    }
    if len(contexts) > 1:
        raise ValueError("completed results do not share one server context size")
    return completed


def _resolved_context_window(
    completed: dict[str, tuple[Path, dict[str, Any]]],
    settings: dict[str, Any],
) -> int | None:
    configured = settings["context_window"]
    if configured is not None:
        return configured
    contexts = {
        (document.get("server") or {}).get("n_ctx")
        for _path, document in completed.values()
    }
    if len(contexts) > 1:
        raise ValueError("completed results do not share one server context size")
    return next(iter(contexts), None)


def _write_checkpoint(
    path: Path,
    metadata: dict[str, Any],
    fixtures: Sequence[Path],
    settings: dict[str, Any],
    completed: dict[str, tuple[Path, dict[str, Any]]],
    *,
    interrupted_fixture: str | None = None,
    interrupted_fixtures: Sequence[str] | None = None,
) -> int | None:
    resolved_context_window = _resolved_context_window(completed, settings)
    document: dict[str, Any] = {
        "schema_version": 1,
        "benchmark_commit": metadata["benchmark_commit"],
        "selection_seed": metadata["selection_seed"],
        "fixtures": [_fixture_name(fixture) for fixture in fixtures],
        "settings": settings,
        "resolved_context_window": resolved_context_window,
        "completed_results": {
            name: result_path.name
            for name, (result_path, _document) in sorted(completed.items())
        },
        "interrupted_fixture": interrupted_fixture,
    }
    if interrupted_fixtures is not None:
        document["interrupted_fixtures"] = list(interrupted_fixtures)
    _atomic_write_json(path, document)
    return resolved_context_window


def _task_set(metadata: dict[str, Any], fixtures: Sequence[Path]) -> dict[str, str]:
    fixture_names = [_fixture_name(fixture) for fixture in fixtures]
    if metadata.get("task_set_id") != "polyglot-10":
        return {
            "id": str(metadata["task_set_id"]),
            "version": str(metadata["task_set_version"]),
        }
    if tuple(fixture_names) != FROZEN_CONCURRENCY_FIXTURES:
        return {"id": "polyglot-10", "version": metadata["benchmark_commit"]}
    identity = {
        "benchmark_commit": metadata["benchmark_commit"],
        "selection_seed": metadata["selection_seed"],
        "fixtures": fixture_names,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return {
        "id": "polyglot-8-concurrency",
        "version": hashlib.sha256(encoded).hexdigest(),
    }


def _write_summary(
    output_dir: Path,
    completed: dict[str, tuple[Path, dict[str, Any]]],
    metadata: dict[str, Any],
    fixtures: Sequence[Path],
    *,
    headroom: local_headroom.Sampler | None = None,
) -> None:
    if not completed:
        return
    documents = []
    for result_path, document in sorted(completed.values(), key=lambda item: item[0].name):
        portable = dict(document)
        portable["_source_path"] = result_path.name
        documents.append(portable)
    summary = summarize_suite(
        documents,
        benchmark_commit=metadata["benchmark_commit"],
        selection_seed=metadata["selection_seed"],
    )
    first = documents[0]
    settings = first.get("settings") or {}
    starts = [str(document.get("started_at")) for document in documents if document.get("started_at")]
    finishes = [str(document.get("finished_at")) for document in documents if document.get("finished_at")]
    summary.update({
        "started_at": min(starts) if starts else None,
        "finished_at": max(finishes) if finishes else None,
        "schema_version": 2,
        "record_type": "suite_summary",
        "setup": first.get("setup"),
        "model": first.get("model"),
        "profile": (first.get("setup") or {}).get("profile") or first.get("profile", "pi-local"),
        "server": first.get("server") or {},
        "settings": settings,
        "held_out": bool(first.get("held_out")),
    })
    if comparison := compare_profile.suite_comparison(documents):
        summary["comparison"] = comparison
    if headroom is not None:
        summary["local_headroom"] = headroom.suite_document(documents)
    concurrency = settings.get("concurrency")
    if isinstance(concurrency, int) and concurrency > 1 and documents:
        starts = [str(document.get("started_at")) for document in documents if document.get("started_at")]
        finishes = [str(document.get("finished_at")) for document in documents if document.get("finished_at")]
        if starts and finishes:
            started_at = min(starts)
            finished_at = max(finishes)
            wall_seconds = (
                datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
                - datetime.fromisoformat(started_at.replace("Z", "+00:00"))
            ).total_seconds()
            task_walls = [
                float(attempt.get("elapsed_wall_seconds") or 0)
                for document in documents
                for attempt in (document.get("attempts") or [])
            ]
            passes = int((summary.get("overall") or {}).get("passes") or 0)
            attempts = int((summary.get("overall") or {}).get("attempts") or 0)
            low, high = wilson_interval(passes, attempts)
            summary["concurrency"] = {
                "configured": concurrency,
                "started_at": started_at,
                "finished_at": finished_at,
                "wall_seconds": round(wall_seconds, 3),
                "accepted_tasks_per_hour": round(passes * 3600 / wall_seconds, 6) if wall_seconds > 0 else None,
                "pass_rate_interval_95": [low, high],
                "median_task_wall_seconds": round(statistics.median(task_walls), 3) if task_walls else None,
                "max_task_wall_seconds": round(max(task_walls), 3) if task_walls else None,
            }
    summary = adapt_result(
        summary,
        output_dir / "summary.json",
        evidence="measured",
        run_id=output_dir.name,
        task_set=_task_set(metadata, fixtures),
        machine_id=first.get("machine_id"),
    )
    _atomic_write_json(output_dir / "summary.json", summary)
    _atomic_write_text(output_dir / "summary.md", markdown(summary))


def _validate_resume_manifest(
    path: Path,
    metadata: dict[str, Any],
    fixtures: Sequence[Path],
    settings: dict[str, Any],
) -> dict[str, Any]:
    manifest = json.loads(path.read_text())
    expected = {
        "schema_version": 1,
        "benchmark_commit": metadata["benchmark_commit"],
        "selection_seed": metadata["selection_seed"],
        "fixtures": [_fixture_name(fixture) for fixture in fixtures],
        "settings": settings,
    }
    for key, value in expected.items():
        if (saved := manifest.get(key)) != value:
            advice = ""
            if key == "settings" and isinstance(saved, dict) and {**saved, "pi_options": None} == {**value, "pi_options": None}:
                advice = f". {pi_options.resume_advice(saved.get('pi_options'))}"
            raise ValueError(f"resume settings do not match suite-run.json: {key}{advice}")
    if not isinstance(manifest.get("completed_results"), dict):
        raise TypeError("resume manifest has invalid completed_results")
    context_window = manifest.get("resolved_context_window")
    if context_window is not None and not isinstance(context_window, int):
        raise TypeError("resume manifest has invalid resolved_context_window")
    return manifest


def _refuse_another_pi(documents: Iterable[dict[str, Any]]) -> None:
    """Stop a resume that would add attempts from another Pi version; setup.id doesn't show the version."""
    saved = {version for document in documents if (version := (document.get("harness") or {}).get("pi_version"))}
    if not saved:
        return
    current = pi_version(SandboxPaths.from_repo(REPO_ROOT).pi_release)
    if saved != {current}:
        used = " and ".join(sorted(saved))
        way = f"To continue it, set PI_EVAL_PI_RELEASE to a folder with Pi {used}, or start" if len(saved) == 1 else "Start"
        raise ValueError(f"this suite's results used Pi {used}, but this run would use Pi {current or 'of unknown version'}. "
                         f"{way} a new suite in another --output-dir")


def run(
    args: argparse.Namespace,
    *,
    evaluator: Callable[[argparse.Namespace], int] = evaluate_task,
    headroom: local_headroom.Sampler | None = None,
) -> int:
    """Run selected fixtures and return a process-style exit code."""
    headroom = headroom or local_headroom.from_args(args)
    try:
        return _run(args, evaluator=evaluator, headroom=headroom)
    finally:
        if headroom is not None:
            headroom.stop()


def _run(
    args: argparse.Namespace,
    *,
    evaluator: Callable[[argparse.Namespace], int],
    headroom: local_headroom.Sampler | None,
) -> int:
    if getattr(args, "base_url", None) is None or getattr(args, "model", None) is None:
        endpoint_settings.apply(args)
    output_dir = Path(args.output_dir) if args.output_dir is not None else default_output_dir(args.model)
    if not output_dir.is_absolute():
        output_dir = (REPO_ROOT / output_dir).resolve()
    if (task_root := getattr(args, "task_root", None)) is not None:
        private = private_tasks.load_private_tasks(task_root)
        private_tasks.refuse_public_run(output_dir, getattr(args, "scratch_dir", None) or default_scratch_parent())
        fixtures = [private.select(name) for name in args.fixtures or private.versions]
        metadata = {
            "benchmark_commit": private.sha256,
            "selection_seed": 0,
            "task_set_id": private_tasks.TASK_SET_ID,
            "task_set_version": private.sha256,
            "task_names": [fixture.name for fixture in fixtures],
        }
    else:
        fixtures = [_resolve_fixture(fixture) for fixture in args.fixtures or discover_fixtures()]
        if not fixtures:
            raise ValueError("suite contains no fixtures")
        metadata = load_suite_metadata(fixtures)
    raw_api_key = os.environ.get(args.api_key_env) if getattr(args, "api_key_env", None) else None
    api_key = validate_api_key(raw_api_key)
    if getattr(args, "api_key_env", None) and api_key is None:
        raise RuntimeError(f"API-key environment variable {args.api_key_env} is not set")
    validate_endpoint_transport(args.base_url, api_key)
    concurrency = int(getattr(args, "concurrency", 1))
    if concurrency > 1 and sandbox_record()["backend"] == SEATBELT:
        raise ValueError("the macOS sandbox runs one attempt at a time; use --concurrency 1")
    compare = getattr(args, "compare_profile", None)
    adapter = compare.adapter if compare is not None else None
    if compare is not None and compare.hosted:
        # The settings file's machine and server aren't the provider's.
        args.machine_id = args.server_command = None
    settings = _settings(args)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "suite-run.json"

    manifest = None
    if args.resume:
        if not manifest_path.is_file():
            raise ValueError("--resume requires suite-run.json in the output directory")
        manifest = _validate_resume_manifest(manifest_path, metadata, fixtures, settings)
    elif any(output_dir.iterdir()):
        raise ValueError("output directory is not empty; pass --resume to continue")

    if headroom is not None:
        headroom.start(output_dir / local_headroom.SAMPLES_FILE)
    expected_results = manifest.get("completed_results") if manifest else None
    resolved_context_window = manifest.get("resolved_context_window") if manifest else settings["context_window"]
    completed = _completed_documents(
        output_dir,
        settings,
        expected_results=expected_results,
        resolved_context_window=resolved_context_window,
    )
    if expected_results is not None and set(completed) != set(expected_results):
        raise ValueError("resume manifest results do not match the saved server context or settings")
    if manifest and compare is None and len(completed) < len(fixtures):
        _refuse_another_pi(document for _path, document in completed.values())
    resolved_context_window = _write_checkpoint(
        manifest_path,
        metadata,
        fixtures,
        settings,
        completed,
    )
    _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)

    if concurrency == 1:
        for fixture in fixtures:
            fixture_name = _fixture_name(fixture)
            if fixture_name in completed:
                continue
            try:
                exit_code = evaluator(_runner_args(args, fixture, output_dir, headroom=headroom))
            except KeyboardInterrupt:
                _write_checkpoint(
                    manifest_path,
                    metadata,
                    fixtures,
                    settings,
                    completed,
                    interrupted_fixture=fixture_name,
                )
                _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
                return 130
            completed = _completed_documents(
                output_dir,
                settings,
                resolved_context_window=resolved_context_window,
            )
            resolved_context_window = _write_checkpoint(
                manifest_path,
                metadata,
                fixtures,
                settings,
                completed,
            )
            _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
            if exit_code != 0 or fixture_name not in completed:
                return exit_code or 1
        return 0

    remaining = [fixture for fixture in fixtures if _fixture_name(fixture) not in completed]
    if not remaining:
        return 0
    ensure_slot_available(
        args.base_url,
        args.model,
        required_slots=concurrency,
        allowed_busy_slots=0,
        fail_closed=True,
        api_key=api_key,
        adapter=adapter,
    )
    pending: dict[Future[int], str] = {}
    interrupted = False
    failure_code = 0
    run_control = RunControl()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        try:
            while remaining or pending:
                while remaining and len(pending) < concurrency and not failure_code:
                    ensure_slot_available(
                        args.base_url,
                        args.model,
                        required_slots=concurrency,
                        allowed_busy_slots=len(pending),
                        fail_closed=True,
                        api_key=api_key,
                        adapter=adapter,
                    )
                    fixture = remaining.pop(0)
                    pending[executor.submit(
                        evaluator,
                        _runner_args(args, fixture, output_dir, run_control=run_control, headroom=headroom),
                    )] = _fixture_name(fixture)
                if not pending:
                    break
                finished, _still_running = wait(tuple(pending), return_when=FIRST_COMPLETED)
                for future in sorted(finished, key=lambda item: pending[item]):
                    fixture_name = pending.pop(future)
                    if future.cancelled():
                        continue
                    try:
                        exit_code = future.result()
                    except KeyboardInterrupt:
                        interrupted = True
                        exit_code = 130
                    if exit_code != 0 and not failure_code:
                        failure_code = exit_code or 1
                completed = _completed_documents(
                    output_dir,
                    settings,
                    resolved_context_window=resolved_context_window,
                )
                resolved_context_window = _write_checkpoint(
                    manifest_path,
                    metadata,
                    fixtures,
                    settings,
                    completed,
                )
                _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
                if interrupted or failure_code:
                    for future in pending:
                        future.cancel()
                    if pending:
                        done, _ = wait(tuple(pending))
                        for future in done:
                            if not future.cancelled():
                                future.result()
                        pending.clear()
                        completed = _completed_documents(
                            output_dir,
                            settings,
                            resolved_context_window=resolved_context_window,
                        )
                        resolved_context_window = _write_checkpoint(
                            manifest_path,
                            metadata,
                            fixtures,
                            settings,
                            completed,
                        )
                        _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
                    break
        except KeyboardInterrupt:
            interrupted = True
            run_control.cancel()
            for future in pending:
                future.cancel()
            if pending:
                done, _ = wait(tuple(pending))
                for future in done:
                    if not future.cancelled():
                        try:
                            future.result()
                        except KeyboardInterrupt:
                            pass
                pending.clear()
            completed = _completed_documents(
                output_dir,
                settings,
                resolved_context_window=resolved_context_window,
            )
            _write_checkpoint(
                manifest_path,
                metadata,
                fixtures,
                settings,
                completed,
                interrupted_fixtures=[
                    _fixture_name(fixture)
                    for fixture in fixtures
                    if _fixture_name(fixture) not in completed
                ],
            )
            _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
        except BaseException:
            run_control.cancel()
            for future in pending:
                future.cancel()
            if pending:
                wait(tuple(pending))
            raise

    if interrupted:
        unfinished = [_fixture_name(fixture) for fixture in fixtures if _fixture_name(fixture) not in completed]
        _write_checkpoint(
            manifest_path,
            metadata,
            fixtures,
            settings,
            completed,
            interrupted_fixtures=unfinished,
        )
        _write_summary(output_dir, completed, metadata, fixtures, headroom=headroom)
        return 130
    missing = [name for fixture in fixtures if (name := _fixture_name(fixture)) not in completed]
    if missing:
        return failure_code or 1
    return failure_code


class _Limit(argparse.Action):
    """Store a limit and remember that it was given, so a profile can refuse another value."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.limits_given = {*getattr(namespace, "limits_given", ()), self.dest}


def parser() -> argparse.ArgumentParser:
    defaults = task_parser().parse_args([])
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("fixtures", nargs="*", type=Path, help="Polyglot fixture directories; defaults to the full suite")
    result.add_argument(
        "--base-url",
        help="Server base URL (default: the settings file, else http://127.0.0.1:8080/v1)",
    )
    result.add_argument(
        "--model",
        help="Model id (default: the settings file, else the one model the server lists)",
    )
    result.add_argument("--attempts", type=int, default=defaults.attempts)
    result.add_argument("--max-tokens", type=int, action=_Limit, default=defaults.max_tokens)
    result.add_argument("--timeout-seconds", type=int, action=_Limit, default=defaults.timeout_seconds)
    result.add_argument("--context-window", type=int)
    result.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Run up to N Polyglot tasks at once against an N-slot server",
    )
    result.add_argument("--server-command", help="Optional exact inference-server launch command")
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    result.add_argument("--api-key-env", help="Environment variable holding the upstream Bearer key")
    result.add_argument("--output-dir", type=Path)
    result.add_argument("--scratch-dir", type=Path, help="Folder for attempt working folders (default: ~/.cache/localgauge/scratch)")
    result.add_argument("--keep-scratch", action="store_true", help="Keep each attempt's sandbox state and module caches after its result is written (for 7 days)")
    result.add_argument(
        "--task-root",
        type=Path,
        help="Private folder of held-out real tasks, outside any Git work tree; fixtures are then task names in it",
    )
    result.add_argument("--resume", action="store_true", help="Skip task results already completed in the output directory")
    compare_profile.add_arguments(result)
    local_headroom.add_arguments(result)
    pi_options.add_arguments(result)
    return result


def main() -> int:
    args = parser().parse_args()
    if args.attempts < 1:
        parser().error("--attempts must be positive")
    if args.max_tokens < 1:
        parser().error("--max-tokens must be positive")
    if args.timeout_seconds < 1:
        parser().error("--timeout-seconds must be positive")
    if args.context_window is not None and args.context_window < 1:
        parser().error("--context-window must be positive")
    if args.concurrency < 1:
        parser().error("--concurrency must be positive")
    try:
        args.compare_profile = compare_profile.from_args(args)
    except ValueError as error:
        parser().error(str(error))
    try:
        args.pi_options = pi_options.from_args(args)
        endpoint_settings.apply(args)
        return run(args)
    except (OSError, RuntimeError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(f"suite stopped: {type(error).__name__}: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
