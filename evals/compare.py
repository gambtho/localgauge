#!/usr/bin/env python3
"""Compare a local model with a frontier model from saved compare-1 records."""

from __future__ import annotations

import argparse
import calendar
import json
import math
import random
import statistics
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from evals import compare_profile
from evals.catalogue import TAGS, ClaimSet, ClaimTask, load_claim_set, read_document, task_key
from evals.private_tasks import refuse_public_folders
from evals.schema2 import sandbox_name

DEFAULT_CATALOGUE = Path(__file__).resolve().parent / "catalogue.json"
ATTEMPTS = 3
EASY_PASSES = 2
DRAWS = 10_000
SEED = 20261216
MIN_FRONTIER_RATE = 0.5
MIN_GROUP_TASKS = 20
MIN_DIRECTION_TASKS = 5
VIABLE_LOW = 0.5
# Name, lowest R, lowest interval end (the tier below, or 35% for the first), tasks needed.
TIERS = (
    ("50% supplemental", 0.50, 0.35, 40),
    ("70% selective replacement", 0.70, 0.50, 40),
    ("85% daily-use alternative", 0.85, 0.70, 40),
    ("95% potential default", 0.95, 0.85, 60),
)
# How far short of the time limit, counted from its first request, a timed-out attempt's last request may
# end and still be the one the limit cut off. Pi sends its first request a second or two into an attempt.
CUT_OFF_SLACK_SECONDS = 30
PROMPT_SIZES = (("under 32K", 32 * 1024), ("32K to 64K", 64 * 1024 + 1), ("over 64K", math.inf))
# What must match before two attempts at one task can be set side by side.
MATCHED = ("task_version", "prepared_sha256", "scoring rule", "sandbox", "Pi options")


def _count(number: int, noun: str, plural: str | None = None) -> str:
    return f"{number} {noun if number == 1 else plural or noun + 's'}"


def _percent(value: float) -> str:
    return f"{value:.1%}"


# Reading records


@dataclass
class Row:
    """One model's scored attempts, by claim-set task key."""

    name: str
    model: str | None = None
    setup_id: str | None = None
    endpoint: str | None = None
    attempts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    files: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)
    refused: list[dict[str, str]] = field(default_factory=list)
    stops: list[dict[str, str]] = field(default_factory=list)
    extra: list[dict[str, Any]] = field(default_factory=list)

    def passes(self, key: str) -> int:
        return sum(bool(attempt["pass"]) for attempt in self.attempts[key])


def read_records(paths: Iterable[Path]) -> list[dict[str, Any]]:
    """Read every task record in the files and folders given, oldest first, each run once."""
    records = {}
    for path in paths:
        if not path.exists():
            raise ValueError("a file or folder given for saved results doesn't exist")
        for source in sorted(path.rglob("*.json")) if path.is_dir() else [path]:
            try:
                document = json.loads(source.read_text())
            except OSError as error:
                # The path can hold a private task's name.
                raise ValueError(f"a saved result can't be read: {error.strerror}") from None
            if isinstance(document, dict) and document.get("record_type") == "task_run":
                if records.setdefault(document.get("run_id") or str(source), document) != document:
                    raise ValueError("two different records share one run id")
    return sorted(records.values(), key=lambda record: str(record.get("started_at")))


def _refusal(record: Mapping[str, Any]) -> str | None:
    """Say why a record can't enter any comparison, or None."""
    comparison = record.get("comparison") or {}
    setup = record.get("setup") or {}
    if comparison.get("profile") != compare_profile.NAME:
        return f"not a {compare_profile.NAME} run"
    if not comparison.get("eligible"):
        return "; ".join(comparison.get("ineligible_reasons") or ["marked as not comparable"])
    if setup.get("roles") or setup.get("route"):
        return "more than one model took part"
    if not (record.get("task_set") or {}).get("version"):
        return "no task version"
    if any(not attempt.get("prepared_sha256") for attempt in record.get("attempts") or []):
        return "no prepared_sha256"
    return None


def _cut_off_at_limit(attempt: Mapping[str, Any], requests: Sequence[Mapping[str, Any]]) -> bool | None:
    """Say whether the last request was still running when the time limit ended the attempt, or None if unknown.

    The attempt starts before its first request, so a last request that ends a full time limit after the
    first one began was running at the limit, give or take CUT_OFF_SLACK_SECONDS.
    """
    limit = attempt.get("timeout_seconds") or attempt.get("elapsed_wall_seconds")
    last = requests[-1] if requests else {}
    try:
        first = datetime.fromisoformat(str(requests[0]["started_at"]))
        ended = datetime.fromisoformat(str(last["started_at"])) + timedelta(seconds=float(last["wall_seconds"]))
        return (ended - first).total_seconds() >= float(limit) - CUT_OFF_SLACK_SECONDS
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _failed(request: Mapping[str, Any]) -> bool:
    status = request.get("response_status")
    return "error" in request or (isinstance(status, int) and status >= 400)


def infrastructure_stop(attempt: Mapping[str, Any]) -> str | None:
    """Say why an attempt ended on a provider, connection or setup failure, or None if it counts.

    Running out of time or tokens counts as the model's own result. So does a failed
    request that a later one made good.
    """
    if reason := attempt.get("infrastructure_error"):
        return str(reason)
    if attempt.get("pass") or attempt.get("limit_stop") == "token_limit":
        return None
    errors = attempt.get("request_errors") or []
    requests = (attempt.get("metrics") or {}).get("server_requests") or []
    if not errors and not requests:
        return None if attempt.get("timed_out") else "no request reached the model"
    ended = requests or errors
    last = ended[-1]
    status = last.get("response_status")
    refused = isinstance(status, int) and status >= 400
    if not _failed(last):
        return None
    # The time limit cuts off the request in flight, and the proxy logs that one as a failure: a disconnect,
    # or a 502 when the cut-off lands while it reads the reply. That failure is the timeout, whatever its status,
    # so long as the request ran until the limit. Without timings, only a failure with no error status is
    # taken as the cut-off. A failure just before it still means the provider or connection was failing.
    if attempt.get("timed_out") and not (len(ended) > 1 and _failed(ended[-2])):
        cut_off = _cut_off_at_limit(attempt, requests)
        if cut_off or (cut_off is None and not refused):
            return None
    return f"the last request failed ({status if refused else 'connection or stream error'})"


def build_row(name: str, records: Iterable[Mapping[str, Any]], claim: ClaimSet) -> Row:
    """Sort one model's records into scored attempts, infrastructure stops and refusals."""
    row = Row(name)
    tasks = {task.key: task for task in claim.tasks}
    scored: dict[str, list[tuple[tuple[Any, ...], dict[str, Any]]]] = {}
    setups = {}
    for record in records:
        key = task_key(str(record.get("task")), record.get("private_set_sha256"))
        task = tasks.get(key)
        if task is None:
            continue
        # Run ids and error text can hold a private task's name.
        shown = {"task": task.display, "run": str(record.get("run_id")).replace(str(record.get("task")), task.display)}
        if reason := _refusal(record):
            row.refused.append({"row": name, **shown, "reason": reason})
            continue
        setups[record["setup"]["id"]] = record
        if record.get("aborted"):
            detail = str(record["aborted"]).split(":", 1)[0]
            row.stops.append({"row": name, **shown, "reason": f"the run stopped early ({detail})"})
        for attempt in record.get("attempts") or []:
            if reason := infrastructure_stop(attempt):
                row.stops.append({"row": name, **shown, "reason": reason})
                continue
            rule = ((attempt.get("verification") or {}).get("ignored_files") or {}).get("rule")
            files = (record["task_set"]["version"], attempt["prepared_sha256"], rule, sandbox_name(record),
                     json.dumps(record["setup"].get("pi_options"), sort_keys=True))
            scored.setdefault(key, []).append((files, dict(attempt)))
    if len(setups) > 1:
        raise ValueError(f"{name} records come from {len(setups)} setups; give one model with one set of settings")
    for record in setups.values():
        row.model, row.setup_id = record["setup"].get("model"), record["setup"]["id"]
        row.endpoint = record["comparison"].get("endpoint")
    for task in claim.tasks:
        found = scored.get(task.key, [])
        # The earliest runs' attempts count whatever they scored, so running a task again can't improve its result.
        kept = found[:ATTEMPTS]
        if len(found) > ATTEMPTS:
            row.extra.append({"row": name, "task": task.display, "attempts": len(found) - ATTEMPTS})
        if len(kept) < ATTEMPTS:
            row.problems[task.key] = f"{name} has {len(kept)} of {ATTEMPTS} attempts" if kept else f"{name} has no attempts"
        if kept:
            row.files[task.key] = kept[0][0]
            row.attempts[task.key] = [attempt for _files, attempt in kept]
        for files, _attempt in kept:
            if files != row.files[task.key]:
                row.problems[task.key] = f"{name} attempts used different {_differences(row.files[task.key], files)}"
    return row


def _differences(left: Sequence[Any], right: Sequence[Any]) -> str:
    return ", ".join(label for label, a, b in zip(MATCHED, left, right) if a != b)


def pairing_problems(claim: ClaimSet, first: Row, second: Row) -> list[dict[str, str]]:
    """List each claim-set task that doesn't have matching, complete attempts on both sides."""
    problems = []
    for task in claim.tasks:
        reason = "; ".join(row.problems[task.key] for row in (first, second) if task.key in row.problems)
        if not reason and first.files[task.key] != second.files[task.key]:
            reason = f"the two sides have different {_differences(first.files[task.key], second.files[task.key])}"
        if reason:
            problems.append({"task": task.display, "reason": reason})
    return problems


# Scoring


def bootstrap_interval(groups: Sequence[tuple[int, int]], *, draws: int = DRAWS, rng: random.Random | None = None) -> tuple[float, float]:
    """Return R's 95% interval by resampling repositories, given each one's (local, frontier) passes.

    A draw in which the frontier model passed nothing counts as infinite.
    """
    rng = rng or random.Random(SEED)
    ratios = []
    for _ in range(draws):
        sample = rng.choices(groups, k=len(groups))
        frontier = sum(group[1] for group in sample)
        ratios.append(sum(group[0] for group in sample) / frontier if frontier else math.inf)
    ratios.sort()
    return ratios[int(0.025 * draws)], ratios[int(0.975 * draws) - 1]


def score(tasks: Sequence[ClaimTask], local: Row, frontier: Row) -> dict[str, Any]:
    """Score paired tasks: both rates, R and its interval, or the reason there is no R."""
    groups: dict[str, list[int]] = {}
    for task in tasks:
        group = groups.setdefault(task.repo, [0, 0])
        group[0] += local.passes(task.key)
        group[1] += frontier.passes(task.key)
    result: dict[str, Any] = {"tasks": len(tasks), "repositories": len(groups), "r": None, "interval": None, "refusal": None}
    if not tasks:
        return {**result, "refusal": "no tasks"}
    passes = [sum(group[side] for group in groups.values()) for side in (0, 1)]
    result["local_rate"], result["frontier_rate"] = (count / (ATTEMPTS * len(tasks)) for count in passes)
    if result["frontier_rate"] < MIN_FRONTIER_RATE:
        result["refusal"] = f"the frontier model passed under 50% ({_percent(result['frontier_rate'])}), so the tasks are too hard or faulty"
        return result
    low, high = bootstrap_interval([(a, b) for _repo, (a, b) in sorted(groups.items())])
    result["r"] = passes[0] / passes[1]
    result["interval"] = {"low": low, "high": high}
    return result


def tier_verdicts(
    overall: Mapping[str, Any], non_easy: Mapping[str, Any], held_out: Mapping[str, Any], blockers: Sequence[str],
) -> list[dict[str, Any]]:
    """Judge each tier, with every reason it isn't shown. ``blockers`` rule out all of them."""
    verdicts = []
    for name, lowest_r, lowest_end, tasks_needed in TIERS:
        reasons = list(blockers)
        if overall["tasks"] < tasks_needed:
            reasons.append(f"{_count(overall['tasks'], 'task')}; this tier needs {tasks_needed}")
        if overall["r"] is None:
            if overall["refusal"] not in reasons:
                reasons.append(overall["refusal"])
        else:
            if overall["r"] < lowest_r:
                reasons.append(f"R is {_percent(overall['r'])}; this tier needs {lowest_r:.0%}")
            if overall["interval"]["low"] < lowest_end:
                reasons.append(f"the interval's low end is {_percent(overall['interval']['low'])}; this tier needs {lowest_end:.0%}")
        for label, group in (("non-easy", non_easy), ("held-out", held_out)):
            if group["tasks"] < MIN_GROUP_TASKS:
                reasons.append(f"{_count(group['tasks'], f'{label} task')}; a tier needs {MIN_GROUP_TASKS}")
            elif group["r"] is None:
                reasons.append(f"no R on {label} tasks: {group['refusal']}")
            elif group["r"] < lowest_end:
                reasons.append(f"R on {label} tasks is {_percent(group['r'])}; this tier needs {lowest_end:.0%}")
        verdict = "not shown" if reasons else "confirmed" if overall["interval"]["low"] >= lowest_r else "supported"
        verdicts.append({"name": name, "verdict": verdict, "reasons": reasons})
    return verdicts


def category(tag: str, tasks: Sequence[ClaimTask], local: Row, frontier: Row) -> dict[str, Any]:
    """Describe one tag, saying only as much as its number of tasks supports."""
    if len(tasks) < MIN_DIRECTION_TASKS:
        return {"tag": tag, "tasks": len(tasks), "shows": "tasks only", "task_names": [task.display for task in tasks]}
    scored = score(tasks, local, frontier)
    if len(tasks) < MIN_GROUP_TASKS:
        del scored["r"]
        return {"tag": tag, "shows": "direction only", **scored}
    viable = scored["r"] is not None and scored["interval"]["low"] >= VIABLE_LOW
    return {"tag": tag, "shows": "looks viable" if viable else "R", **scored}


def _cutoff(value: str | None) -> date | None:
    """Read YYYY-MM-DD, or YYYY-MM as the last day of that month."""
    if value is None:
        return None
    if len(value) == 7:
        year, month = int(value[:4]), int(value[5:])
        return date(year, month, calendar.monthrange(year, month)[1])
    return date.fromisoformat(value)


def after_cutoff(claim: ClaimSet, models: Sequence[str], path: Path | None, local: Row, frontier: Row) -> dict[str, Any]:
    """Score the tasks whose solution became public after every compared model's training cutoff."""
    listed = read_document(path)[0]["models"] if path else {}
    cutoffs = {model: _cutoff((listed.get(model) or {}).get("cutoff")) for model in models}
    known = [cutoff for cutoff in cutoffs.values() if cutoff is not None]
    unknown = sorted(model for model, cutoff in cutoffs.items() if cutoff is None)
    tasks = [] if unknown else [
        task for task in claim.tasks if task.public_date is not None and task.public_date > max(known)
    ]
    result = score(tasks, local, frontier)
    if unknown:
        result["refusal"] = f"no training cutoff for {', '.join(unknown)}, so no task counts as after it"
    return {**result, "proxy_dates": sum(task.proxy_date for task in tasks)}


def measures(row: Row) -> dict[str, Any]:
    """Work out the engineering measures that scored attempts already support."""
    attempts = [attempt for rows in row.attempts.values() for attempt in rows]
    passes = sum(bool(attempt["pass"]) for attempt in attempts)
    seconds = sum(float(attempt.get("elapsed_wall_seconds") or 0) for attempt in attempts)
    tokens = [(attempt.get("metrics") or {}).get("generated_tokens") for attempt in attempts]
    reached, not_reached, before = [], 0, 0
    for rows in row.attempts.values():
        first = next((number for number, attempt in enumerate(rows) if attempt["pass"]), None)
        if first is None:
            not_reached += 1
            continue
        before += first
        reached.append(sum(float(attempt.get("elapsed_wall_seconds") or 0) for attempt in rows[:first + 1]))
    sizes = {label: {"attempts": 0, "passes": 0} for label in (*(label for label, _limit in PROMPT_SIZES), "unknown")}
    for attempt in attempts:
        prompts = [
            size for request in (attempt.get("metrics") or {}).get("server_requests") or []
            if (size := ((request.get("payload") or {}).get("usage") or {}).get("prompt_tokens")) is not None
        ]
        label = next(label for label, limit in PROMPT_SIZES if max(prompts) < limit) if prompts else "unknown"
        sizes[label]["attempts"] += 1
        sizes[label]["passes"] += bool(attempt["pass"])
    return {
        "attempts": len(attempts),
        "passes": passes,
        "accepted_per_hour": passes * 3600 / seconds if seconds else None,
        "accepted_per_million_generated_tokens":
            passes * 1e6 / sum(tokens) if tokens and None not in tokens and sum(tokens) else None,
        "seconds_to_accepted_change": {"median": statistics.median(reached) if reached else None, "not_reached": not_reached},
        "attempts_before_first_pass": before,
        "failed_requests": sum(int((attempt.get("metrics") or {}).get("failed_requests") or 0) for attempt in attempts),
        "flagged_runs": sum(bool(attempt.get("needed_intervention")) for attempt in attempts),
        "pass_rate_by_largest_prompt": sizes,
    }


def _easy_tasks(path: Path | None, claim: ClaimSet, local: Row) -> tuple[set[str], list[str], str | None]:
    """Return the easy task keys, what stops a verdict, and the label file's hash."""
    document, sha256 = read_document(path) if path else ({"tasks": {}}, None)
    labels = {
        task.key: label for task in claim.tasks
        if (label := document["tasks"].get(task.key)) is not None
        and [label["task_version"], label["prepared_sha256"]] == list(local.files.get(task.key, ())[:2])
    }
    blockers = []
    if missing := len(claim.tasks) - len(labels):
        blockers.append(f"{_count(missing, 'task')} {'has' if missing == 1 else 'have'} no easy label")
    if local.model is not None and local.model == document.get("model"):
        blockers.append("this model set the easy labels")
    return {key for key, label in labels.items() if label["easy"]}, blockers, sha256


def compare(
    claim: ClaimSet, local: Row, frontier: Row, *, second: Row | None = None,
    easy_labels: Path | None = None, cutoffs: Path | None = None,
) -> dict[str, Any]:
    """Build the whole report. Nothing is scored unless every claim-set task is complete and matched."""
    rows = [row for row in (local, frontier, second) if row is not None]
    models = [row.model for row in (local, frontier) if row.model]
    problems = pairing_problems(claim, local, frontier)
    easy, blockers, easy_sha256 = _easy_tasks(easy_labels, claim, local)
    incomplete = f"{len(problems)} of {_count(len(claim.tasks), 'task')} can't be compared yet" if problems else None

    def scored(wanted: Callable[[ClaimTask], bool]) -> dict[str, Any]:
        tasks = [task for task in claim.tasks if wanted(task)]
        if incomplete:
            return {"tasks": len(tasks), "r": None, "interval": None, "refusal": incomplete}
        return score(tasks, local, frontier)

    overall = scored(lambda task: True)
    non_easy = scored(lambda task: task.key not in easy)
    held_out = scored(lambda task: task.held_out)
    report: dict[str, Any] = {
        "claim_set": {"id": claim.id, "sha256": claim.sha256},
        "catalogues": list(claim.catalogues),
        "easy_labels_sha256": easy_sha256,
        "cutoffs_sha256": read_document(cutoffs)[1] if cutoffs else None,
        "bootstrap": {"draws": DRAWS, "seed": SEED, "resampled": "repositories"},
        "rows": [
            *({"row": row.name, "status": "ok", "model": row.model, "endpoint": row.endpoint, "setup_id": row.setup_id,
               **measures(row)} for row in rows),
            {"row": "escalated", "status": "not available"},
        ],
        "overall": overall,
        "non_easy": non_easy,
        "held_out": held_out,
        "tiers": tier_verdicts(overall, non_easy, held_out, blockers),
        "categories": [],
        "after_cutoff": None,
        "without_checked_tasks": None,
        "second_frontier": None,
        "incomplete_tasks": problems,
        "infrastructure_stops": [stop for row in rows for stop in row.stops],
        "extra_attempts": [extra for row in rows for extra in row.extra],
        "refused_records": [refusal for row in rows for refusal in row.refused],
    }
    if not incomplete:
        report["categories"] = [
            category(tag, [task for task in claim.tasks if tag in task.tags], local, frontier) for tag in TAGS
        ]
        report["after_cutoff"] = after_cutoff(claim, models, cutoffs, local, frontier)
        if any(set(task.checked_by) & set(models) for task in claim.tasks):
            report["without_checked_tasks"] = scored(lambda task: not set(task.checked_by) & set(models))
    if second is not None:
        gaps = pairing_problems(claim, second, frontier)
        report["second_frontier"] = score(claim.tasks, second, frontier) if not gaps else {
            "tasks": len(claim.tasks), "r": None, "interval": None,
            "refusal": f"{len(gaps)} of {_count(len(claim.tasks), 'task')} can't be compared yet",
        }
    return report


def label_easy(claim: ClaimSet, row: Row) -> dict[str, Any]:
    """Label each task easy if the standard local setup passed at least 2 of its 3 attempts."""
    if row.endpoint not in (None, compare_profile.LOCAL):
        raise ValueError("easy labels need a local run")
    if row.problems:
        raise ValueError(f"{_count(len(row.problems), 'task')} {'is' if len(row.problems) == 1 else 'are'} incomplete, so nothing was frozen")
    return {
        "schema_version": 1,
        "profile": compare_profile.NAME,
        "model": row.model,
        "setup_id": row.setup_id,
        "claim_set_sha256": claim.sha256,
        "tasks": {
            task.key: {
                "passes": row.passes(task.key), "easy": row.passes(task.key) >= EASY_PASSES,
                "task_version": row.files[task.key][0], "prepared_sha256": row.files[task.key][1],
            } for task in claim.tasks
        },
    }


# Printing


def _finite(value: Any) -> Any:
    """Replace infinity, which JSON can't hold, with null."""
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return None if value == math.inf else value


def _score_text(result: Mapping[str, Any], *, show_r: bool = True) -> str:
    parts = [_count(result["tasks"], "task")]
    if "repositories" in result:
        parts[0] += f" from {_count(result['repositories'], 'repository', 'repositories')}"
    if "local_rate" in result:
        parts.append(f"local {_percent(result['local_rate'])}, frontier {_percent(result['frontier_rate'])}")
    if result["refusal"]:
        parts.append(f"no R: {result['refusal']}")
    else:
        low, high = result["interval"]["low"], result["interval"]["high"]
        ends = ["no upper limit" if end == math.inf else _percent(end) for end in (low, high)]
        interval = f"95% interval {' to '.join(ends)}"
        parts.append(f"R {_percent(result['r'])} ({interval})" if show_r else interval)
    return "; ".join(parts)


def _number(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.1f}"


def markdown(report: Mapping[str, Any]) -> str:
    """Render the report for a terminal or a Markdown page."""
    lines = [
        "# Model comparison", "",
        f"- Claim set: {report['claim_set']['id']} `{report['claim_set']['sha256']}`",
        *(f"- Catalogue: `{sha256}`" for sha256 in report["catalogues"]),
        f"- Easy labels: `{report['easy_labels_sha256'] or 'none'}`",
        f"- Training cutoffs: `{report['cutoffs_sha256'] or 'none'}`",
        f"- Interval: {report['bootstrap']['draws']:,} draws of whole repositories, seed {report['bootstrap']['seed']}",
        "", "## Score", "", f"- All tasks: {_score_text(report['overall'])}",
        f"- Non-easy tasks: {_score_text(report['non_easy'])}",
        f"- Held-out tasks: {_score_text(report['held_out'])}",
    ]
    if report["after_cutoff"]:
        group = report["after_cutoff"]
        proxies = f"; {_count(group['proxy_dates'], 'date')} from a commit, not a pull request" if group["proxy_dates"] else ""
        lines.append(f"- After cutoff: {_score_text(group)}{proxies}")
    if report["without_checked_tasks"]:
        lines.append(f"- Without tasks a compared model checked: {_score_text(report['without_checked_tasks'])}")
    if report["second_frontier"]:
        lines.append(f"- Second frontier model as local: {_score_text(report['second_frontier'])}")
    lines += ["", "## Tiers", ""]
    for tier in report["tiers"]:
        lines += [f"- {tier['name']}: {tier['verdict']}", *(f"    - {reason}" for reason in tier["reasons"])]
    if report["categories"]:
        lines += ["", "## Categories", ""]
        for group in report["categories"]:
            if "task_names" in group:
                detail = f"{_count(group['tasks'], 'task')}" + (f": {', '.join(group['task_names'])}" if group["task_names"] else "")
            else:
                detail = f"{_score_text(group, show_r='r' in group)}" + (f"; {group['shows']}" if group["shows"] != "R" else "")
            lines.append(f"- {group['tag']}: {detail}")
    lines += ["", "## Rows", ""]
    for row in report["rows"]:
        if row["status"] != "ok":
            lines.append(f"- {row['row']}: {row['status']}")
            continue
        change = row["seconds_to_accepted_change"]
        sizes = ", ".join(f"{label} {size['passes']}/{size['attempts']}"
                          for label, size in row["pass_rate_by_largest_prompt"].items() if size["attempts"])
        lines += [
            f"- {row['row']}: {row['model'] or 'no records'} ({row['endpoint'] or 'unknown endpoint'}), {row['passes']}/{row['attempts']} attempts passed",
            f"    - Accepted tasks per hour: {_number(row['accepted_per_hour'])}",
            f"    - Accepted per million generated tokens: {_number(row['accepted_per_million_generated_tokens'])}",
            f"    - Median seconds to an accepted change: {_number(change['median'])}; not reached on {_count(change['not_reached'], 'task')}",
            f"    - Attempts before a first pass: {row['attempts_before_first_pass']}; failed requests: {row['failed_requests']}; flagged runs: {row['flagged_runs']}",
            f"    - Passes by largest prompt: {sizes or 'none'}",
        ]
    for title, items in (
        ("Tasks that can't be compared", [f"{item['task']}: {item['reason']}" for item in report["incomplete_tasks"]]),
        ("Infrastructure stops, not scored", [f"{item['row']}, {item['task']}: {item['reason']}" for item in report["infrastructure_stops"]]),
        ("Extra attempts, not scored", [f"{item['row']}, {item['task']}: {_count(item['attempts'], 'later attempt')}" for item in report["extra_attempts"]]),
        ("Records refused", [f"{item['row']}, {item['run']}: {item['reason']}" for item in report["refused_records"]]),
    ):
        lines += ["", f"## {title}", "", *([f"- {item}" for item in items] or ["None."])]
    return "\n".join(lines) + "\n"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="localgauge compare", description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Print R, its interval, tier verdicts and groups")
    labels = commands.add_parser("label-easy", help="Freeze which tasks the standard local setup already passes")
    for command in (report, labels):
        command.add_argument("--claim-set", type=Path, required=True)
        command.add_argument("--catalogue", type=Path, action="append",
                             help="Catalogue file; repeat it to add a private one (default: evals/catalogue.json)")
        command.add_argument("--local", type=Path, nargs="+", required=True, help="Record files or folders for the local model")
    report.add_argument("--frontier", type=Path, nargs="+", required=True, help="Record files or folders for the frontier model")
    report.add_argument("--second-frontier", type=Path, nargs="+", help="Another frontier model, scored against the first")
    report.add_argument("--easy-labels", type=Path, help="File written by label-easy")
    report.add_argument("--cutoffs", type=Path, help="Training cutoff of each model")
    report.add_argument("--json", action="store_true", help="Print JSON instead of Markdown")
    labels.add_argument("--output", type=Path, required=True)
    return result


def _run(args: argparse.Namespace) -> None:
    claim = load_claim_set(args.claim_set, args.catalogue or [DEFAULT_CATALOGUE])
    local = build_row("local-only", read_records(args.local), claim)
    if args.command == "label-easy":
        if claim.private_sets:
            refuse_public_folders({"label file": args.output.absolute()})
        document = label_easy(claim, local)
        try:
            with args.output.open("x") as stream:
                stream.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
        except FileExistsError:
            raise ValueError(f"{args.output} already exists; easy labels are set once") from None
        print(f"{_count(sum(row['easy'] for row in document['tasks'].values()), 'easy task')} of {len(document['tasks'])}: {args.output}")
        return
    frontier = build_row("frontier-only", read_records(args.frontier), claim)
    second = build_row("second-frontier", read_records(args.second_frontier), claim) if args.second_frontier else None
    report = compare(claim, local, frontier, second=second, easy_labels=args.easy_labels, cutoffs=args.cutoffs)
    print(json.dumps(_finite(report), indent=2, allow_nan=False) if args.json else markdown(report), end="")


def main(arguments: list[str] | None = None) -> int:
    args = parser().parse_args(arguments)
    try:
        _run(args)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"comparison stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
