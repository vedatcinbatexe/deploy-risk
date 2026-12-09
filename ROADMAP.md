# DeployRisk — Roadmap: Zero → MVP

This document lists the steps, in order, from an empty repository to the MVP described in [ARCHITECTURE.md](ARCHITECTURE.md).
Every step has a **Done when** line: a checkable result. We don't start a step until the previous one is done, unless it's marked *(parallel)*.

**MVP definition** (business plan, milestone due Sep 2027): environment consistency check, patch verification and ready integrations, working end to end, with automated test coverage ≥ 80%.

Legend: ⬜ not started · 🟨 in progress · ✅ done

---

## Phase A: Engine + CLI

The goal is for `deployrisk analyze` to compare a SQL patch folder against live test and prod Postgres databases and print a useful report.

### A0. Project skeleton ⬜
- Python 3.12 package `deployrisk` (src layout), `pyproject.toml`, `uv` for env and locking.
- Tooling: `ruff` (lint and format), `mypy` (strict on `engine/`), `pytest` + `pytest-cov`.
- `docker-compose.yml` with **three Postgres 16 containers**: `pg-test` on port 54321, `pg-prod` on 54322 and `app-db` on 54320. ✅ *(done ahead of A0)*
- A read-only role `deployrisk_ro` created in pg-test and pg-prod (`docker/postgres/init/`). ✅
- `core/Dockerfile`, so the CLI runs as `docker compose run --rm core analyze ...`, added to the compose file.
- A `Makefile` or `justfile`: `up`, `down`, `seed`, `test`, `lint`.
- GitHub Actions CI: lint, type-check and tests on every push.
- README with a quickstart.

**Done when:** `make up && make test` passes locally and in CI, with an empty placeholder test suite.

### A1. Demo dataset ⬜
A synthetic **loyalty/payments** domain (members, accounts, transactions, point rules, campaigns) in PL/pgSQL-heavy style: business logic lives in functions, procedures, triggers and views.
- `demo/base/`: the schema shared by both environments (the "last release").
- `demo/test_only/`: changes applied **only to test**:
  - the feature being released (it should go into the patch);
  - an **unrelated in-progress change** (drift, and it overlaps the patch through a function call);
  - an unrelated change that doesn't overlap (harmless drift).
- `demo/prod_only/`: a hotfix that was applied **only to prod** (reverse drift).
- `demo/patches/good/`: a correct patch.
- `demo/patches/flawed/`: a patch with deliberate mistakes:
  - one function body that differs from the tested version (a forgotten last-minute fix);
  - one changed object missing from the patch;
  - one extra object that was never tested;
  - one object created in the wrong schema;
  - a `DROP COLUMN` (destructive change);
  - a reference to an object that doesn't exist in prod.
- `demo/EXPECTED.md` lists every seeded problem and the finding code we expect for it. **This is our acceptance test.**
- `make seed` loads base plus the env-specific changes into each container.

**Done when:** `make seed` builds both DBs from scratch, and a manual `psql` diff shows the intended drift.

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
- **A4b: Patch-folder connector** (`connectors/patch.py`):
  - Accepts a folder or `.zip`. Runs scripts in lexical order, or in the order given by an optional `manifest.txt`.
  - Splits statements correctly (dollar quotes, `$tag$`, comments, `;` inside strings).
  - Classifies each statement: CREATE/REPLACE (gives an object version), ALTER (gives an object change), DROP, DML (data fix: reported, not compared), and unknown (warning).
  - Records the source file and line for each object, for evidence.

**Done when:** connector tests run against the docker DBs (Testcontainers in CI), and the catalog snapshot of `pg-test` matches the demo dataset's object list.

### A5. Patch Verification check ⬜
- `engine/checks/patch_verification.py`
- Input: the patch snapshot, the test snapshot and the prod snapshot.
- "Changed in test" is defined as `test ≠ prod` for an object. This is the release candidate set.
- Findings: `PATCH_OBJECT_DIFFERS` (with a unified diff and line numbers), `PATCH_OBJECT_MISSING`, `PATCH_OBJECT_EXTRA`, `PATCH_WRONG_TARGET` (fuzzy match on name or body across schemas and signatures).
- Applying ALTER statements: build the "post-patch" version of a table by applying ALTERs to the prod version, then compare it with test.

**Done when:** the flawed demo patch produces exactly the A5-related findings listed in `EXPECTED.md`, and the good patch produces none.

### A6. Dependency graph + Drift Detection ⬜
- `engine/deps.py`: a graph with edges from `pg_depend` and `pg_rewrite` (views, FKs, triggers → functions) **plus** references parsed from PL/pgSQL bodies (calls, table reads and writes).
- `engine/checks/drift.py`: drift is the set of objects where test ≠ prod, minus objects covered by the patch.
  - `INTERSECTING_DRIFT` (HIGH): a drift object is within N hops of a patch object (default N = 2), with the dependency path shown as evidence.
  - `UNRELATED_DRIFT` (INFO).
  - `PROD_ONLY_CHANGE` (MEDIUM): a prod hotfix that the patch would overwrite, or that test doesn't have.

**Done when:** the demo's overlapping in-progress change is flagged HIGH with the correct path, the non-overlapping one is INFO, and the prod hotfix is detected.

### A7. Environment Consistency check ⬜
- `engine/checks/consistency.py`: simulate `prod + patch` in memory.
  - `SYNTAX_ERROR`: a statement sqlglot cannot parse that isn't a recognized PL/pgSQL body.
  - `UNRESOLVED_DEPENDENCY`: a reference to an object or column that doesn't exist after the patch, with the source file and line.
  - `DESTRUCTIVE_CHANGE`: `DROP TABLE/COLUMN/FUNCTION`, `TRUNCATE`, column type narrowing, `NOT NULL` added without a default, unqualified DELETE or UPDATE.
  - `SIGNATURE_CHANGE`: function argument types changed while callers still use the old signature.
- An optional `--dry-run-on <dsn>` mode runs the patch inside `BEGIN … ROLLBACK` on a **disposable** database (never prod) for real compile validation. It ships later behind a flag.

**Done when:** every A7 item in `EXPECTED.md` is detected, with no false positives on the good patch.

### A8. Scoring, report, CLI ⬜
- `engine/scoring.py`: severity weights mapped to a 0–100 score and a level (`LOW`/`MEDIUM`/`HIGH`/`BLOCKER`). Each point is traceable to a finding.
- Report renderers: **JSON** (stable schema, versioned), **Markdown** (also used for the PR comment), and **JUnit XML** for CI.
- CLI (`typer`):
  ```
  deployrisk analyze --patch ./patches/flawed \
      --test  "postgresql://deployrisk_ro@localhost:54321/app" \
      --prod  "postgresql://deployrisk_ro@localhost:54322/app" \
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
