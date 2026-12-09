# DeployRisk — Roadmap: Zero → MVP

This document lists the steps, in order, from an empty repository to the MVP described in [ARCHITECTURE.md](ARCHITECTURE.md).
Every step has a **Done when** line: a checkable result. We don't start a step until the previous one is done, unless it's marked *(parallel)*.

**MVP definition** (business plan, milestone due Sep 2027): environment consistency check, patch verification and ready integrations, working end to end, with automated test coverage ≥ 80%.

Legend: ⬜ not started · 🟨 in progress · ✅ done

---

## Phase A: Engine + CLI

The goal is for `deployrisk analyze` to compare a SQL patch folder against live test and prod Postgres databases and print a useful report.

### A0. Project skeleton ✅
- Python 3.12 package `deployrisk` in `core/` (src layout), `pyproject.toml` (hatchling), `venv` + `pip` via `make install`.
- Tooling: `ruff` (lint and format), `mypy --strict`, `pytest` + `pytest-cov`.
- `docker-compose.yml` with **three Postgres 16 containers**: `pg-test` on port 54321, `pg-prod` on 54322 and `app-db` on 54320.
- A read-only role `deployrisk_ro` in pg-test and pg-prod (`docker/postgres/init/`).
- `core/Dockerfile` (multi-stage, non-root) and a `core` compose service (profile `tools`): `docker compose run --rm core ping --dsn …`.
- `Makefile`: `install`, `up`, `down`, `reset`, `seed`, `lint`, `fmt`, `typecheck`, `test`, `test-integration`, `check`, `docker-build`.
- GitHub Actions CI: lint, type-check, then unit and integration tests against the seeded databases, plus an image build with a smoke test.
- First CLI commands: `deployrisk version` and `deployrisk ping --dsn` (connects read-only, reports the session mode, and warns if the role can write).
- README with a quickstart.

**Done when:** `make up && make check` passes. ✅ (12 tests, 97% coverage)

### A1. Demo dataset ✅
A synthetic **loyalty** domain (tiers, members, accounts, transactions, point rules, campaigns) in PL/pgSQL-heavy style: business logic lives in functions, procedures, triggers and views. The full story and expected findings are in [demo/EXPECTED.md](demo/EXPECTED.md).
- `demo/base/`: the last released schema, shared by every environment.
- `demo/test_changes/`: applied **only to test**:
  - `10_release_campaign_cap.sql`: RELEASE-142, the feature being shipped;
  - `20_wip_tier_promo.sql`: unreleased WIP that `calc_points` calls, giving **intersecting drift**;
  - `30_wip_reporting.sql`: unreleased WIP that isn't connected to the patch, giving **unrelated drift**.
- `demo/prod_changes/10_hotfix_negative_amount.sql`: a hotfix applied **only to prod**.
- `pg-prod/app_baseline`: prod as of the last release (base only), which gives drift a direction.
- `demo/patches/good/`: RELEASE-142, hand-written in a different style (case, indentation, comments, dollar tags).
- `demo/patches/flawed/`: a body that differs from test, a helper missing from the patch, a view referencing a non-existent column, an object in the wrong schema, an extra untested procedure, and an `UPDATE` without `WHERE`.
- `make seed` rebuilds all three databases from scratch and can be run any number of times.

**Done when:** `make seed` builds the DBs from scratch, and the drift is the intended one. ✅ Guarded by `tests/integration/test_demo_dataset.py`. Both patches were also applied to a scratch copy of prod and compared with test at catalog level, and the results match `EXPECTED.md`.

### A2. Snapshot model ⬜
- `engine/model.py`: `ObjectKey(kind, schema, name, signature)`, `ObjectVersion`, `Snapshot`, `Finding`, `Severity`, `Report`.
- Object kinds: `TABLE`, `COLUMN`, `CONSTRAINT`, `INDEX`, `VIEW`, `MATERIALIZED_VIEW`, `FUNCTION`, `PROCEDURE`, `TRIGGER`, `SEQUENCE`, `TYPE`, `SCHEMA`.
- Tables are modelled as a parent object plus child objects (columns, constraints, indexes), so diffs are granular. "Column `amount` type changed" is more useful than "table differs".
- Serialization to and from JSON, so snapshots can be saved and compared offline.

**Done when:** the model has unit tests and a snapshot round-trips through JSON losslessly.

### A3. Normalization ⬜
- `engine/normalize/sql.py`: lowercase unquoted identifiers and keywords, collapse whitespace, remove comments (configurable), strip `CREATE OR REPLACE` / `CREATE` differences, default the schema to `public`, canonicalize the function header (argument types, `RETURNS`, `LANGUAGE`, volatility, `SECURITY`), and leave dollar-quote tags out of the comparison.
- Function bodies keep their **line structure**, so diffs can point at line numbers.
- Golden tests: pairs that are written differently but mean the same thing must normalize identically, and pairs with a real difference must not.

**Done when:** ≥ 30 golden-pair tests pass, including `pg_get_functiondef` output compared with hand-written DDL for the same function.

### A4. Connectors ⬜
- **A4a: Postgres catalog connector** (`connectors/postgres.py`):
  - Reads through `pg_catalog`: schemas, tables, columns, constraints, indexes, views (`pg_get_viewdef`), matviews, functions and procedures (`pg_get_functiondef`), triggers (`pg_get_triggerdef`), sequences, enum and composite types.
  - Schema include/exclude filters (system schemas are excluded by default).
  - Opens a `READ ONLY` transaction, refuses to run otherwise, and logs a warning if the role has write privileges.
- **A4b: Patch-folder reader** (`connectors/patch.py`):
  - Accepts a folder or `.zip`. Runs scripts in lexical order, or in the order given by an optional `manifest.txt`.
  - Splits statements correctly (dollar quotes, `$tag$`, comments, `;` inside strings).
  - Classifies each statement (CREATE/REPLACE, ALTER, DROP, DML, other) and records the target object, **file and line**, for evidence and for the static rules.
- **A4c: Shadow database** (`connectors/shadow.py`, ARCHITECTURE §2.1):
  - A `pg-shadow` service in docker-compose (Postgres 16, `tmpfs`, not reachable by customer credentials). The core image gets `postgresql-client` for `pg_dump`.
  - Copy prod's schema into a fresh shadow DB with `pg_dump --schema-only` (read-only role), then restore.
  - Apply the patch statement by statement in savepoints, collecting errors with file and line, then snapshot the shadow with the catalog connector. Drop the shadow DB afterwards.

**Done when:** connector tests run against the docker DBs, the catalog snapshot of `pg-test` matches the demo dataset's object list, and applying `patches/flawed` to the shadow reports exactly one failing statement (`03_views.sql`).

### A5. Patch Verification check ⬜
- `engine/checks/patch_verification.py`
- Input: T (test), P (prod), S (shadow = prod + patch). The patch set is the set of objects where S ≠ P.
- Findings and their exact rules are in ARCHITECTURE §3.1: `PATCH_OBJECT_DIFFERS` (with a unified diff and line numbers), `PATCH_OBJECT_MISSING` (referenced and non-existent in prod), `PATCH_OBJECT_EXTRA`, `PATCH_WRONG_TARGET` (an EXTRA object matching a T object under another schema, name or signature).
- Tables need no special ALTER handling: the shadow already holds the post-patch table, so columns and constraints are compared directly.

**Done when:** the flawed demo patch produces exactly F1, F2, F4 and F5 from `EXPECTED.md`, and the good patch produces none.

### A6. Dependency graph + Drift Detection ⬜
- `engine/deps.py`: a graph with edges from `pg_depend` and `pg_rewrite` (views, FKs, triggers → functions) **plus** references parsed from PL/pgSQL bodies (calls, table reads and writes).
- `engine/checks/drift.py`: drift is the set of objects where S ≠ T, minus objects already reported by Patch Verification.
  - `INTERSECTING_DRIFT` (HIGH): a drift object is within N hops of a patch object (default N = 2), with the dependency path shown as evidence.
  - `PROD_ONLY_CHANGE` (MEDIUM): with a baseline (`--baseline` DSN or snapshot), a drift object that changed on prod (P ≠ B), e.g. a hotfix that test never had.
  - `UNRELATED_DRIFT` (INFO).

**Done when:** D1, D2 and D3 from `EXPECTED.md` are reported with the right codes and paths, both with and without a baseline.

### A7. Environment Consistency check ⬜
- `engine/checks/consistency.py`: built on the shadow apply results (A4c) plus static rules on the statements (ARCHITECTURE §3.2).
  - `SYNTAX_ERROR` and `STATEMENT_FAILED`: statements Postgres rejected in the shadow, with file and line.
  - `UNRESOLVED_DEPENDENCY`: failed statements caused by missing objects or columns, plus missing references found in PL/pgSQL bodies (folded into `PATCH_OBJECT_MISSING` when that already explains it).
  - `DESTRUCTIVE_CHANGE`: `DROP TABLE/COLUMN/FUNCTION/VIEW/INDEX`, `TRUNCATE`, column type narrowing, `NOT NULL` added without a default, unqualified DELETE or UPDATE.
  - `SIGNATURE_CHANGE`: function argument types changed while callers still use the old signature.
  - `DATA_CHANGE` (INFO): qualified data statements.
- Later, behind a flag: the `plpgsql_check` extension in the shadow image, for deeper body validation.

**Done when:** F3, F6 and G2 from `EXPECTED.md` are detected, with no other consistency findings on the good patch.

### A8. Scoring, report, CLI ⬜
- `engine/scoring.py`: severity weights mapped to a 0–100 score and a level (`LOW`/`MEDIUM`/`HIGH`/`BLOCKER`). Each point is traceable to a finding.
- Report renderers: **JSON** (stable schema, versioned), **Markdown** (also used for the PR comment), and **JUnit XML** for CI.
- CLI (`typer`):
  ```
  deployrisk analyze --patch ./patches/flawed \
      --test  "postgresql://deployrisk_ro@localhost:54321/app" \
      --prod  "postgresql://deployrisk_ro@localhost:54322/app" \
      --baseline "postgresql://deployrisk_ro@localhost:54322/app_baseline" \
      --shadow "postgresql://postgres@localhost:54323/postgres" \
      --format md --out report.md --fail-on high
  deployrisk snapshot --dsn ... --out prod.json      # offline capture
  deployrisk analyze --test-snapshot test.json --prod-snapshot prod.json ...
  ```
- Config file `deployrisk.yml`: schema filters, normalization options, severity overrides and ignore rules (with a required reason, for auditability).
- DSN passwords come from env vars or `~/.pgpass`, and are never printed.

**Done when:** the full end-to-end run on the demo gives a report that matches `EXPECTED.md` exactly, and the exit code is correct for `--fail-on`.

### ✅ Milestone A: "Engine works"
- The demo E2E test is green in CI and coverage of `engine/` is ≥ 80%.
- Tag `v0.1.0`.
- **Demo-able to pilot candidates from a laptop.**

---

## Phase B: Integration and service

### B1. GitHub Action + PR comment ⬜
- `action.yml` (Docker or composite) that runs `deployrisk analyze` on the patch folder changed in the PR.
- Posts or updates a **single sticky PR comment** with the Markdown report, and sets a check run status (pass, warn or fail).
- An example workflow in `examples/github/`.

**Done when:** a sample repo's PR containing the flawed patch gets the comment and a failing check.

### B2. Test Impact ⬜
- Module mapping rules in `deployrisk.yml` (schema or name prefix → module).
- Ingest **pgTAP** results and coverage (e.g. `plpgsql_check` profiler output), plus Cobertura/JaCoCo/lcov for app code.
- `UNTESTED_CHANGE` findings; a "tested objects %" section in the report.

**Done when:** the demo includes pgTAP tests for some functions, and the untested changed ones are flagged.

### B3. App store (Postgres) ⬜
- An SQLAlchemy + Alembic schema from ARCHITECTURE §7: project, environment, run, snapshot, snapshot_object, finding, report, approval, deployment_outcome.
- The CLI can optionally `--store <dsn>` to persist runs. That's the start of the history the ML phase needs.

**Done when:** migrations run up and down cleanly, and repeated CLI runs show up as history rows.

### B4. API + worker ⬜
- FastAPI: CRUD for projects and environments (credentials referenced, not stored in plain text), `POST /runs`, `GET /runs/{id}`, `GET /runs/{id}/report`, `POST /runs/{id}/approval`, `POST /runs/{id}/outcome`.
- Worker on a Postgres-backed queue (`procrastinate`) executes the runs.
- API-key auth for the MVP. SSO/LDAP comes after the MVP.
- OpenAPI docs and contract tests.
- `api/Dockerfile` (one image for api and worker), with `api` and `worker` services added to `docker-compose.yml`.

**Done when:** creating a run through the API produces the same report as the CLI, and an approval is stored with an audit entry.

### ✅ Milestone B: "Service works"
Tag `v0.2.0`. GitHub flow and API usable together.

---

## Phase C: UI and packaging

### C1. Web UI (Next.js + TypeScript) ⬜
- Pages: projects → environments → run list → **report view** (findings grouped by check and severity, side-by-side diffs, dependency path for drift) → approve or reject with a comment.
- A typed API client generated from OpenAPI.
- `web/Dockerfile` (Next.js standalone output) and a `web` service in `docker-compose.yml`.
- Turkish and English i18n from day one, as the business plan requires Turkish UI support.

**Done when:** a team lead can review the flawed demo run and reject it without leaving the UI.

### C2. On-prem package ⬜
- `deploy/docker-compose.yml` for the production on-prem install: api, worker, web and app-db, using prebuilt images from each component's `Dockerfile`. Images pinned and buildable offline. Separate from the root dev compose file, which also has the simulated test and prod DBs.
- **No outbound network calls** by default; verified by a test that runs with networking disabled.
- Install, upgrade and backup docs. A read-only role setup script for customer DBs.
- KVKK notes: what is read (schema and source metadata only, no data rows) and where it is stored.

**Done when:** a fresh VM with only Docker can install, run the demo and produce a report by following the docs.

### C3. Hardening for pilots ⬜
- Performance: snapshot a schema with ≥ 5,000 objects in < 60 s.
- Error handling and clear messages: unreachable DB, permission denied, an unparsable script.
- A false-positive feedback loop: "mark as not an issue" in the UI, which feeds into the ignore rules.
- Measured overall coverage ≥ 80% and an E2E suite in CI.

### 🎯 Milestone MVP: `v1.0.0-mvp`
- [ ] Patch Verification, Drift Detection and Environment Consistency are working against live Postgres
- [ ] CLI, GitHub Action, API and Web UI
- [ ] On-prem Docker Compose package
- [ ] Automated test coverage ≥ 80%
- [ ] The demo dataset produces exactly the findings in `EXPECTED.md`

---

## After the MVP (not in scope yet)
- **Pilots** (Oct 2027 – Mar 2028): ≥ 500 real patches analyzed, false-alarm rate < 20%.
- **ML risk score:** train on ApacheJIT (AUC ≥ 0.75), add SHAP explanations, then calibrate per customer using `deployment_outcome`.
- **LLM explanations**, sending no personal data and with an optional local model.
- **Oracle connector** (PL/SQL), then MSSQL.
- **More integrations:** GitLab, Jenkins, Jira, SonarQube.
- **App-code config diff:** properties, YAML and env files across environments.
- SSO/LDAP, RBAC, ISO 27001 readiness.
