"""Give the weekly slot to a broken lesson before a new one is made (SPEC-004)."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby

from reposentinel.curriculum.models import Curriculum, PlacedOrder, PlacementError, RepoMap
from reposentinel.curriculum.outdated import (
    Finding,
    Rule,
    Severity,
    eligible_paths,
    rank,
    remaining,
    scan,
    stale_rules,
    work_order,
)
from reposentinel.curriculum.placement import place
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# A failed or refused fix is not tried again for this long (FR-10).
RETRY_AFTER_DAYS = 28
# A shutdown this close is worth the weekly slot. Mere deprecations are only reported.
_URGENT_WITHIN = timedelta(days=30)
_MAX_REPORTED_FILES = 15
_MAX_READ_FIRST = 3


@dataclass(frozen=True)
class Repairs:
    rules: Sequence[Rule]
    today: date
    # ``(path, rule id)`` of fixes tried lately.
    tried: Collection[tuple[str, str]] = ()
    # False: only report what was found.
    is_fixing: bool = False

    def inspect(self, hub: HubSnapshot) -> tuple[Finding, ...]:
        result = scan(hub.files, self.rules)
        log.info("outdated.scanned", findings=len(result.findings), unread=len(result.skipped))
        return result.findings

    def choose(
        self,
        findings: Iterable[Finding],
        repo_map: RepoMap,
        curriculum: Curriculum,
        open_paths: frozenset[str],
    ) -> tuple[PlacedOrder, tuple[Finding, ...]] | None:
        """The most urgent lesson that can be fixed now, with what to fix in it."""
        if not self.is_fixing:
            return None
        fresh = [f for f in findings if (f.path, f.rule_id) not in self.tried]
        for candidate in rank(fresh, eligible_paths(repo_map, curriculum), self.today):
            if not any(self._is_urgent(f) for f in candidate.findings):
                continue
            order = work_order(candidate.path, candidate.findings, repo_map)
            try:
                placed = place(order, repo_map, curriculum, open_paths)
            except PlacementError as exc:
                log.info("outdated.not_now", path=candidate.path, reason=str(exc))
                continue
            rule_ids = sorted({f.rule_id for f in candidate.findings})
            log.info("outdated.chosen", path=candidate.path, rules=rule_ids)
            pages = tuple(dict.fromkeys(f.source for f in candidate.findings))
            # The rules' own pages say what replaces the old code, so they come first.
            read_first = tuple(dict.fromkeys((*pages[:_MAX_READ_FIRST], *placed.read_first)))
            placed = placed.model_copy(update={"read_first": read_first})
            return placed, candidate.findings
        return None

    def _is_urgent(self, finding: Finding) -> bool:
        if finding.severity is Severity.SCHEDULED:
            return finding.effective is None or finding.effective - self.today <= _URGENT_WITHIN
        return finding.severity is Severity.BROKEN

    def problem(
        self, draft: str, path: str, findings: Sequence[Finding], original: str | None
    ) -> str | None:
        """What is still outdated in a draft that was meant to fix *findings* (FR-7)."""
        if not findings:
            return None
        left = remaining(draft, path, findings, self.rules, original)
        return None if left.clean else f"outdated code is left: {left.reason}"

    def report(self, findings: Iterable[Finding]) -> tuple[str, ...]:
        """Lines for the run email: findings by file, then rules to check again."""
        files = [
            (path, list(found))
            for path, found in groupby(sorted(findings, key=lambda f: f.path), lambda f: f.path)
        ]
        lines = [
            f"{path}: {', '.join(dict.fromkeys(f'{f.name} ({f.where})' for f in found))}"
            for path, found in files[:_MAX_REPORTED_FILES]
        ]
        if len(files) > _MAX_REPORTED_FILES:
            lines.append(f"and {len(files) - _MAX_REPORTED_FILES} more files")
        if old := stale_rules(self.rules, self.today):
            names = ", ".join(rule.id for rule in old)
            lines.append(f"Rules not checked for over 90 days: {names}")
        return tuple(lines)
