"""What each comparison task is (the catalogue) and which tasks a claim rests on (the claim set)."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any


TAGS = (
    "multi-file", "vague-report", "exploration", "planning",
    "test-driven", "recovery", "long", "large-context",
)
MAX_TASKS_PER_REPOSITORY = 3
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ENTRY_FIELDS = {"repo", "change", "license", "held_out", "tags", "solution_public"}


@dataclass(frozen=True)
class ClaimTask:
    """One claim-set task. ``key`` comes from ``task_key``."""

    key: str
    display: str
    private_set: str | None
    repo: str
    change: str
    held_out: bool
    tags: tuple[str, ...]
    public_date: date | None
    proxy_date: bool
    checked_by: tuple[str, ...]


@dataclass(frozen=True)
class ClaimSet:
    id: str
    sha256: str
    catalogues: tuple[str, ...]
    tasks: tuple[ClaimTask, ...]

    @property
    def private_sets(self) -> set[str]:
        return {task.private_set for task in self.tasks if task.private_set}


def read_document(path: Path | str) -> tuple[dict[str, Any], str]:
    """Read a version-1 JSON file and the hash of the bytes that were read."""
    raw = Path(path).read_bytes()
    document = json.loads(raw)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError(f"{Path(path).name} must be a JSON object with schema_version 1")
    return document, hashlib.sha256(raw).hexdigest()


def _entry_error(entry: Any, private_set: str | None) -> str | None:
    if not isinstance(entry, dict) or not _ENTRY_FIELDS <= entry.keys():
        return f"needs {', '.join(sorted(_ENTRY_FIELDS))}"
    if unknown := sorted(entry.keys() - _ENTRY_FIELDS - {"inferred", "checked_by"}):
        return f"has unknown fields: {', '.join(unknown)}"
    if not all(isinstance(entry[field], str) and entry[field] for field in ("repo", "change", "license")):
        return "needs text in repo, change and license"
    if not isinstance(entry["held_out"], bool):
        return "needs held_out true or false"
    if entry["held_out"] and private_set is None:
        return "is held out, so it belongs in a catalogue with a private_set_sha256"
    tags = entry["tags"]
    if not isinstance(tags, list) or len(set(map(str, tags))) != len(tags) or not set(map(str, tags)) <= set(TAGS):
        return f"has tags other than {', '.join(TAGS)}, or a repeated one"
    for field in ("inferred", "checked_by"):
        if not isinstance(entry.get(field, []), list) or not all(isinstance(item, str) for item in entry.get(field, [])):
            return f"needs a list of text in {field}"
    public = entry["solution_public"]
    if not isinstance(public, dict) or not isinstance(public.get("proxy"), bool):
        return "needs solution_public with date and proxy"
    try:
        if public.get("date") is not None:
            date.fromisoformat(public["date"])
    except (TypeError, ValueError):
        return "needs a YYYY-MM-DD date, or null, in solution_public"
    return None


def _displays(tasks: Mapping[str, Any], private_set: str | None) -> dict[str, str]:
    """Name each task for printing. A report can be pasted anywhere, so a private task is only a number:
    its place in the sorted catalogue."""
    if private_set is None:
        return {name: name for name in tasks}
    return {name: f"private-{private_set[:6]}-{number:02d}" for number, name in enumerate(sorted(tasks), 1)}


def _read_catalogue(path: Path | str) -> tuple[str | None, dict[str, Any], str]:
    document, sha256 = read_document(path)
    private_set, tasks = document.get("private_set_sha256"), document.get("tasks")
    if private_set is not None and not _SHA256.fullmatch(str(private_set)):
        raise ValueError("a catalogue's private_set_sha256 must be a SHA-256 or null")
    if not isinstance(tasks, dict) or not tasks:
        raise ValueError("a catalogue needs a non-empty tasks object")
    displays = _displays(tasks, private_set)
    for name, entry in tasks.items():
        if error := _entry_error(entry, private_set):
            raise ValueError(f"catalogue task {displays[name]} {error}")
    return private_set, tasks, sha256


def task_key(name: str, private_set: str | None) -> str:
    """Identify a task. Two private sets can use one name, so a private task's key includes its set."""
    return f"{private_set}/{name}" if private_set else name


def _claim_task(name: str, entry: Mapping[str, Any], private_set: str | None, display: str) -> ClaimTask:
    public = entry["solution_public"]
    return ClaimTask(
        key=task_key(name, private_set),
        display=display,
        private_set=private_set,
        repo=entry["repo"].lower(),
        change=entry["change"],
        held_out=entry["held_out"],
        tags=tuple(entry["tags"]),
        public_date=date.fromisoformat(public["date"]) if public.get("date") else None,
        proxy_date=public["proxy"],
        checked_by=tuple(entry.get("checked_by", ())),
    )


def load_claim_set(path: Path | str, catalogues: Sequence[Path | str]) -> ClaimSet:
    """Join a claim set to its catalogues, and refuse one that breaks the claim-set rules."""
    document, sha256 = read_document(path)
    entries: dict[str | None, dict[str, Any]] = {}
    hashes = []
    for catalogue in catalogues:
        private_set, tasks, catalogue_sha256 = _read_catalogue(catalogue)
        if private_set in entries:
            raise ValueError("two catalogues describe the same task set")
        entries[private_set] = tasks
        hashes.append(catalogue_sha256)

    wanted: list[tuple[str | None, Sequence[str]]] = [(None, document.get("tasks") or [])]
    for reference in document.get("private_sets") or []:
        identity = reference["sha256"]
        if identity not in entries:
            raise ValueError(f"no catalogue describes private set {identity[:12]}; pass it with --catalogue")
        wanted.append((identity, reference.get("tasks") or sorted(entries[identity])))
    tasks = []
    for private_set, names in wanted:
        known = entries.get(private_set, {})
        displays = _displays(known, private_set)
        for name in names:
            if name not in known:
                raise ValueError(f"claim-set task is not in a catalogue: {'a private one' if private_set else name}")
            tasks.append(_claim_task(name, known[name], private_set, displays[name]))
    if not isinstance(document.get("id"), str) or not tasks:
        raise ValueError("a claim set needs an id and at least one task")
    for (repo, change), count in Counter((task.repo, task.change) for task in tasks).items():
        if count > 1:
            raise ValueError(f"a claim set takes one task per upstream change; {repo} {change[:12]} has {count}")
    for repo, count in Counter(task.repo for task in tasks).items():
        if count > MAX_TASKS_PER_REPOSITORY:
            raise ValueError(f"a claim set takes at most {MAX_TASKS_PER_REPOSITORY} tasks per repository; {repo} has {count}")
    return ClaimSet(document["id"], sha256, tuple(hashes), tuple(tasks))
