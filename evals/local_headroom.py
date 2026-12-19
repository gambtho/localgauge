#!/usr/bin/env python3
"""Measure the spare CPU and memory of the machine that runs Pi, the sandbox and the tests.

Run it by itself to see the reading and the decision a remote coding run would make.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_LOAD_PER_CPU = 0.5
MIN_AVAILABLE_MEMORY_BYTES = 16 * 1024 ** 3
SAMPLE_INTERVAL_SECONDS = 60
SAMPLES_FILE = "local-headroom.jsonl"
MEMINFO = Path("/proc/meminfo")

Reading = dict[str, Any]


def _available_memory_bytes() -> int | None:
    try:
        for line in MEMINFO.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_headroom() -> Reading:
    """Read the one-minute load per logical CPU and the available memory, null where unknown."""
    cpus = os.cpu_count()
    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        load = None
    return {
        "load_1m": None if load is None else round(load, 2),
        "logical_cpus": cpus,
        "load_per_cpu": round(load / cpus, 4) if load is not None and cpus else None,
        "available_memory_bytes": _available_memory_bytes(),
    }


@dataclass(frozen=True)
class Thresholds:
    max_load_per_cpu: float = MAX_LOAD_PER_CPU
    min_available_memory_bytes: int = MIN_AVAILABLE_MEMORY_BYTES

    def document(self) -> dict[str, Any]:
        return {
            "max_load_per_cpu": self.max_load_per_cpu,
            "min_available_memory_bytes": self.min_available_memory_bytes,
        }

    def crossed(self, reading: Mapping[str, Any]) -> list[str]:
        """Name each measured value past its threshold."""
        reasons = []
        load = reading.get("load_per_cpu")
        memory = reading.get("available_memory_bytes")
        if load is not None and load > self.max_load_per_cpu:
            reasons.append("load_per_cpu")
        if memory is not None and memory < self.min_available_memory_bytes:
            reasons.append("available_memory")
        return reasons

    def crossed_by_window(self, window: Mapping[str, Any]) -> list[str]:
        """Judge an attempt's recorded spread, which may come from a run with other thresholds."""
        load = window.get("load_per_cpu") or {}
        memory = window.get("available_memory_bytes") or {}
        return self.crossed({"load_per_cpu": load.get("max"), "available_memory_bytes": memory.get("min")})

    def unmeasured(self, reading: Mapping[str, Any]) -> list[str]:
        return [
            name
            for name, field in (("load_per_cpu", "load_per_cpu"), ("available_memory", "available_memory_bytes"))
            if reading.get(field) is None
        ]


def _spread(values: list[float], *, digits: int | None) -> dict[str, Any] | None:
    if not values:
        return None
    median = statistics.median(values)
    shape = (lambda value: round(value, digits)) if digits is not None else int
    return {"min": shape(min(values)), "median": shape(median), "max": shape(max(values))}


def summarize(samples: Iterable[Mapping[str, Any]], thresholds: Thresholds) -> dict[str, Any]:
    """Return min, median and max of the samples, and whether any crossed a threshold."""
    rows = list(samples)
    crossed = {reason for row in rows for reason in thresholds.crossed(row)}
    reasons = [reason for reason in ("load_per_cpu", "available_memory") if reason in crossed]
    return {
        "samples": len(rows),
        "load_per_cpu": _spread(
            [row["load_per_cpu"] for row in rows if row.get("load_per_cpu") is not None], digits=4,
        ),
        "available_memory_bytes": _spread(
            [row["available_memory_bytes"] for row in rows if row.get("available_memory_bytes") is not None],
            digits=None,
        ),
        "low": bool(reasons),
        "low_reasons": reasons,
    }


def check(
    thresholds: Thresholds = Thresholds(),
    *,
    allow_low: bool = False,
    read: Callable[[], Reading] | None = None,
) -> dict[str, Any]:
    """Measure once and decide whether a coding run may start: `ok`, `overridden` or `refused`.

    A value that can't be measured counts as low, so the run doesn't start on a guess.
    """
    reading = (read or read_headroom)()
    reasons = thresholds.crossed(reading)
    unmeasured = thresholds.unmeasured(reading)
    low = bool(reasons or unmeasured)
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        **reading,
        "thresholds": thresholds.document(),
        "low_reasons": reasons,
        "unmeasured": unmeasured,
        "override_used": low and allow_low,
        "decision": "ok" if not low else "overridden" if allow_low else "refused",
    }


def describe(document: Mapping[str, Any]) -> str:
    """One line for the operator: what was measured, the limits and the decision."""
    thresholds = document["thresholds"]
    load = document.get("load_per_cpu")
    memory = document.get("available_memory_bytes")
    measured_load = (
        "load not measured" if load is None
        else f"one-minute load {document['load_1m']} on {document['logical_cpus']} CPUs = {load:.2f} per CPU"
    )
    measured_memory = "available memory not measured" if memory is None else f"{memory / 1024 ** 3:.1f} GiB available"
    return (
        f"local headroom {document['decision']}: {measured_load} (limit {thresholds['max_load_per_cpu']}), "
        f"{measured_memory} (minimum {thresholds['min_available_memory_bytes'] / 1024 ** 3:g} GiB)"
    )


class Window:
    """The samples taken while one attempt ran, with a reading at each end."""

    def __init__(self, sampler: Sampler) -> None:
        self._sampler = sampler
        self._started = sampler.clock()
        self._first = sampler.read()

    def close(self) -> dict[str, Any]:
        sampler = self._sampler
        rows = [self._first, *sampler.between(self._started, sampler.clock()), sampler.read()]
        return summarize(rows, sampler.thresholds)


class Sampler:
    """Sample local headroom about once a minute, for every attempt in this process."""

    def __init__(
        self,
        thresholds: Thresholds = Thresholds(),
        *,
        override_used: bool = False,
        interval_seconds: float = SAMPLE_INTERVAL_SECONDS,
        read: Callable[[], Reading] = read_headroom,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.thresholds = thresholds
        self.override_used = override_used
        self.interval_seconds = interval_seconds
        self.read = read
        self.clock = clock
        self.samples_path: Path | None = None
        self._samples: list[tuple[float, Reading]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def sample(self) -> Reading:
        """Take one sample now, and append it to the suite's samples file if there is one."""
        reading = self.read()
        line = json.dumps({
            "at": datetime.now(timezone.utc).isoformat(),
            **reading,
            **({"override_used": True} if self.override_used else {}),
        }, sort_keys=True)
        with self._lock:
            self._samples.append((self.clock(), reading))
            if self.samples_path is not None:
                with self.samples_path.open("a") as stream:
                    stream.write(line + "\n")
        return reading

    def between(self, start: float, end: float) -> list[Reading]:
        with self._lock:
            return [reading for at, reading in self._samples if start <= at <= end]

    def window(self) -> Window:
        return Window(self)

    def start(self, samples_path: Path | None = None) -> None:
        """Take the first sample and keep sampling in the background until `stop`."""
        self.samples_path = samples_path
        self.sample()

        def loop() -> None:
            while not self._stop.wait(self.interval_seconds):
                try:
                    self.sample()
                except OSError:
                    pass

        self._thread = threading.Thread(target=loop, name="local-headroom", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def settings(self) -> dict[str, Any]:
        """What a record needs to read its attempts' flags."""
        return {
            "logical_cpus": os.cpu_count(),
            "sample_interval_seconds": self.interval_seconds,
            "thresholds": self.thresholds.document(),
        }

    def suite_document(self, documents: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        """Summarize every sample of the suite and list the attempts flagged for a re-run."""
        windows = [
            (document.get("task"), attempt.get("attempt"), attempt["local_headroom"])
            for document in documents
            for attempt in document.get("attempts") or []
            if isinstance(attempt.get("local_headroom"), Mapping)
        ]
        # Judged again from each recorded spread, so a resume with other thresholds stays consistent.
        candidates = [
            {"task": task, "attempt": number, "low_reasons": reasons}
            for task, number, window in windows
            if (reasons := self.thresholds.crossed_by_window(window))
        ]
        saved = _saved_samples(self.samples_path)
        return {
            **self.settings(),
            **summarize(saved, self.thresholds),
            # A resume keeps the samples from before, and with them an earlier override.
            "override_used": self.override_used or any(row.get("override_used") for row in saved),
            "attempts_sampled": len(windows),
            "rerun_candidates": candidates,
        }


def _saved_samples(path: Path | None) -> list[Reading]:
    """Read the samples file, which also holds the samples from before a resume."""
    if path is None or not path.is_file():
        return []
    rows = []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def add_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("local headroom")
    group.add_argument(
        "--local-headroom",
        action="store_true",
        help="Sample this machine's load and available memory during the run and flag attempts that ran short",
    )
    group.add_argument(
        "--local-headroom-max-load-per-cpu",
        type=float,
        default=MAX_LOAD_PER_CPU,
        help="Flag an attempt when the one-minute load per logical CPU went above this (default: %(default)s)",
    )
    group.add_argument(
        "--local-headroom-min-available-gib",
        type=float,
        default=MIN_AVAILABLE_MEMORY_BYTES / 1024 ** 3,
        help="Flag an attempt when available memory fell below this many GiB (default: %(default)g)",
    )
    group.add_argument(
        "--local-headroom-overridden",
        action="store_true",
        help="Record that the operator started this run past a failed headroom check",
    )


def from_args(args: argparse.Namespace) -> Sampler | None:
    if not getattr(args, "local_headroom", False):
        return None
    return Sampler(
        Thresholds(
            max_load_per_cpu=args.local_headroom_max_load_per_cpu,
            min_available_memory_bytes=int(args.local_headroom_min_available_gib * 1024 ** 3),
        ),
        override_used=bool(args.local_headroom_overridden),
    )


def markdown(headroom: Mapping[str, Any]) -> list[str]:
    """Lines for the suite's Markdown summary."""
    thresholds = headroom["thresholds"]
    load = headroom.get("load_per_cpu")
    memory = headroom.get("available_memory_bytes")
    gib = 1024 ** 3
    lines = [
        "",
        "## Local headroom",
        "",
        f"- Samples: {headroom['samples']}, about every {headroom['sample_interval_seconds']:g} seconds",
        "- Load per CPU, min / median / max: "
        + ("not measured" if load is None else f"{load['min']:.2f} / {load['median']:.2f} / {load['max']:.2f}")
        + f" (limit {thresholds['max_load_per_cpu']})",
        "- Available memory GiB, min / median / max: "
        + ("not measured" if memory is None
           else f"{memory['min'] / gib:.1f} / {memory['median'] / gib:.1f} / {memory['max'] / gib:.1f}")
        + f" (minimum {thresholds['min_available_memory_bytes'] / gib:g})",
    ]
    if headroom.get("override_used"):
        lines.append("- The run started past a failed headroom check, by the operator's override.")
    candidates = headroom.get("rerun_candidates") or []
    if candidates:
        lines.append("- Attempts to consider re-running, because local headroom was low while they ran:")
        lines.extend(
            f"  - {row['task']} attempt {row['attempt']} ({', '.join(row['low_reasons'])})" for row in candidates
        )
    else:
        lines.append(f"- None of the {headroom['attempts_sampled']} sampled attempts ran while local headroom was low.")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-load-per-cpu", type=float, default=MAX_LOAD_PER_CPU)
    parser.add_argument("--min-available-gib", type=float, default=MIN_AVAILABLE_MEMORY_BYTES / 1024 ** 3)
    args = parser.parse_args()
    document = check(Thresholds(args.max_load_per_cpu, int(args.min_available_gib * 1024 ** 3)))
    print(json.dumps(document, indent=2, sort_keys=True))
    print(describe(document), file=sys.stderr)
    return 0 if document["decision"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
