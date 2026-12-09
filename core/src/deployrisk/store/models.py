"""The app store schema (ARCHITECTURE §8): projects, runs, snapshots, findings, reports,
approvals, deployment outcomes, plus API keys and an audit log for the service.

Secrets are never stored: an environment's database is a *reference* (``env:VAR`` or
``file:/path``) resolved by the worker at run time, and config values only ever
appear as the salted digests the config connector produces.

Migrations are written by hand in ``migrations/versions``; a test checks that they
produce exactly this metadata.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

RUN_STATUSES = ("queued", "running", "succeeded", "failed")
ENVIRONMENT_KINDS = ("test", "prod", "other")
DECISIONS = ("approved", "rejected")
OUTCOMES = ("success", "rollback", "incident")

type Json = dict[str, Any]


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {Json: JSONB, datetime: DateTime(timezone=True)}  # noqa: RUF012


class Project(Base):
    __tablename__ = "project"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # deployrisk.yml without environments: repo, code, database, tests, modules, ignore, …
    settings: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _now()


class Environment(Base):
    __tablename__ = "environment"
    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        CheckConstraint(_in("kind", ENVIRONMENT_KINDS), name="kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(10))
    git_ref: Mapped[str | None] = mapped_column(String(500))
    db_config_ref: Mapped[str | None] = mapped_column(String(500))  # env:VAR or file:/path
    baseline_db_ref: Mapped[str | None] = mapped_column(String(500))
    config_source_ref: Mapped[str | None] = mapped_column(String(500))  # a config file path


class Run(Base):
    """One analysis. Also the worker's queue: queued runs are claimed with SKIP LOCKED."""

    __tablename__ = "run"
    __table_args__ = (
        CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        Index("ix_run_project_id_created_at", "project_id", "created_at"),
        Index("ix_run_queued", "created_at", postgresql_where=text("status = 'queued'")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    release_ref: Mapped[str | None] = mapped_column(String(500))
    sql_patch_ref: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(20))
    request: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    triggered_by: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _now()
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class Snapshot(Base):
    __tablename__ = "snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    environment_id: Mapped[int | None] = mapped_column(
        ForeignKey("environment.id", ondelete="SET NULL")
    )
    environment: Mapped[str] = mapped_column(String(100))  # test, prod, release, baseline
    layer: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(50))
    ref: Mapped[str] = mapped_column(String(1000))
    captured_at: Mapped[datetime | None]


class SnapshotObject(Base):
    """Every object's hash and metadata; the normalized text only for objects a finding
    names (its subject or path), which is what a reviewer needs to see a diff."""

    __tablename__ = "snapshot_object"

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshot.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    hash: Mapped[str] = mapped_column(String(200))
    normalized_text: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[Json] = mapped_column("metadata", server_default=text("'{}'::jsonb"))


class SnapshotEdge(Base):
    __tablename__ = "snapshot_edge"

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshot.id", ondelete="CASCADE"), primary_key=True
    )
    from_key: Mapped[str] = mapped_column(Text, primary_key=True)
    to_key: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), primary_key=True)


class Finding(Base):
    __tablename__ = "finding"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    check: Mapped[str] = mapped_column(String(40))
    code: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(10))
    layer: Mapped[str] = mapped_column(String(20))
    object_key: Mapped[str] = mapped_column(Text)  # kind:display, e.g. function:loyalty.f(int)
    message: Mapped[str] = mapped_column(Text)
    location: Mapped[Json | None]
    path: Mapped[Json] = mapped_column(server_default=text("'[]'::jsonb"))
    evidence: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
    suppressed_reason: Mapped[str | None] = mapped_column(Text)  # ignored by deployrisk.yml


class Report(Base):
    __tablename__ = "report"

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), primary_key=True)
    risk_level: Mapped[str | None] = mapped_column(String(10))
    score: Mapped[int | None]
    summary: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
    document: Mapped[Json]  # the JSON report, so every format renders as the CLI does


class Approval(Base):
    __tablename__ = "approval"
    __table_args__ = (CheckConstraint(_in("decision", DECISIONS), name="decision"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    decision: Mapped[str] = mapped_column(String(10))
    user: Mapped[str] = mapped_column(String(200))
    comment: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = _now()


class DeploymentOutcome(Base):
    """What happened after the deployment: the labels the ML phase trains on."""

    __tablename__ = "deployment_outcome"
    __table_args__ = (CheckConstraint(_in("result", OUTCOMES), name="result"),)

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), primary_key=True)
    deployed_at: Mapped[datetime]
    result: Mapped[str] = mapped_column(String(10))
    notes: Mapped[str | None] = mapped_column(Text)
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = _now()


class ApiKey(Base):
    """API keys are stored as SHA-256 digests; the key itself is shown once, at creation."""

    __tablename__ = "api_key"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _now()
    revoked_at: Mapped[datetime | None]


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = _now()
    actor: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(100))
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("run.id", ondelete="SET NULL"), index=True
    )
    details: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
