"""Outdated-code rules: loading, staleness and the replacement package (SPEC-004)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from reposentinel.curriculum.models import Operation
from reposentinel.curriculum.outdated import RulesError, load_rules, stale_rules
from reposentinel.lessons.integrator import REQUIREMENTS, integrate
from reposentinel.lessons.models import Cell
from reposentinel.lessons.packages import required_packages, unknown_packages
from tests.test_integrator import hub, lesson

GOOD_RULE: dict[str, Any] = {
    "id": "old-thing",
    "kind": "import",
    "match": "old.thing",
    "replacement": "new.thing",
    "severity": "broken",
    "source": "https://example.com/migrate",
    "checked": "2026-12-23",
}


def _write(tmp_path: Path, *rules: dict[str, Any]) -> Path:
    path = tmp_path / "outdated.yaml"
    path.write_text(yaml.safe_dump({"rules": list(rules)}), encoding="utf-8")
    return path


def test_shipped_rules_load_with_source_and_date() -> None:
    """FR-1, G4: every shipped rule has an https source and a checked date."""
    rules = load_rules()
    assert rules
    assert all(rule.source.startswith("https://") and rule.checked for rule in rules)
    assert len({rule.id for rule in rules}) == len(rules)


@pytest.mark.parametrize("missing", ["source", "checked", "replacement"])
def test_rule_without_a_required_field_is_rejected_by_id(tmp_path: Path, missing: str) -> None:
    """AC-1, FR-1: the run fails and names the rule."""
    bad = {key: value for key, value in GOOD_RULE.items() if key != missing}
    with pytest.raises(RulesError, match="old-thing"):
        load_rules(_write(tmp_path, bad))


@pytest.mark.parametrize(
    "change",
    [
        {"source": ""},
        {"source": "a blog I read"},
        {"checked": None},
        {"kind": "regex"},
        {"severity": "scheduled"},
        {"surprise": 1},
    ],
)
def test_invalid_rule_values_are_rejected(tmp_path: Path, change: dict[str, Any]) -> None:
    """AC-1, FR-1: a scheduled rule also needs its date."""
    with pytest.raises(RulesError, match="old-thing"):
        load_rules(_write(tmp_path, GOOD_RULE | change))


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    """FR-1, FR-10: stored rule ids must name one rule."""
    with pytest.raises(RulesError, match="old-thing"):
        load_rules(_write(tmp_path, GOOD_RULE, GOOD_RULE))


@pytest.mark.parametrize("text", ["", "- 1", "rules: 3", "rules: [1]", "rules: [", "rules: []"])
def test_unreadable_rules_file_is_one_clear_error(tmp_path: Path, text: str) -> None:
    """FR-1: never an empty rule set by accident."""
    path = tmp_path / "outdated.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RulesError):
        load_rules(path)


def test_missing_rules_file_is_a_rules_error(tmp_path: Path) -> None:
    """FR-1."""
    with pytest.raises(RulesError):
        load_rules(tmp_path / "none.yaml")


def test_rules_older_than_90_days_are_stale() -> None:
    """FR-13: 91 days is stale, 90 is not; the caller passes today."""
    rules = load_rules()
    checked = max(rule.checked for rule in rules)
    oldest = min(rule.checked for rule in rules)
    assert stale_rules(rules, oldest + timedelta(days=90)) == ()
    assert stale_rules(rules, checked + timedelta(days=91)) == rules
    assert stale_rules(rules, date(2026, 12, 23)) == ()


def test_langchain_classic_is_approved_and_added_to_requirements() -> None:
    """AC-9, FR-8."""
    cell = Cell(kind="code", source="from langchain_classic.chains import create_retrieval_chain")
    assert list(unknown_packages([cell])) == []
    notebook = (
        '{"cells": [{"cell_type": "code", "source": "import langchain_classic"}], "nbformat": 4}'
    )
    packages = required_packages(notebook)
    assert packages == ("langchain-classic",)
    order, draft = lesson(operation=Operation.DEEPEN, packages=packages)
    assert "langchain-classic" in integrate(order, draft, hub())[REQUIREMENTS]
