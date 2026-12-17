#!/usr/bin/env python3
"""Simulate how often the comparison report's tier rule is met, for a known true R.

Each task has a latent score per model: a part both models share, a part per
repository and a part of its own. The score becomes a true pass rate of 0, 0.5
or 1, and each model gets three independent attempts at that rate.
"""

from __future__ import annotations

import argparse
import math
import random
import sys
from pathlib import Path
from statistics import NormalDist, mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.compare import ATTEMPTS, SEED, TIERS, bootstrap_interval

SHARED, REPOSITORY = 0.4, 0.2
REPOSITORY_SIZES = (1, 1, 1, 2, 3)
TRIALS = DRAWS = 400
MAX_RATE = 0.98


def _pass_rate(position: float, target: float) -> float:
    """Turn a position from 0 to 1 into a rate of 0, 0.5 or 1 that averages to ``target``."""
    middle = min(0.2, 2 * (1 - target), 2 * target)
    top = target - middle / 2
    return 1.0 if position < top else 0.5 if position < top + middle else 0.0


def _repositories(tasks: int, true_r: float, frontier_rate: float, rng: random.Random) -> list[tuple[int, int]]:
    """Draw one made-up claim set and return each repository's (local, frontier) passes."""
    targets = (min(MAX_RATE, true_r * frontier_rate), frontier_rate)
    groups = []
    while tasks:
        size = min(tasks, rng.choice(REPOSITORY_SIZES))
        tasks -= size
        effects = [rng.gauss(0, 1) for _ in targets]
        passes = [0, 0]
        for _ in range(size):
            shared = rng.gauss(0, 1)
            for side, (effect, target) in enumerate(zip(effects, targets)):
                score = (math.sqrt(SHARED) * shared + math.sqrt(REPOSITORY) * effect
                         + math.sqrt(1 - SHARED - REPOSITORY) * rng.gauss(0, 1))
                rate = _pass_rate(NormalDist().cdf(score), target)
                passes[side] += sum(rng.random() < rate for _ in range(ATTEMPTS))
        groups.append((passes[0], passes[1]))
    return groups


def simulate(tasks: int, tier: int, true_r: float, frontier_rate: float, *, trials: int = TRIALS, draws: int = DRAWS, seed: int = SEED) -> dict[str, float]:
    """Return the mean half-width of the interval, its coverage, and how often the tier is supported.

    The report's other conditions (held-out, non-easy and the number of tasks) aren't simulated.
    """
    rng = random.Random(seed)
    _name, lowest_r, lowest_end, _tasks = TIERS[tier]
    widths, covered, supported = [], [], []
    for _ in range(trials):
        groups = _repositories(tasks, true_r, frontier_rate, rng)
        low, high = bootstrap_interval(groups, draws=draws, rng=rng)
        frontier = sum(group[1] for group in groups)
        r = sum(group[0] for group in groups) / frontier if frontier else math.inf
        widths.append((high - low) / 2)
        covered.append(low <= true_r <= high)
        supported.append(r >= lowest_r and low >= lowest_end)
    return {"half_width": mean(widths), "coverage": mean(covered), "supported": mean(supported)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--frontier-rate", type=float, default=0.85)
    parser.add_argument("--tasks", type=int, nargs="+", default=[20, 40, 60, 80])
    args = parser.parse_args()
    print("| Tasks | Tier | Interval, ± points | Supported, true R 10 points above | Supported, true R only the tier below |")
    print("|---:|---|---:|---:|---:|")
    for tasks in args.tasks:
        for tier, (name, lowest_r, lowest_end, _needed) in enumerate(TIERS):
            at_tier, above, below = (
                simulate(tasks, tier, true_r, args.frontier_rate) for true_r in (lowest_r, lowest_r + 0.1, lowest_end)
            )
            print(f"| {tasks} | {name} | {at_tier['half_width']:.0%} | {above['supported']:.0%} | {below['supported']:.1%} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
