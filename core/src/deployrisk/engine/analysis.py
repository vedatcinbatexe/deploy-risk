"""One analysis: run every check, apply the project's rules, score."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase

from deployrisk.engine.checks.consistency import check_consistency
from deployrisk.engine.checks.drift import DEFAULT_MAX_HOPS, check_drift
from deployrisk.engine.checks.inputs import Release
from deployrisk.engine.checks.patch_verification import check_patch_verification
from deployrisk.engine.checks.test_impact import check_test_impact
from deployrisk.engine.findings import Finding, FindingCode, Report, Severity, Suppressed
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.scoring import score


@dataclass(frozen=True, slots=True)
class IgnoreRule:
    """Suppresses findings that match every field given. ``subject`` is a glob."""

    reason: str
    code: FindingCode | None = None
    subject: str | None = None

    def matches(self, finding: Finding) -> bool:
        if self.code is not None and finding.code is not self.code:
            return False
        return self.subject is None or fnmatchcase(finding.subject.display(), self.subject)


def run_checks(release: Release, *, max_hops: int = DEFAULT_MAX_HOPS) -> list[Finding]:
    """Patch Verification first: the other checks don't repeat what it reported."""
    verified = check_patch_verification(release)
    return [
        *verified,
        *check_consistency(release, reported=verified),
        *check_drift(release, reported=verified, max_hops=max_hops),
        *check_test_impact(release),
    ]


def apply_rules(
    findings: Iterable[Finding],
    *,
    ignore: Iterable[IgnoreRule] = (),
    severity: Mapping[FindingCode, Severity] | None = None,
) -> tuple[list[Finding], list[Suppressed]]:
    """Severity overrides first, then ignore rules (the first matching rule's reason wins)."""
    rules, overrides = list(ignore), severity or {}
    kept: list[Finding] = []
    suppressed: list[Suppressed] = []
    for finding in findings:
        if finding.code in overrides:
            finding = dataclasses.replace(finding, severity=overrides[finding.code])
        rule = next((r for r in rules if r.matches(finding)), None)
        if rule is None:
            kept.append(finding)
        else:
            suppressed.append(Suppressed(finding, rule.reason))
    return kept, suppressed


def build_report(
    findings: Iterable[Finding],
    *,
    release: Mapping[str, JsonValue] | None = None,
    ignore: Iterable[IgnoreRule] = (),
    severity: Mapping[FindingCode, Severity] | None = None,
    test_impact: Mapping[str, JsonValue] | None = None,
) -> Report:
    kept, suppressed = apply_rules(findings, ignore=ignore, severity=severity)
    result = score(kept)
    return Report(
        tuple(kept), release or {}, result.value, result.level, suppressed=tuple(suppressed),
        test_impact=test_impact,
    )  # fmt: skip
