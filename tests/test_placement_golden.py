"""Golden placement set against a snapshot of the real learning repo (G2, FR-3 to FR-5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import (
    LessonFormat,
    LessonRecord,
    Operation,
    PlacementError,
    RepoMap,
    WorkOrder,
)
from reposentinel.curriculum.placement import is_approved_path, place

ROOT = Path(__file__).parent.parent
GOLDEN = ROOT / "docs" / "evals" / "golden.jsonl"
SNAPSHOT = ROOT / "tests" / "fixtures" / "hub_lessons.json"
MINIMUM_ACCURACY = 0.95
CURRICULUM = load_curriculum()


def snapshot() -> RepoMap:
    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    lessons = tuple(
        LessonRecord(
            path=item["path"],
            title=item["title"],
            headings=tuple(item["headings"]),
            format=LessonFormat.NOTEBOOK
            if item["path"].endswith(".ipynb")
            else LessonFormat.MARKDOWN,
        )
        for item in data["lessons"]
    )
    return RepoMap(commit_sha=data["commit_sha"], lessons=lessons, files=frozenset(data["files"]))


def cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines()]


def decide(case: dict[str, Any], repo_map: RepoMap) -> dict[str, str]:
    """What placement did, in the shape of the case's ``expected``."""
    open_prs = frozenset(case.get("open_pr_paths", []))
    try:
        placed = place(WorkOrder.model_validate(case["order"]), repo_map, CURRICULUM, open_prs)
    except PlacementError:
        return {"operation": "rejected"}
    assert is_approved_path(placed.path, CURRICULUM)
    if placed.order.operation is Operation.CREATE:
        assert placed.path not in repo_map.files
        return {"operation": "create", "home": placed.home.path}
    return {"operation": "deepen", "target_path": placed.path}


def test_golden_set_meets_the_gate():
    """G2, AC-4: at least 95% correct and no duplicate lesson created."""
    repo_map, all_cases = snapshot(), cases()
    results = [(case, decide(case, repo_map)) for case in all_cases]
    misses = [(c["id"], got) for c, got in results if got != c["expected"]]
    duplicates = [
        c["id"]
        for c, got in results
        if c["expected"]["operation"] == "deepen" and got["operation"] == "create"
    ]
    assert len(all_cases) == 30
    assert not duplicates, f"duplicates created: {duplicates}"
    assert 1 - len(misses) / len(all_cases) >= MINIMUM_ACCURACY, f"misses: {misses}"
