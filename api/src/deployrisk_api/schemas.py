"""Request and response bodies (the OpenAPI contract, see api/openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from deployrisk_api.secrets import REF_PATTERN

Ref = Annotated[str, StringConstraints(pattern=REF_PATTERN, max_length=500)]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShadowSettings(Strict):
    dsn_ref: Ref = Field(description="Credential reference for the shadow server DSN.")
    pg_dump: str = Field("pg_dump", description="pg_dump command (prod's major version).")
    dump_source_ref: Ref | None = Field(None, description="prod as pg_dump reaches it.")


class ProjectSettings(Strict):
    """deployrisk.yml without environments; DSNs only as references."""

    repo: str | None = Field(None, description="Git repository, relative to the workspace.")
    code: dict[str, Any] = Field(default_factory=dict)
    database: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    tests: dict[str, Any] = Field(default_factory=dict)
    modules: list[dict[str, Any]] = Field(default_factory=list)
    ignore: list[dict[str, Any]] = Field(default_factory=list)
    severity: dict[str, str] = Field(default_factory=dict)
    drift: dict[str, Any] = Field(default_factory=dict)
    shadow_db: ShadowSettings | None = None


class ProjectIn(Strict):
    name: Name
    settings: ProjectSettings = Field(default_factory=ProjectSettings)


class ProjectPatch(Strict):
    settings: ProjectSettings


class EnvironmentIn(Strict):
    kind: Literal["test", "prod", "other"] | None = Field(
        None, description="Default: the environment's name if it is test or prod, else other."
    )
    git_ref: str | None = Field(None, max_length=500)
    db_ref: Ref | None = Field(None, description="Credential reference for the DSN.")
    baseline_db_ref: Ref | None = Field(
        None, description="prod baseline: a DSN reference, or file:/… .json snapshot."
    )
    config_path: str | None = Field(None, max_length=500, description="Config file path.")


class EnvironmentOut(BaseModel):
    id: int
    name: str
    kind: str
    git_ref: str | None
    db_ref: str | None
    baseline_db_ref: str | None
    config_path: str | None


class ProjectOut(BaseModel):
    id: int
    name: str
    settings: dict[str, Any]
    created_at: datetime
    environments: list[EnvironmentOut]


class RunIn(Strict):
    project_id: int
    release_ref: str | None = Field(None, max_length=500, description="Git ref of the release.")
    sql_patch: str | None = Field(None, max_length=1000, description="Path in the workspace.")
    coverage: list[str] = Field(default_factory=list, description="lcov paths in the workspace.")
    use_baseline: bool = True

    @model_validator(mode="after")
    def _something(self) -> RunIn:
        if self.release_ref is None and self.sql_patch is None:
            raise ValueError("give a release_ref, a sql_patch, or both")
        return self


class ApprovalIn(Strict):
    decision: Literal["approved", "rejected"]
    comment: str | None = Field(None, max_length=5000)


class ApprovalOut(BaseModel):
    id: int
    decision: str
    user: str
    comment: str | None
    decided_at: datetime


class OutcomeIn(Strict):
    result: Literal["success", "rollback", "incident"]
    deployed_at: datetime
    notes: str | None = Field(None, max_length=5000)


class OutcomeOut(BaseModel):
    result: str
    deployed_at: datetime
    notes: str | None
    recorded_by: str
    recorded_at: datetime


class RunOut(BaseModel):
    id: int
    project_id: int
    status: Literal["queued", "running", "succeeded", "failed"]
    release_ref: str | None
    sql_patch: str | None
    request: dict[str, Any]
    triggered_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    risk_level: str | None = None
    score: int | None = None
    summary: dict[str, Any] | None = None
    approvals: list[ApprovalOut] = Field(default_factory=list)
    outcome: OutcomeOut | None = None
