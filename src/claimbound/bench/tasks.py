"""Questions, their scoring criteria, and the loader for the DRACO benchmark."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Criterion:
    id: str
    section: str
    weight: float
    requirement: str


@dataclass(frozen=True)
class Task:
    id: str
    domain: str
    question: str
    criteria: tuple[Criterion, ...] = ()

    @property
    def max_score(self) -> float:
        return sum(c.weight for c in self.criteria if c.weight > 0)


def _parse(row: dict) -> Task:
    # DRACO stores its rubric as a JSON string inside the JSON record.
    rubric = row.get("answer") or {}
    if isinstance(rubric, str):
        rubric = json.loads(rubric)
    criteria = tuple(
        Criterion(c["id"], section["id"], c["weight"], c["requirement"])
        for section in rubric.get("sections", [])
        for c in section["criteria"]
    )
    keys = [(c.section, c.id) for c in criteria]
    if len(keys) != len(set(keys)):
        raise ValueError(f"task {row['id']}: duplicate criterion id")
    task = Task(row["id"], row["domain"], row["problem"], criteria)
    if criteria and task.max_score <= 0:
        raise ValueError(f"task {task.id}: no criterion has a positive weight")
    return task


def load_tasks(path: Path) -> list[Task]:
    lines = path.read_text(encoding="utf-8").split("\n")
    tasks = [_parse(json.loads(line)) for line in lines if line.strip()]
    if len({t.id for t in tasks}) != len(tasks):
        raise ValueError(f"{path}: duplicate task id")
    return tasks


def development_set(tasks: list[Task], per_domain: int = 2) -> list[Task]:
    """Pick the same tasks from every domain each time, whatever order the file is in."""
    domains: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        domains[task.domain].append(task)

    def rank(task: Task) -> str:
        return hashlib.sha256(f"claimbound-dev-1:{task.id}".encode()).hexdigest()

    return [t for d in sorted(domains) for t in sorted(domains[d], key=rank)[:per_domain]]
