"""Compare tools on the same tasks, showing how much of a difference could be noise."""

from __future__ import annotations

import random
from statistics import mean, stdev


def summarize(scores: dict[str, list[float]]) -> dict:
    """`scores` maps a task to its score from each repeated grading."""
    spreads = [max(s) - min(s) for s in scores.values() if len(s) > 1]
    gradings = [mean(g) for g in zip(*scores.values(), strict=True)]
    return {
        "tasks": len(scores),
        "mean": mean(mean(s) for s in scores.values()),
        "sd_between_gradings": stdev(gradings) if len(gradings) > 1 else None,
        "largest_task_spread": max(spreads) if spreads else None,
    }


def paired_difference(
    a: dict[str, list[float]], b: dict[str, list[float]], draws: int = 10_000, seed: int = 1
) -> dict:
    """Mean of a minus b on shared tasks, with a 95% interval from resampling the tasks."""
    shared = sorted(a.keys() & b.keys())
    if len(shared) < 2:
        raise ValueError("a comparison needs at least two shared tasks")
    gaps = [mean(a[t]) - mean(b[t]) for t in shared]
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(gaps, k=len(gaps))) for _ in range(draws))
    low, high = means[int(0.025 * draws)], means[int(0.975 * draws) - 1]
    return {
        "tasks": len(shared),
        "difference": mean(gaps),
        "low": low,
        "high": high,
        "clear": low > 0 or high < 0,
    }
