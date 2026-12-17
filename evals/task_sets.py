"""Load explicit hosted task sets from the repository's runnable task corpus."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from evals.run_task import load_runner_task

# Alternate prompts for the same verified changes; not independent routing evidence.
STANDALONE_REAL_TASKS = frozenset({
    "anyio-async-portal-call-terse",
    "lazygit-commit-message-overlay-terse",
    "pip-local-lock-groups-terse",
    "protobom-cyclonedx-license-roundtrip-terse",
    "werkzeug-http-exception-responses-terse",
})

_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_TASK_PATH = re.compile(rf"evals/tasks/(?:{_SLUG}|polyglot/{_SLUG}|real/{_SLUG}/task\.json)")


@dataclass(frozen=True)
class TaskSet:
    id: str
    version: str
    fixtures: tuple[Path, ...]

    @property
    def identity(self) -> dict[str, str]:
        return {"id": self.id, "version": self.version}

    def select(self, name: str) -> Path:
        for fixture in self.fixtures:
            if _task_name(fixture) == name:
                return fixture
        raise ValueError(f"task is not in the selected task set: {name}")


def _task_name(fixture: Path) -> str:
    return fixture.parent.name if fixture.name == "task.json" else fixture.name


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("task set contains duplicate JSON fields")
    return fields


def load_task_set(path: Path, repo_root: Path) -> TaskSet:
    """Hash the bytes we validated, and preflight every member before any hosted work."""
    raw = path.read_bytes()
    document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    if not isinstance(document, dict) or set(document) != {"schema_version", "id", "selection_reason", "tasks"}:
        raise ValueError("task set requires exactly schema_version, id, selection_reason and tasks")
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ValueError("task set schema_version must be 1")
    set_id = document["id"]
    if not isinstance(set_id, str) or not re.fullmatch(_SLUG, set_id):
        raise ValueError("task set id must be a lowercase kebab-case identifier")
    reason = document["selection_reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("task set selection_reason must be non-empty text")
    tasks = document["tasks"]
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("task set tasks must be a non-empty array")

    root = repo_root.resolve()
    fixtures = []
    names = set()
    for entry in tasks:
        if not isinstance(entry, str) or not _TASK_PATH.fullmatch(entry):
            raise ValueError("task set entries must be canonical repository-relative task paths")
        fixture = root / entry
        is_manifest = fixture.name == "task.json"
        exists = fixture.is_file() if is_manifest else (fixture / "acceptance.json").is_file()
        if fixture.resolve() != fixture or not exists:
            raise ValueError(f"unknown task in task set: {entry}")
        name = _task_name(fixture)
        if name in names:
            raise ValueError(f"duplicate task name in task set: {name}")
        try:
            load_runner_task(fixture)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(f"invalid task in task set: {entry}") from error
        fixtures.append(fixture)
        names.add(name)
    return TaskSet(set_id, hashlib.sha256(raw).hexdigest(), tuple(fixtures))
