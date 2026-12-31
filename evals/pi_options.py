"""Options that change how Pi works on a task. docs/pi-options.md explains each one.

Only the shell limit is on by default. With no option in use, nothing here touches the Pi command,
the record or the setup id.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.compare_profile import NAME as COMPARE_PROFILE
from evals.sandbox import SEATBELT, sandbox_backend

DEFAULT_SHELL_LIMIT_SECONDS = 300
# A record holds the SHA-256 of each extension it used, so any edit to one, even to a comment, makes a new setup.
SOURCES = Path(__file__).resolve().parents[1] / "profiles" / "pi-options"
MOUNT = "/opt/model/pi-options"
EXTENSIONS = {"edit_reminder": "edit-reminder.cjs", "shell_limit": "shell-limit.cjs"}
SETTINGS = {"edit_reminder": "LOCALGAUGE_EDIT_REMINDER_SECONDS", "shell_limit": "LOCALGAUGE_SHELL_LIMIT_SECONDS"}
PROMPT_FILE = "added-prompt.md"
REPORT_PREFIX = "localgauge-option "
PI_ERROR = re.compile(r"Extension error \(|Failed to load extension")


@dataclass(frozen=True)
class PiOptions:
    """The options of one run, with the exact files they use, read once so a later edit can't change them."""

    seconds: Mapping[str, int]  # One entry for each extension in use.
    files: Mapping[str, bytes]  # By name in the sandbox folder.

    @property
    def identity(self) -> dict[str, Any]:
        """What the record and the setup id say about the options."""
        digest = {name: hashlib.sha256(content).hexdigest() for name, content in self.files.items()}
        return {
            **{name: {"seconds": seconds, "sha256": digest[EXTENSIONS[name]]} for name, seconds in self.seconds.items()},
            **({"added_prompt": {"sha256": digest[PROMPT_FILE]}} if PROMPT_FILE in self.files else {}),
        }

    @property
    def arguments(self) -> list[str]:
        return [
            *(part for name in self.seconds for part in ("--extension", f"{MOUNT}/{EXTENSIONS[name]}")),
            *(("--append-system-prompt", f"{MOUNT}/{PROMPT_FILE}") if PROMPT_FILE in self.files else ()),
        ]

    @property
    def environment(self) -> dict[str, str]:
        return {SETTINGS[name]: str(seconds) for name, seconds in self.seconds.items()}

    def stage(self, folder: Path) -> tuple[Path, str]:
        """Write the files for one attempt and return the read-only mount that shows them."""
        folder.mkdir()
        for name, content in self.files.items():
            (folder / name).write_bytes(content)
        return folder, MOUNT

    def outcome(self, stderr: str) -> tuple[dict[str, Any], str | None]:
        """Read what the extensions did from Pi's stderr. The second value says why the attempt can't count."""
        events: dict[str, list[dict[str, Any]]] = {name: [] for name in self.seconds}
        errors = []
        for line in stderr.splitlines(keepends=True):
            if PI_ERROR.search(line):
                errors.append(line.strip())
            elif line.startswith(REPORT_PREFIX) and line.endswith("\n"):  # The time limit can cut the last line.
                event = json.loads(line.removeprefix(REPORT_PREFIX))
                events[event["option"]].append(event)
                if event["event"] == "error":
                    errors.append(f"{event['option']}: {event['message']}")
        errors += [f"{name} did not load" for name, seen in events.items()
                   if not any(event["event"] == "loaded" for event in seen)]
        result: dict[str, Any] = {}
        if "edit_reminder" in events:
            check = next((event for event in events["edit_reminder"] if event["event"] == "checked"), None)
            result["edit_reminder"] = {"fired": check is not None and not check["edited"],
                                       "checked_after_seconds": check["seconds"] if check else None}
        if "shell_limit" in events:
            result["shell_limit"] = {kind: sum(event["event"] == kind for event in events["shell_limit"])
                                     for kind in ("set", "reached")}
        return result, f"a Pi option failed: {errors[0][:300]}" if errors else None


def describe(identity: Mapping[str, Any] | None) -> str:
    """Name the options in a setup for people, or return an empty string."""
    parts = []
    for name, value in (identity or {}).items():
        detail = f"{value['seconds']} s" if "seconds" in value else value["sha256"][:8]
        parts.append(f"{name.replace('_', ' ')} {detail}")
    return ", ".join(sorted(parts))


def is_experiment(setup: Mapping[str, Any]) -> bool:
    """Say whether a setup has options that its ordinary runs don't have."""
    options = setup.get("pi_options") or {}
    default = (setup.get("profile") != COMPARE_PROFILE and options.keys() == {"shell_limit"}
               and options["shell_limit"]["seconds"] == DEFAULT_SHELL_LIMIT_SECONDS)
    return bool(options) and not default


def resume_advice(saved: Mapping[str, Any] | None) -> str:
    """Say how to continue a suite that started with the ``saved`` options."""
    saved = saved or {}
    flags = [] if "shell_limit" in saved else ["--shell-limit-seconds 0"]
    for name, value in saved.items():
        if name in EXTENSIONS:
            if hashlib.sha256((SOURCES / EXTENSIONS[name]).read_bytes()).hexdigest() != value["sha256"]:
                return f"The {name.replace('_', ' ')} has changed since this suite started, so start a new suite"
            flags.append(f"--{name.replace('_', '-')}-seconds {value['seconds']}")
        else:
            flags.append("--append-prompt with the same text")
    return f"This suite started with other Pi options. To continue it, use {' and '.join(sorted(flags))}"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("Pi options (docs/pi-options.md)", "Only the shell limit is on by default.")
    group.add_argument("--edit-reminder-seconds", type=int, metavar="N",
                       help="After N seconds with no existing file changed, remind the model once to start editing")
    group.add_argument("--shell-limit-seconds", type=int, metavar="N",
                       help="Stop a shell command after N seconds when the model gave it no limit of its own; 0 turns this off "
                            f"(default: {DEFAULT_SHELL_LIMIT_SECONDS}; off with --profile {COMPARE_PROFILE} and in the macOS sandbox)")
    group.add_argument("--append-prompt", type=Path, metavar="FILE", help="Add the text in FILE to Pi's system prompt")


def from_args(args: argparse.Namespace) -> PiOptions | None:
    """Check the options and read their files, or return None when none is in use."""
    seconds = {name: value for name, value in (("edit_reminder", args.edit_reminder_seconds),
                                               ("shell_limit", args.shell_limit_seconds)) if value is not None}
    if sandbox_backend(os.environ) == SEATBELT:
        if seconds or args.append_prompt is not None:
            raise ValueError("the Pi options don't work in the macOS sandbox; run them on Linux")
        return None
    # compare-1 is a fixed profile with saved records, so a new default must not change it.
    if "shell_limit" not in seconds and getattr(args, "profile", None) is None:
        seconds["shell_limit"] = DEFAULT_SHELL_LIMIT_SECONDS
    if seconds.get("shell_limit") == 0:
        del seconds["shell_limit"]
    if not seconds and args.append_prompt is None:
        return None
    for name, value in seconds.items():
        if value < 1:
            raise ValueError(f"--{name.replace('_', '-')}-seconds must be positive")
    if seconds.get("edit_reminder", 0) >= args.timeout_seconds:
        raise ValueError("--edit-reminder-seconds must be below the attempt's time limit, or it never acts")
    files = {EXTENSIONS[name]: (SOURCES / EXTENSIONS[name]).read_bytes() for name in seconds}
    if args.append_prompt is not None:
        files[PROMPT_FILE] = args.append_prompt.read_bytes()
        if not files[PROMPT_FILE].decode().strip():
            raise ValueError("the --append-prompt file is empty")
    return PiOptions(seconds, files)
