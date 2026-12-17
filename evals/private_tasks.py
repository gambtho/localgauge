"""Real tasks kept in a private folder, outside every Git work tree."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.real_tasks import RealTaskManifest
from evals.schema2 import REPO_ROOT, real_task_version

TASK_SET_ID = "private-tasks"
LABEL_PREFIX = "private/"
ROOT_MARKER = "<private-tasks>"


@dataclass(frozen=True)
class PrivateTaskSet:
    root: Path
    versions: Mapping[str, str]

    @property
    def sha256(self) -> str:
        """The set's identity: every task's name and version, and nothing about where it is kept."""
        return hashlib.sha256(json.dumps(dict(self.versions), sort_keys=True).encode()).hexdigest()

    def select(self, value: Path | str) -> Path:
        """Return the folder of one task, given its name or its path."""
        folder = (self.root / value).resolve()
        if folder.name == "task.json":
            folder = folder.parent
        if folder.parent != self.root or folder.name not in self.versions:
            raise ValueError(f"not in the private task folder: {value}")
        return folder


def private_label(name: str) -> str:
    """Name a private task in records without saying where it is kept."""
    return LABEL_PREFIX + name


def refuse_public_folders(folders: Mapping[str, Path]) -> None:
    """Stop if a folder is in the Localgauge checkout or a Git work tree, where its files could be committed."""
    for label, folder in folders.items():
        resolved = folder.resolve()
        if resolved.is_relative_to(REPO_ROOT.resolve()):
            raise ValueError(f"the {label} is inside the Localgauge checkout; private tasks need one outside it")
        if any((parent / ".git").exists() for parent in (resolved, *resolved.parents)):
            raise ValueError(f"the {label} is inside a Git work tree; private tasks need one outside it")


def load_private_tasks(root: Path | str) -> PrivateTaskSet:
    """Load every task folder directly under ``root``; other files and folders there are ignored."""
    root = Path(root).resolve()
    refuse_public_folders({"private task folder": root})
    versions = {}
    for manifest_path in sorted(root.glob("*/task.json")):
        name = manifest_path.parent.name
        if RealTaskManifest.load(manifest_path).name != name:
            raise ValueError(f"private task name differs from its folder name: {name}")
        version = real_task_version(manifest_path)
        if version is None:
            raise ValueError(f"private task has an unreadable file: {name}")
        versions[name] = version
    if not versions:
        raise ValueError("the private task folder has no tasks")
    return PrivateTaskSet(root, versions)


def without_task_text(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """Drop the parts of a held-out record that can quote its task: test output, diffs and file paths."""
    if not record.get("held_out"):
        return record
    attempts = []
    for attempt in record.get("attempts") or []:
        verification = attempt.get("verification") or {}
        kept = {key: verification[key] for key in ("pass", "failing_criteria") if key in verification}
        attempts.append({**attempt, "verification": kept})
    return {**record, "attempts": attempts}
