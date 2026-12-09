"""Findings and reports: what the checks produce.

Every finding code, with the check that produces it and its default severity,
is registered in ``FINDING_SPECS``. ARCHITECTURE.md §4 is the human-readable
version of this table; a test keeps the two in sync.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Final

from deployrisk.engine.jsonutil import JsonValue, as_obj, get_list, get_obj, get_str
from deployrisk.engine.model import Layer, ObjectKey


class Severity(IntEnum):
    """Ordered: ``Severity.BLOCKER > Severity.HIGH``."""

    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    BLOCKER = 4

    @classmethod
    def parse(cls, value: str) -> Severity:
        try:
            return cls[value.upper()]
        except KeyError:
            raise ValueError(f"unknown severity {value!r}") from None


class Check(StrEnum):
    PATCH_VERIFICATION = "patch_verification"
    CONSISTENCY = "consistency"
    DRIFT = "drift"
    TEST_IMPACT = "test_impact"


class FindingCode(StrEnum):
    # Patch Verification (ARCHITECTURE §4.1)
    PATCH_OBJECT_DIFFERS = "PATCH_OBJECT_DIFFERS"
    PATCH_OBJECT_MISSING = "PATCH_OBJECT_MISSING"
    PATCH_OBJECT_EXTRA = "PATCH_OBJECT_EXTRA"
    PATCH_WRONG_TARGET = "PATCH_WRONG_TARGET"
    UNTESTED_CODE = "UNTESTED_CODE"
    MISSING_MODULE = "MISSING_MODULE"
    PROD_CHANGE_REVERTED = "PROD_CHANGE_REVERTED"
    # Environment Consistency (§4.2)
    SYNTAX_ERROR = "SYNTAX_ERROR"
    UNRESOLVED_DEPENDENCY = "UNRESOLVED_DEPENDENCY"
    STATEMENT_FAILED = "STATEMENT_FAILED"
    DESTRUCTIVE_CHANGE = "DESTRUCTIVE_CHANGE"
    SIGNATURE_CHANGE = "SIGNATURE_CHANGE"
    DATA_CHANGE = "DATA_CHANGE"
    CODE_DB_MISMATCH = "CODE_DB_MISMATCH"
    CONFIG_MISSING = "CONFIG_MISSING"
    DEPENDENCY_CHANGE = "DEPENDENCY_CHANGE"
    # Drift Detection (§4.3)
    INTERSECTING_DRIFT = "INTERSECTING_DRIFT"
    PROD_ONLY_CHANGE = "PROD_ONLY_CHANGE"
    CONFIG_DRIFT = "CONFIG_DRIFT"
    UNRELATED_DRIFT = "UNRELATED_DRIFT"
    # Test Impact (§4.4, Phase B)
    UNTESTED_CHANGE = "UNTESTED_CHANGE"

    @property
    def spec(self) -> FindingSpec:
        return FINDING_SPECS[self]


@dataclass(frozen=True, slots=True)
class FindingSpec:
    check: Check
    severity: Severity  # default; a check may raise or lower it with a reason


_PV, _CO, _DR, _TI = Check.PATCH_VERIFICATION, Check.CONSISTENCY, Check.DRIFT, Check.TEST_IMPACT
_S = Severity

FINDING_SPECS: Final[Mapping[FindingCode, FindingSpec]] = MappingProxyType(
    {
        FindingCode.PATCH_OBJECT_DIFFERS: FindingSpec(_PV, _S.HIGH),
        FindingCode.PATCH_OBJECT_MISSING: FindingSpec(_PV, _S.BLOCKER),
        FindingCode.PATCH_OBJECT_EXTRA: FindingSpec(_PV, _S.HIGH),
        FindingCode.PATCH_WRONG_TARGET: FindingSpec(_PV, _S.HIGH),
        FindingCode.UNTESTED_CODE: FindingSpec(_PV, _S.HIGH),
        FindingCode.MISSING_MODULE: FindingSpec(_PV, _S.BLOCKER),
        FindingCode.PROD_CHANGE_REVERTED: FindingSpec(_PV, _S.HIGH),
        FindingCode.SYNTAX_ERROR: FindingSpec(_CO, _S.BLOCKER),
        FindingCode.UNRESOLVED_DEPENDENCY: FindingSpec(_CO, _S.BLOCKER),
        FindingCode.STATEMENT_FAILED: FindingSpec(_CO, _S.BLOCKER),
        FindingCode.DESTRUCTIVE_CHANGE: FindingSpec(_CO, _S.HIGH),
        FindingCode.SIGNATURE_CHANGE: FindingSpec(_CO, _S.HIGH),
        FindingCode.DATA_CHANGE: FindingSpec(_CO, _S.INFO),
        FindingCode.CODE_DB_MISMATCH: FindingSpec(_CO, _S.BLOCKER),
        FindingCode.CONFIG_MISSING: FindingSpec(_CO, _S.BLOCKER),
        FindingCode.DEPENDENCY_CHANGE: FindingSpec(_CO, _S.MEDIUM),
        FindingCode.INTERSECTING_DRIFT: FindingSpec(_DR, _S.HIGH),
        FindingCode.PROD_ONLY_CHANGE: FindingSpec(_DR, _S.MEDIUM),
        FindingCode.CONFIG_DRIFT: FindingSpec(_DR, _S.MEDIUM),
        FindingCode.UNRELATED_DRIFT: FindingSpec(_DR, _S.INFO),
        FindingCode.UNTESTED_CHANGE: FindingSpec(_TI, _S.MEDIUM),
    }
)


@dataclass(frozen=True, order=True, slots=True)
class SourceLocation:
    """Where in the input a finding comes from: a patch file or a source file."""

    path: str
    line: int | None = None

    def __str__(self) -> str:
        return f"{self.path}:{self.line}" if self.line is not None else self.path

    def to_json(self) -> dict[str, JsonValue]:
        return {"path": self.path, "line": self.line}

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> SourceLocation:
        line = data.get("line")
        if line is not None and not isinstance(line, int):
            raise ValueError("SourceLocation.line must be an integer")
        return cls(get_str(data, "path"), line)


@dataclass(frozen=True, slots=True)
class Finding:
    """One problem, with enough evidence for a reviewer to act on it.

    ``path`` is the dependency chain that connects the subject to the release,
    e.g. (points.ts, tier.ts) for an INTERSECTING_DRIFT on tier.ts.
    """

    code: FindingCode
    severity: Severity
    layer: Layer
    subject: ObjectKey
    message: str
    path: tuple[ObjectKey, ...] = ()
    location: SourceLocation | None = None
    evidence: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence", MappingProxyType(dict(self.evidence)))

    @classmethod
    def create(
        cls,
        code: FindingCode,
        subject: ObjectKey,
        message: str,
        *,
        layer: Layer | None = None,
        severity: Severity | None = None,
        path: Iterable[ObjectKey] = (),
        location: SourceLocation | None = None,
        evidence: Mapping[str, JsonValue] | None = None,
    ) -> Finding:
        """Build a finding with the registered default severity and the subject's layer."""
        return cls(
            code=code,
            severity=severity if severity is not None else code.spec.severity,
            layer=layer if layer is not None else subject.layer,
            subject=subject,
            message=message,
            path=tuple(path),
            location=location,
            evidence=evidence or {},
        )

    @property
    def check(self) -> Check:
        return self.code.spec.check

    def sort_key(self) -> tuple[int, str, str, ObjectKey]:
        """Most severe first, then by check, code and subject: stable report order."""
        return (-self.severity, self.check.value, self.code.value, self.subject)

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "code": self.code.value,
            "check": self.check.value,
            "severity": self.severity.name,
            "layer": self.layer.value,
            "subject": self.subject.to_json(),
            "message": self.message,
            "path": [k.to_json() for k in self.path],
            "location": self.location.to_json() if self.location else None,
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> Finding:
        location = data.get("location")
        evidence = data.get("evidence", {})
        if not isinstance(evidence, dict):
            raise ValueError("Finding.evidence must be an object")
        return cls(
            code=FindingCode(get_str(data, "code")),
            severity=Severity.parse(get_str(data, "severity")),
            layer=Layer(get_str(data, "layer")),
            subject=ObjectKey.from_json(get_obj(data, "subject")),
            message=get_str(data, "message"),
            path=tuple(ObjectKey.from_json(as_obj(k)) for k in get_list(data, "path")),
            location=SourceLocation.from_json(as_obj(location)) if location is not None else None,
            evidence=evidence,
        )


@dataclass(frozen=True, slots=True)
class Suppressed:
    """A finding an ignore rule in deployrisk.yml matched: kept in the report, with the reason."""

    finding: Finding
    reason: str

    def to_json(self) -> dict[str, JsonValue]:
        return {"reason": self.reason, "finding": self.finding.to_json()}

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> Suppressed:
        return cls(Finding.from_json(get_obj(data, "finding")), get_str(data, "reason"))


REPORT_SCHEMA_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class Report:
    """The result of one analysis run.

    ``score`` and ``level`` come from ``engine.scoring``; ``suppressed`` findings
    don't count towards them.
    """

    findings: tuple[Finding, ...]
    release: Mapping[str, JsonValue] = field(default_factory=dict)  # refs, patch path, environments
    score: int | None = None
    level: Severity | None = None
    suppressed: tuple[Suppressed, ...] = ()
    test_impact: Mapping[str, JsonValue] | None = None  # tested objects per module (B2)

    def __post_init__(self) -> None:
        object.__setattr__(self, "findings", tuple(sorted(self.findings, key=Finding.sort_key)))
        object.__setattr__(
            self, "suppressed", tuple(sorted(self.suppressed, key=lambda s: s.finding.sort_key()))
        )
        object.__setattr__(self, "release", MappingProxyType(dict(self.release)))
        if self.score is not None and not 0 <= self.score <= 100:
            raise ValueError("score must be between 0 and 100")

    @property
    def highest_severity(self) -> Severity | None:
        return max((f.severity for f in self.findings), default=None)

    def by_check(self, check: Check) -> list[Finding]:
        return [f for f in self.findings if f.check is check]

    def with_code(self, code: FindingCode) -> list[Finding]:
        return [f for f in self.findings if f.code is code]

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "release": dict(self.release),
            "score": self.score,
            "level": self.level.name if self.level is not None else None,
            "findings": [f.to_json() for f in self.findings],
            "suppressed": [s.to_json() for s in self.suppressed],
            **({"test_impact": dict(self.test_impact)} if self.test_impact is not None else {}),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> Report:
        version = data.get("schema_version")
        if version != REPORT_SCHEMA_VERSION:
            raise ValueError(f"unsupported report schema_version {version!r}")
        score = data.get("score")
        level = data.get("level")
        if score is not None and not isinstance(score, int):
            raise ValueError("score must be an integer")
        if level is not None and not isinstance(level, str):
            raise ValueError("level must be a string")
        return cls(
            findings=tuple(Finding.from_json(as_obj(f)) for f in get_list(data, "findings")),
            release=get_obj(data, "release"),
            score=score,
            level=Severity.parse(level) if level is not None else None,
            suppressed=tuple(
                Suppressed.from_json(as_obj(s))
                for s in (get_list(data, "suppressed") if "suppressed" in data else [])
            ),
            test_impact=get_obj(data, "test_impact") if "test_impact" in data else None,
        )
