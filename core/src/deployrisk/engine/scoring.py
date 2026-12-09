"""Rule-based risk level and score (ARCHITECTURE §4.5).

The level is the highest severity among the (not suppressed) findings, with
INFO-only or empty releases at LOW. The 0-100 score is the sum of per-finding
points, held inside the level's band, so every point traces back to a finding
and the score never contradicts the level.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from deployrisk.engine.findings import Finding, Severity

S = Severity
WEIGHTS: Final[Mapping[Severity, int]] = MappingProxyType(
    {S.BLOCKER: 40, S.HIGH: 15, S.MEDIUM: 5, S.LOW: 2, S.INFO: 0}
)
BANDS: Final[Mapping[Severity, tuple[int, int]]] = MappingProxyType(
    {S.LOW: (0, 24), S.MEDIUM: (25, 49), S.HIGH: (50, 79), S.BLOCKER: (80, 100)}
)


@dataclass(frozen=True, slots=True)
class Score:
    value: int
    level: Severity
    raw: int  # sum of the findings' points, before the band is applied

    @property
    def band(self) -> tuple[int, int]:
        return BANDS[self.level]


def points(finding: Finding) -> int:
    return WEIGHTS[finding.severity]


def score(findings: Iterable[Finding]) -> Score:
    findings = list(findings)
    level = max([S.LOW, *(f.severity for f in findings)])
    raw = sum(points(f) for f in findings)
    low, high = BANDS[level]
    return Score(min(max(raw, low), high), level, raw)
