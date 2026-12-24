"""`localgauge route`: a first routing policy from your own verified suite runs.

The unit is the task, not the attempt: a task passed when most of its pooled
attempts passed, and a tie counts as failed. Each group of tasks gets a Wilson 95%
interval over tasks and one call against a fixed 50% bar.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import shlex
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bench.http import get_json as http_get_json
from evals import settings
from evals.schema2 import adapt_result, task_version
from evals.task_sets import STANDALONE_REAL_TASKS
from evals.verdicts import detect_resident_setup, wilson_interval
from evals.viewer import setup_label

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = Path("results") / "routing-policy.json"
BAR = 0.5
MIN_TASKS = 5
EXERCISE = "exercise"
PRESET_TASKS = 10
INTERVAL_METHOD = "wilson-95-tasks"
SEARCH_LIMIT = 200

# Short plural nouns for the plain reading.
KIND_NOUNS = {
    "small-bugfix": "bug fixes",
    "multi-file-feature": "features",
    "code-review": "reviews",
    "plan-following": "plans",
    "unit-test-generation": "tests",
    "behavior-preserving-refactor": "refactors",
    "diagnose-failing-ci": "CI diagnosis",
    "tool-call-recovery": "tool-failure recovery",
    EXERCISE: "exercises",
}
LANGUAGE_NAMES = {"go": "Go", "python": "Python"}
CALL_TEXT = {
    "local": "local",
    "frontier": "frontier",
    "too_close_to_call": "too close to call",
    "too_few_tasks": "too few tasks",
}
NOT_COUNTED_TEXT = {
    "task_changed": "the task changed since the run",
    "task_missing": "the task is not in this checkout",
    "no_task_version": "the result has no task version to check",
    "result_missing": "the task's result file is missing",
    "standalone": "the task is a standalone prompt variant",
}


class RouteError(Exception):
    """Something outside the user's runs stopped the command."""


# ---- reading runs -----------------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def load_suites(results_root: Path, repo_root: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Return every suite summary under ``results_root`` as (path, normalized record)."""
    suites = []
    if not results_root.is_dir():
        return suites
    for path in sorted(results_root.rglob("summary.json")):
        source = _read_json(path)
        if not isinstance(source, dict) or source.get("record_type") != "suite_summary":
            continue
        try:
            # Keep the run's own machine label; the adapter's default would relabel older
            # records as the reference machine.
            label = source.get("machine_id")
            record = adapt_result(source, path.name, repo_root=repo_root,
                                  machine_id=label if isinstance(label, str) and label else None)
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            continue
        if isinstance((record.get("setup") or {}).get("id"), str) and isinstance(record.get("tasks"), list):
            suites.append((path, record))
    return suites


def _read_member(folder: Path, name: Any) -> Any:
    """Read a task result named by a suite summary, only from inside that run's folder."""
    if not isinstance(name, str) or not name:
        return None
    path = (folder / name).resolve()
    if path.parent != folder.resolve():
        return None
    return _read_json(path)


def _task_kind(fixture: str, repo_root: Path) -> str:
    manifest = repo_root / fixture
    if manifest.name != "task.json":
        manifest /= "task.json"
    document = _read_json(manifest) if "/real/" in fixture else None
    category = document.get("category") if isinstance(document, dict) else None
    return category if isinstance(category, str) and category else EXERCISE


def _corpus(repo_root: Path) -> dict[str, list[tuple[str, str | None]]]:
    """Map each task kind to its (task, language) pairs in this checkout."""
    corpus: dict[str, list[tuple[str, str | None]]] = {}
    real = repo_root / "evals" / "tasks" / "real"
    for manifest in sorted(real.glob("*/task.json")):
        if manifest.parent.name in STANDALONE_REAL_TASKS:
            continue
        document = _read_json(manifest)
        if not isinstance(document, dict):
            continue
        kind = document.get("category") if isinstance(document.get("category"), str) else EXERCISE
        runtime = document.get("runtime") if isinstance(document.get("runtime"), dict) else {}
        language = runtime.get("language") if isinstance(runtime.get("language"), str) else None
        corpus.setdefault(kind, []).append((manifest.parent.name, language))
    polyglot = repo_root / "evals" / "tasks" / "polyglot"
    for fixture in sorted(polyglot.glob("*/acceptance.json")):
        acceptance = _read_json(fixture)
        language = acceptance.get("language") if isinstance(acceptance, dict) else None
        corpus.setdefault(EXERCISE, []).append((fixture.parent.name, language if isinstance(language, str) else None))
    return corpus


def pool_tasks(
    suites: Sequence[tuple[Path, Mapping[str, Any]]],
    repo_root: Path,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Pool attempts per task across runs, counting only results for today's task version."""
    tasks: dict[str, dict[str, Any]] = {}
    not_counted: list[dict[str, Any]] = []
    sources: list[str] = []
    for path, suite in sorted(suites, key=lambda item: str(item[1].get("run_id") or item[0])):
        run_id = str(suite.get("run_id") or path.parent.name)
        counted_here = False
        for row in suite.get("tasks") or []:
            if not isinstance(row, Mapping):
                continue
            name = row.get("task")
            fixture = row.get("fixture")
            passes, attempts = row.get("passes"), row.get("attempts")
            if not (isinstance(name, str) and isinstance(fixture, str)
                    and isinstance(passes, int) and isinstance(attempts, int) and 0 <= passes <= attempts and attempts > 0):
                continue
            fixture_dir = Path(fixture)
            if fixture_dir.name == "task.json":
                fixture_dir = fixture_dir.parent
            if (fixture_dir.parts[-4:-1] == ("evals", "tasks", "real")
                    and fixture_dir.name in STANDALONE_REAL_TASKS):
                not_counted.append({"run_id": run_id, "task": name, "reason": "standalone",
                                    "text": NOT_COUNTED_TEXT["standalone"]})
                continue
            reason = None
            result = _read_member(path.parent, row.get("result"))
            task_set = result.get("task_set") if isinstance(result, dict) else None
            recorded = task_set.get("version") if isinstance(task_set, Mapping) else None
            current = task_version(fixture, repo_root)
            if not isinstance(result, dict):
                reason = "result_missing"
            elif current is None and not (repo_root / fixture).exists():
                reason = "task_missing"
            elif not isinstance(recorded, str) or current is None:
                reason = "no_task_version"
            elif recorded != current:
                reason = "task_changed"
            if reason:
                not_counted.append({"run_id": run_id, "task": name, "reason": reason,
                                    "text": NOT_COUNTED_TEXT[reason]})
                continue
            counted_here = True
            entry = tasks.setdefault(name, {
                "task": name,
                "fixture": fixture,
                "kind": _task_kind(fixture, repo_root),
                "language": row.get("language") if isinstance(row.get("language"), str) else None,
                "passes": 0,
                "attempts": 0,
                "failure_categories": {},
                "wall_seconds": 0.0,
            })
            entry["passes"] += passes
            entry["attempts"] += attempts
            categories = row.get("failure_categories")
            for category, count in (categories.items() if isinstance(categories, Mapping) else ()):
                if isinstance(count, int):
                    entry["failure_categories"][category] = entry["failure_categories"].get(category, 0) + count
            mean = row.get("mean_wall_seconds")
            if isinstance(mean, (int, float)) and not isinstance(mean, bool) and math.isfinite(mean):
                entry["wall_seconds"] += float(mean) * attempts
        if counted_here:
            sources.append(run_id)
    for entry in tasks.values():
        # The unit is the task: most attempts must pass, and a tie counts as failed.
        entry["passed"] = entry["passes"] * 2 > entry["attempts"]
    return tasks, not_counted, sources


# ---- the policy -------------------------------------------------------------------


def call_for(passed: int, total: int) -> tuple[str, tuple[float, float]]:
    low, high = wilson_interval(passed, total)
    if total < MIN_TASKS:
        return "too_few_tasks", (low, high)
    if low > BAR:
        return "local", (low, high)
    if high < BAR:
        return "frontier", (low, high)
    return "too_close_to_call", (low, high)


def first_try_for(call: str, passed: int, total: int) -> str:
    if call in ("local", "frontier"):
        return call
    return "local" if passed / total >= BAR else "frontier"


def more_tasks_needed(passed: int, total: int, first_try: str) -> int | None:
    """How many more all-pass (or all-fail) tasks would carry the interval past the bar."""
    for extra in range(0, SEARCH_LIMIT + 1):
        if first_try == "local":
            call, _ = call_for(passed + extra, total + extra)
            if call == "local":
                return extra
        else:
            call, _ = call_for(passed, total + extra)
            if call == "frontier":
                return extra
    return None


def _group(
    kind: str,
    language: str | None,
    members: Sequence[Mapping[str, Any]],
    remaining: int,
) -> dict[str, Any]:
    total = len(members)
    passed = sum(1 for member in members if member["passed"])
    call, (low, high) = call_for(passed, total)
    first_try = first_try_for(call, passed, total)
    settled = call in ("local", "frontier")
    needed = None if settled else more_tasks_needed(passed, total, first_try)
    to_settle = None
    if needed is not None:
        outcome = "passing" if first_try == "local" else "failing"
        to_settle = f"{needed} more {outcome} task{'s' if needed != 1 else ''}"
        if remaining < needed:
            to_settle += f"; the task corpus has {remaining} more"
    return {
        "kind": kind,
        "language": language,
        "languages": sorted({member["language"] for member in members if member["language"]}),
        "tasks": {"passed": passed, "total": total},
        "attempts": {
            "passed": sum(member["passes"] for member in members),
            "total": sum(member["attempts"] for member in members),
        },
        "interval": {"low": round(low, 6), "high": round(high, 6), "method": INTERVAL_METHOD},
        "call": call,
        "first_try": first_try,
        "settled": settled,
        "failed_tasks": [
            {"task": member["task"], "failure_categories": dict(sorted(member["failure_categories"].items()))}
            for member in sorted(members, key=lambda item: item["task"]) if not member["passed"]
        ],
        "more_tasks_needed": needed,
        "remaining_in_corpus": remaining,
        "to_settle": to_settle,
    }


def build_groups(
    tasks: Mapping[str, Mapping[str, Any]],
    corpus: Mapping[str, Sequence[tuple[str, str | None]]],
) -> list[dict[str, Any]]:
    by_kind: dict[str, list[Mapping[str, Any]]] = {}
    for entry in tasks.values():
        by_kind.setdefault(entry["kind"], []).append(entry)
    groups = []
    for kind, members in by_kind.items():
        languages = sorted({member["language"] or "" for member in members})
        corpus_names = corpus.get(kind, [])
        if len(languages) > 1:
            for language in languages:
                subset = [member for member in members if (member["language"] or "") == language]
                ran = {member["task"] for member in subset}
                remaining = sum(1 for name, lang in corpus_names if (lang or "") == language and name not in ran)
                groups.append(_group(kind, language or None, subset, remaining))
        else:
            ran = {member["task"] for member in members}
            remaining = sum(1 for name, _lang in corpus_names if name not in ran)
            groups.append(_group(kind, None, members, remaining))
    groups.sort(key=lambda group: (
        -group["tasks"]["passed"] / group["tasks"]["total"],
        -group["tasks"]["total"],
        -len(corpus.get(group["kind"], [])),
        group["kind"],
        group["language"] or "",
    ))
    return groups


def group_name(group: Mapping[str, Any]) -> str:
    noun = KIND_NOUNS.get(group["kind"], group["kind"])
    language = group.get("language")
    return f"{LANGUAGE_NAMES.get(language, language)} {noun}" if language else noun


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _percent(value: float) -> str:
    return f"{round(value * 100)}"


def interval_text(interval: Mapping[str, float]) -> str:
    return f"{_percent(interval['low'])}–{_percent(interval['high'])}%"


def settle_steps(
    groups: Sequence[Mapping[str, Any]],
    corpus: Mapping[str, Sequence[tuple[str, str | None]]],
) -> list[dict[str, Any]]:
    """Which task sets could settle which unsettled groups, if their new tasks all go one way."""
    reachable = [
        group for group in groups
        if not group["settled"] and group["more_tasks_needed"] is not None
        and 0 < group["more_tasks_needed"] <= group["remaining_in_corpus"]
    ]
    steps = []
    real_tasks = sorted(name for kind, tasks in corpus.items() if kind != EXERCISE for name, _language in tasks)
    real_command = " \\\n".join([
        "python3 -m evals.run_suite",
        *(shlex.quote(f"evals/tasks/real/{name}") for name in real_tasks),
        "--attempts 1",
    ])
    for is_exercise, name, command in (
        (False, f"all {len(real_tasks)} real tasks", real_command),
        (True, f"all {len(corpus.get(EXERCISE, []))} Polyglot exercises", "python3 -m evals.run_suite --attempts 1"),
    ):
        chosen = [group for group in reachable if (group["kind"] == EXERCISE) == is_exercise]
        if chosen:
            steps.append({
                "task_set": name,
                "command": command,
                "groups": [group_name(group) for group in chosen],
                "adds": [f"{group['remaining_in_corpus']} {group_name(group)}" for group in chosen],
            })
    return steps


def reading(
    groups: Sequence[Mapping[str, Any]],
    overall: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]] = (),
) -> str:
    """The plain-words reading printed under the table."""
    settled = {call: [group_name(group) for group in groups if group["call"] == call] for call in ("local", "frontier")}
    sentences = []
    if settled["local"] or settled["frontier"]:
        parts = []
        if settled["local"]:
            parts.append(f"local for {_join(settled['local'])}")
        if settled["frontier"]:
            parts.append(f"frontier for {_join(settled['frontier'])}")
        sentences.append("Settled: " + "; ".join(parts) + ".")
    else:
        sentences.append("Nothing is settled yet.")
    tasks = overall["tasks"]
    sentences.append(f"{tasks['passed']} of {tasks['total']} tasks passed ({interval_text(overall['interval'])}).")
    try_local = [group_name(group) for group in groups if not group["settled"] and group["first_try"] == "local"]
    try_frontier = [group_name(group) for group in groups if not group["settled"] and group["first_try"] == "frontier"]
    if try_local:
        sentences.append(f"Try local first, with verification, for {_join(try_local)}.")
    if try_frontier:
        sentences.append(f"Send {_join(try_frontier)} to a frontier model for now.")
    for step in steps:
        sentences.append(f"Running {step['task_set']} once could settle {_join(step['groups'])}; "
                         f"it adds {_join(step['adds'])}.")
    return " ".join(sentences)


# ---- choosing the setup ------------------------------------------------------------


def _setup_rows(suites: Sequence[tuple[Path, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for _path, suite in suites:
        setup = suite.get("setup") or {}
        key = (setup["id"], str(suite.get("machine_id") or ""))
        row = rows.setdefault(key, {
            "setup_id": setup["id"],
            "label": setup_label(setup),
            "machine_id": suite.get("machine_id"),
            "runs": 0,
        })
        row["runs"] += 1
    return sorted(rows.values(), key=lambda row: (row["label"], row["setup_id"]))


def _match_setup(wanted: str, rows: Sequence[Mapping[str, Any]]) -> str | None:
    ids = {row["setup_id"] for row in rows}
    if wanted in ids:
        return wanted
    prefixed = {setup_id for setup_id in ids if setup_id.startswith(wanted)} if len(wanted) >= 6 else set()
    return next(iter(prefixed)) if len(prefixed) == 1 else None


def build_policy(
    *,
    results_root: Path,
    repo_root: Path = REPO_ROOT,
    setup: str | None = None,
    base_url: str = settings.BUILTIN_BASE_URL,
    machine_id: str | None = None,
    get_json: Callable[..., Mapping[str, Any]] = http_get_json,
    api_key: Callable[[], str | None] = lambda: None,
) -> dict[str, Any]:
    """Return the routing-policy document; ``status`` says whether it holds a policy."""
    suites = load_suites(results_root, repo_root)
    document: dict[str, Any] = {
        "record_type": "routing_policy",
        "schema_version": 1,
        "status": "ok",
        "setup": None,
        "machine_id": machine_id,
        "bar": BAR,
        "min_tasks": MIN_TASKS,
        "sources": [],
        "not_counted": [],
        "groups": [],
        "overall": None,
        "reading": None,
        "message": None,
        "setups": [],
    }
    if not suites:
        document["status"] = "no_runs"
        document["message"] = (
            f"No suite runs in {results_root}. Run the Route 10 preset from the Bench page "
            "(./localgauge serve, then open http://127.0.0.1:8000/bench), then run ./localgauge route again. "
            "Single python3 -m evals.run_task results are not used."
        )
        return document
    on_machine = [item for item in suites if (item[1].get("machine_id") or None) == machine_id]
    document["setups"] = _setup_rows(suites)
    rows_here = _setup_rows(on_machine)
    where = f"on {machine_id}" if machine_id else "without a machine label"
    chosen: str | None = None
    note = None
    if setup is not None:
        chosen = _match_setup(setup, rows_here)
        if chosen is None:
            document["status"] = "other_setup"
            document["message"] = f"None of your runs {where} match setup {setup}."
            return document
    else:
        problem = ""
        try:
            key = api_key()
            detection = detect_resident_setup(
                base_url,
                [suite for _path, suite in on_machine],
                get_json=lambda url: get_json(url, timeout=3, **({"api_key": key} if key else {})),
            )
        except (OSError, ValueError, TypeError) as error:
            detection = None
            problem = settings.server_problem(base_url, error)
            problem = problem[0].upper() + problem[1:]
        if detection and detection.get("status") == "recognised":
            chosen = detection["setup_id"]
        elif detection is None and len(rows_here) == 1:
            chosen = rows_here[0]["setup_id"]
            note = f"{problem}; using the only setup in your runs."
        else:
            document["status"] = "other_setup"
            if detection is None:
                document["message"] = f"{problem}, so the setup running now is unknown."
            else:
                alias = detection.get("alias") or "the model running now"
                document["message"] = f"None of your runs {where} used the setup running now ({alias})."
            return document
    selected = [item for item in on_machine if item[1]["setup"]["id"] == chosen]
    setup_record = selected[-1][1]["setup"]
    document["setup"] = {"id": chosen, "label": setup_label(setup_record), "model": setup_record.get("model")}
    tasks, not_counted, sources = pool_tasks(selected, repo_root)
    document["not_counted"] = not_counted
    document["sources"] = sources
    document["message"] = note
    if len(tasks) <= 1:
        document["status"] = "one_task" if tasks else "nothing_counted"
        document["tasks"] = [
            {"task": entry["task"], "passed": entry["passed"], "attempts": {"passed": entry["passes"], "total": entry["attempts"]}}
            for entry in tasks.values()
        ]
        seconds = [entry["wall_seconds"] / entry["attempts"] for entry in tasks.values() if entry["wall_seconds"]]
        document["route_10_minutes_estimate"] = (
            max(1, round(sum(seconds) / len(seconds) * PRESET_TASKS / 60)) if seconds else None
        )
        return document
    corpus = _corpus(repo_root)
    groups = build_groups(tasks, corpus)
    remaining = sum(len(names) for names in corpus.values()) - len(tasks)
    overall = _group("all", None, list(tasks.values()), max(remaining, 0))
    overall.pop("languages")
    document["groups"] = groups
    document["overall"] = overall
    steps = settle_steps(groups, corpus)
    document["to_settle"] = steps
    document["reading"] = reading(groups, overall, steps)
    return document


# ---- output -----------------------------------------------------------------------


def _first_try_text(group: Mapping[str, Any]) -> str:
    return "local, verify" if group["first_try"] == "local" else "frontier"


def _kind_cell(group: Mapping[str, Any]) -> str:
    return f"{group['kind']} · {group['language']}" if group.get("language") else group["kind"]


def _failures(categories: Mapping[str, int]) -> str:
    return ", ".join(f"{name} ×{count}" for name, count in categories.items()) or "no failure category"


def render_text(document: Mapping[str, Any], *, saved: str | None = None) -> str:
    status = document["status"]
    lines: list[str] = []
    if status == "no_runs":
        return document["message"]
    if status == "other_setup":
        lines.append(document["message"])
        if document["setups"]:
            lines.append("Your runs:")
            for row in document["setups"]:
                machine = row["machine_id"] or "no machine label"
                runs = f"{row['runs']} run{'s' if row['runs'] != 1 else ''}"
                lines.append(f"  {row['setup_id'][:12]}  {row['label']}  ({machine}, {runs})")
            if all((row["machine_id"] or None) != document["machine_id"] for row in document["setups"]):
                label = document["machine_id"] or "none"
                lines.append(f"None of them has this machine's saved label ({label}); "
                             "./localgauge doctor --write saves one, and new runs carry it.")
            else:
                lines.append("Pick one with ./localgauge route --setup ID.")
        return "\n".join(lines)
    setup = document["setup"]
    machine = document["machine_id"] or "no machine label"
    lines.append(f"Routing policy for {setup['label']} on {machine}")
    if document.get("message"):
        lines.append(document["message"])
    if status in ("one_task", "nothing_counted"):
        if status == "one_task":
            task = document["tasks"][0]
            verdict = "passed" if task["passed"] else "failed"
            lines.append(f"1 of 1 task {verdict} ({task['task']}). That's one task, not a policy.")
        else:
            lines.append("No task results could be counted.")
        estimate = document.get("route_10_minutes_estimate")
        pace = f" (about {estimate} minutes at the pace of your earlier runs)" if estimate else ""
        lines.append(f"Run the Route 10 preset from the Bench page{pace} for a first policy.")
        lines.extend(_not_counted_lines(document))
        return "\n".join(lines)
    runs = len(document["sources"])
    overall = document["overall"]
    lines.append(
        f"From {runs} run{'s' if runs != 1 else ''}: {overall['tasks']['total']} tasks, "
        f"{overall['attempts']['total']} attempts. Bar: half the tasks pass. "
        f"A call needs {document['min_tasks']} tasks in a group."
    )
    lines.append("")
    rows = [("kind", "tasks", "attempts", "range", "call", "first try")]
    for group in [*document["groups"], overall]:
        rows.append((
            _kind_cell(group),
            f"{group['tasks']['passed']}/{group['tasks']['total']}",
            f"{group['attempts']['passed']}/{group['attempts']['total']}",
            interval_text(group["interval"]),
            CALL_TEXT[group["call"]],
            _first_try_text(group),
        ))
    widths = [max(len(row[index]) for row in rows) for index in range(len(rows[0]) - 1)]
    for row in rows:
        lines.append("  ".join(cell.ljust(width) for cell, width in zip(row, widths)) + "  " + row[-1])
    failed = [(group, task) for group in document["groups"] for task in group["failed_tasks"]]
    if failed:
        lines.append("")
        lines.append("Failed tasks:")
        for group, task in failed:
            lines.append(f"  {task['task']} ({_kind_cell(group)}): {_failures(task['failure_categories'])}")
    lines.append("")
    lines.append(document["reading"])
    for step in document.get("to_settle") or []:
        command = step["command"]
        if "\n" in command:
            lines.append(f"  {step['task_set']}:")
            lines.extend(f"    {line}" for line in command.splitlines())
        else:
            lines.append(f"  {step['task_set']}: {command}")
    lines.extend(_not_counted_lines(document))
    lines.append("")
    lines.append(f"Saved {saved}" if saved else "Save this policy with: ./localgauge route --write")
    return "\n".join(lines)


def _not_counted_lines(document: Mapping[str, Any]) -> list[str]:
    skipped = document.get("not_counted") or []
    if not skipped:
        return []
    by_reason: dict[str, int] = {}
    for item in skipped:
        by_reason[item["text"]] = by_reason.get(item["text"], 0) + 1
    parts = [f"{count} because {text}" for text, count in by_reason.items()]
    noun = "result" if len(skipped) == 1 else "results"
    return [f"Not counted: {len(skipped)} task {noun} ({'; '.join(parts)}). --json lists them."]


def write_policy(document: Mapping[str, Any], path: Path) -> None:
    """Save the policy atomically: a temporary file in the same folder, then one rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(document, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="localgauge route",
        description=(
            "Turn your own verified suite runs into a first routing policy: for each kind of task, "
            "whether to try the local model first or send it to a frontier model, and how sure that is."
        ),
        epilog=(
            "Reads results/runs/ for one setup on this machine (the saved machine label). Counts tasks, "
            "not attempts; a task passed when most of its attempts passed. Calls need 5 tasks in a group.\n\n"
            "examples:\n"
            "  ./localgauge route\n"
            "  ./localgauge route --json\n"
            "  ./localgauge route --write"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    command.add_argument("--setup", metavar="ID",
                         help="setup id (or its first 6+ characters) to read; default: the setup the server runs now")
    command.add_argument("--json", action="store_true", help="print the policy as one JSON document")
    command.add_argument("--write", action="store_true", help=f"also save the policy to {POLICY_PATH}")
    return command


def main(
    arguments: list[str] | None = None,
    *,
    repo_root: Path = REPO_ROOT,
    results_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
    get_json: Callable[..., Mapping[str, Any]] = http_get_json,
) -> int:
    """Print the policy; ``results_dir`` (default: the repo's results/) holds runs/ and the saved file."""
    args = parser().parse_args(arguments)
    try:
        resolved = settings.resolve(environ=environ, detect=False)
    except settings.SettingsError as error:
        print(f"route stopped: {error}", file=sys.stderr)
        return 1
    results = results_dir if results_dir is not None else repo_root / "results"
    document = build_policy(
        results_root=results / "runs",
        repo_root=repo_root,
        setup=args.setup,
        base_url=resolved.base_url,
        machine_id=resolved.machine_id,
        get_json=get_json,
        api_key=lambda: settings.endpoint_key(resolved, environ),
    )
    saved = None
    if args.write and document["status"] == "ok":
        target = results / POLICY_PATH.name
        write_policy(document, target)
        saved = str(POLICY_PATH) if results_dir is None else str(target)
    if args.json:
        print(json.dumps(document, indent=2))
    else:
        text = render_text(document, saved=saved)
        if args.write and document["status"] != "ok":
            text += "\nNothing was saved."
        print(text)
    return 0 if document["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
