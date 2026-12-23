"""The outdated-code rules and how they are loaded (SPEC-004, FR-1 and FR-13)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from reposentinel.curriculum.models import Frozen

_CONFIG = Path(__file__).parent.parent / "config" / "outdated.yaml"
STALE_AFTER_DAYS = 90


class RuleKind(StrEnum):
    IMPORT = "import"
    NAME = "name"
    METHOD = "method"
    CLASS_CONFIG = "class-config"
    MODEL = "model"


class Severity(StrEnum):
    """Worst first: the order of declaration is the ranking order."""

    BROKEN = "broken"
    SCHEDULED = "scheduled"
    DEPRECATED = "deprecated"


class Ignore(Frozen):
    """A file where the old name is shown on purpose."""

    path: str
    reason: str = Field(min_length=1)


class Rule(Frozen):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    kind: RuleKind
    match: tuple[str, ...] = Field(min_length=1)
    replacement: str = Field(min_length=1)
    severity: Severity
    source: str = Field(pattern=r"^https://\S+$")
    checked: date
    effective: date | None = None
    ignore: tuple[Ignore, ...] = ()

    @field_validator("match", mode="before")
    @classmethod
    def _one_or_many(cls, value: object) -> object:
        return (value,) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _scheduled_has_a_date(self) -> Rule:
        if self.severity is Severity.SCHEDULED and self.effective is None:
            raise ValueError("a scheduled rule needs an effective date")
        return self


class RulesError(ValueError):
    """The rules file cannot be trusted."""


def load_rules(path: Path = _CONFIG) -> tuple[Rule, ...]:
    """Read ``outdated.yaml``. Any bad rule fails the whole load, by id (FR-1)."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RulesError(f"cannot read {path.name}: {exc}") from exc
    entries = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise RulesError(f"{path.name} has no list of rules")
    rules = tuple(_rule(entry, number) for number, entry in enumerate(entries, 1))
    ids = [rule.id for rule in rules]
    if repeated := sorted({i for i in ids if ids.count(i) > 1}):
        raise RulesError(f"rule id used twice: {', '.join(repeated)}")
    return rules


def _rule(entry: object, number: int) -> Rule:
    name = entry.get("id") if isinstance(entry, dict) else None
    try:
        return Rule.model_validate(entry)
    except ValidationError as exc:
        raise RulesError(f"rule {name or f'number {number}'} is invalid: {exc}") from exc


def stale_rules(rules: Sequence[Rule], today: date) -> tuple[Rule, ...]:
    """Rules nobody has checked for more than 90 days (FR-13)."""
    return tuple(rule for rule in rules if (today - rule.checked).days > STALE_AFTER_DAYS)
