# DeployRisk — Roadmap: Zero → MVP

This document lists the steps, in order, from an empty repository to the MVP described in [ARCHITECTURE.md](ARCHITECTURE.md).
Every step has a **Done when** line: a checkable result. We don't start a step until the previous one is done, unless it's marked *(parallel)*.

**MVP definition** (business plan, milestone due Sep 2027): environment consistency check, patch verification and ready integrations, working end to end, with automated test coverage ≥ 80%.

Legend: ⬜ not started · 🟨 in progress · ✅ done

---

## Phase A: Engine + CLI

The goal is for `deployrisk analyze` to take a release (a git ref and/or a SQL patch folder), compare it with what test and prod actually run (code, database, config), and print a useful report.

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

### A1. Demo: database ✅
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

### A1b. Demo: application code + config ✅
A small **Next.js (App Router, TypeScript)** app, `loyalty-web`, on top of the same loyalty database, with realistic git history. The source lives in `demo/app/` as ordered **overlays**. `demo/make_app_repo.sh` builds a real git repo from them into `demo/.generated/loyalty-web` (git-ignored, rebuilt deterministically).
- Branches: `env/prod` (what prod runs, including a hotfix commit), `env/test` (release + WIP features merged), `release/142` (the correct release), `release/142-flawed` (a bad cherry-pick plus a commit after QA).
- `demo/config/test.env`, `demo/config/prod.env`: environment config with one key missing in prod and one differing value.
- `demo/deployrisk.yml`: the demo's project config (environments, schemas, `env_specific` config keys).
- `demo/EXPECTED.md` gets the code, config and cross-layer findings: 10 for the good scenario, 18 rows plus DB drift for the flawed one.

**Done when:** the script builds the repo with stable branch contents, and a test checks the branch layout and the seeded differences. ✅ `make seed` builds it, the SHAs are identical on every rebuild, and `core/tests/test_demo_app_repo.py` guards the branch diffs, the untested commit (by patch-id) and the reverted hotfix.

### A2. Snapshot model ✅
- `engine/model.py`: `Layer` (code, db, config), `ObjectKind`, `ObjectKey(kind, namespace, name)`, `ObjectVersion`, `Edge(src, dst, kind)`, `Snapshot`, `Finding`, `Severity`, `Report`.
- DB kinds: `TABLE`, `COLUMN`, `CONSTRAINT`, `INDEX`, `VIEW`, `MATERIALIZED_VIEW`, `FUNCTION`, `PROCEDURE`, `TRIGGER`, `SEQUENCE`, `TYPE`, `SCHEMA`. Code kinds: `FILE`, `PACKAGE`. Config kind: `CONFIG`.
- Tables are a parent object plus child objects (columns, constraints, indexes), so diffs are granular.
- `SnapshotDiff`: added, removed and changed keys between two snapshots.
- JSON serialization, so snapshots can be saved and compared offline.

**Done when:** the model has unit tests and a snapshot round-trips through JSON losslessly. ✅
- `engine/model.py`: keys, versions, edges, snapshots (with invariants: one layer per snapshot, every edge starts inside it), `SnapshotDiff`, `content_hash`, and `config_value_digest` (per-run HMAC).
- `engine/findings.py`: `Severity`, `Check`, `FindingCode` with the `FINDING_SPECS` registry, `SourceLocation`, `Finding`, `Report` (sorted most severe first).
- `engine/jsonutil.py`: deterministic `dumps` / `loads`; both documents carry a `schema_version`.
- 40 new tests (60 in total, 99% coverage), including a check that ARCHITECTURE §4 and `demo/EXPECTED.md` use exactly the registered codes and default severities.

### A3. SQL body normalization ✅
- `engine/normalize/sql.py`: for function and procedure bodies (which Postgres stores verbatim): strip comments (configurable), collapse whitespace, and lowercase keywords and unquoted identifiers **outside string literals and quoted identifiers**.
- Bodies keep their **line structure**, so diffs can point at line numbers.
- Code files are compared by git blob hash, so they don't need normalization in the MVP. Whitespace-insensitive code comparison is a later option.

**Done when:** golden tests pass: pairs that differ only in style normalize identically (including the demo's `campaign_bonus`), and pairs with a real difference don't (including the demo's `calc_points`). ✅
- `sql/tokenizer.py`: a lenient PostgreSQL/PL/pgSQL tokenizer (nested comments, `E''` strings, dollar quotes, `$1`, `::`, `:=`, `..`, Postgres operator rules). It never raises, and its tokens reassemble the input exactly. A4 reuses it for the statement splitter and body references.
- `engine/normalize/sql.py`: `normalize_body` (canonical text + hash + lines with original line numbers), `diff_bodies` and `format_diff`.
- 36 golden pairs (24 same, 12 different), plus rendering, option and diff tests. The demo checks: the good `campaign_bonus` differs in text but normalizes to the tested one, and the flawed `calc_points` diff is exactly the missing `ORDER BY` line, at its original line number.
- Integration test: `pg_proc.prosrc` is byte-identical to the text between the dollar quotes, and the comparisons hold against the live catalog.

### A4. Database connectors ✅
- **A4a: Postgres catalog** (`connectors/postgres.py`): reads every DB kind from A2 through `pg_catalog`; schema include/exclude filters; read-only session (done in A0); **edges** from `pg_depend`/`pg_rewrite` plus references extracted from PL/pgSQL bodies.
- **A4b: SQL patch reader** (`connectors/sql_patch.py`): folder or `.zip`, lexical order or `manifest.txt`; a statement splitter that handles dollar quotes, comments and `;` in strings; classifies each statement (CREATE/REPLACE, ALTER, DROP, DML, other) with its target object, file and line.
- **A4c: Shadow database** (`connectors/shadow.py`): a `pg-shadow` compose service (Postgres 16, `tmpfs`); `pg_dump --schema-only` from prod with the read-only role; apply the patch statement by statement in savepoints, collecting errors with file and line; snapshot it; drop it. The core image gets `postgresql-client`.

**Done when:** the `pg-test` snapshot matches the demo's object list and expected edges (e.g. `calc_points → get_tier_multiplier`), and applying `patches/flawed` to the shadow reports exactly one failing statement (`03_views.sql`). ✅
- A4a `connectors/postgres_catalog.py`: schemas, tables (unlogged, partitioned), columns (identity, generated, collation), constraints, indexes, views, materialized views, sequences, enum/composite/domain types, functions and procedures (header + normalized body), triggers. Edges: FKs, view dependencies, triggers, and calls/reads/writes from function bodies; unresolved body references kept on the routine.
- A4b `sql/statements.py` + `connectors/sql_patch.py`: splitter (strings, comments, dollar quotes, `BEGIN ATOMIC`, psql meta-commands); classification (create/replace/alter/drop/data/transaction/session/other, targets, `UPDATE`/`DELETE` with or without `WHERE`); folder, zip (with or without a top folder), single file, `manifest.txt`; UTF-8 with BOM and CRLF; size limit.
- A4c `connectors/shadow.py` + `pg-shadow` service (tmpfs, :54323): `pg_dump --schema-only` with the password passed through the environment and redacted from errors; version check; throw-away database per run, always dropped; savepoint per statement with SQLSTATE and the patch line of the error.
- Demo results: the good patch applies 7/7, and its shadow differs from test only by the two WIP objects and the prod hotfix. The flawed patch fails once (`03_views.sql:5`, 42703 `c.bonus_cap`); its shadow shows `public.points_expiring`, the extra `purge_expired_points`, the missing `campaign_bonus`, and `calc_points` with an unresolved call to it.

### A5. Code and config connectors ✅
- **A5a: Git** (`connectors/git.py`): file tree and blob hashes at a ref; `rev-list` between refs (commits on each side); changed files per commit; works on a local clone; refuses to write.
- **A5b: TS/JS import graph** (`connectors/typescript.py`): `tree-sitter` parsing of `.ts/.tsx/.js/.jsx/.mjs/.cjs`; resolves relative imports, `tsconfig.json` `paths` (`@/…`), `index` files and extensions; marks external packages; extracts **code→DB** references (`schema.object` in SQL strings and template literals, `.rpc('name')`) and **code→config** references (`process.env.X`, `import.meta.env.X`).
- **A5c: Config** (`connectors/config.py`): `.env`, JSON and YAML flattened to keys; values hashed, never stored.
- **A5d: npm dependencies** (`connectors/npm.py`): `package.json` plus `package-lock.json` (pnpm and yarn later): direct dependencies and resolved versions.

**Done when:** on the demo repo, the `env/test` snapshot has the expected import edges (e.g. `app/api/points/route.ts → lib/points.ts → lib/tier.ts`), code→DB edges (`lib/points.ts → loyalty.calc_points`) and code→config edges. ✅
- A5a `connectors/git.py`: trees and blob contents (one `cat-file --batch`), commits between refs with changed files and stable patch-ids, `unmatched()` for "never on test" with cherry-picks counted as tested. Read-only plumbing only; user/system git config ignored.
- A5b `connectors/typescript.py` + `connectors/code.py`: tree-sitter (TS, TSX, JS); imports of every form, including `import type`; resolution with tsconfig `baseUrl`/`paths`/`extends`, extensions, `index` files and `.js`→`.ts`; npm packages and Node built-ins. Code→DB references stay on the file and are resolved against a DB snapshot by `link_code_to_db` (every overload; unresolved ones are listed). Config reads record whether the code has a fallback.
- A5c `connectors/config.py`: `.env` (export, quotes, multi-line, comments), JSON and YAML flattened to dotted keys; values only as per-run HMAC digests; `env_specific` globs marked.
- A5d `connectors/npm.py`: package.json sections plus package-lock v1/v2/v3 top-level versions.
- Demo results: `env/test` has `api/points/route.ts → lib/points.ts → lib/tier.ts` and `lib/points.ts → loyalty.calc_points(bigint,numeric,text)`. The flawed release has the missing `./campaign-cap` import (F7), the untested grace-period commit (F8), the reverted INC-5521 (F9), the call to `loyalty.points_expiring` that the flawed shadow lacks (F10), and `POINTS_EXPIRY_GRACE_DAYS` read without a fallback (F11).

### A6. Patch Verification ✅
- `engine/checks/patch_verification.py`, using the rules in ARCHITECTURE §4.1.
- DB: `PATCH_OBJECT_DIFFERS` (with a line diff), `PATCH_OBJECT_MISSING`, `PATCH_OBJECT_EXTRA`, `PATCH_WRONG_TARGET`.
- Code: `UNTESTED_CODE` (with the responsible commits), `MISSING_MODULE`, `PROD_CHANGE_REVERTED`.

**Done when:** every Patch Verification row in `EXPECTED.md` is produced for the flawed release and the flawed patch, and nothing from this check for the good ones. ✅
- `engine/checks/inputs.py`: `DbRelease` / `CodeRelease` / `Release`: T, P, R (and B) snapshots, applied statements and commit lists as plain data. Release sets (R ≠ P plus every object a statement targets, failed ones included) and statement locations.
- `engine/checks/patch_verification.py`: DIFFERS (normalized line diff, function header changes, "statement failed"), MISSING (through unresolved body references and edges), EXTRA, WRONG_TARGET (another schema, signature or name with the same definition), PROD_CHANGE_REVERTED for code and, with a baseline, for the DB; UNTESTED_CODE with the responsible commits; MISSING_MODULE with the left-out commit.
- Demo: flawed → exactly F1, F2, F3b, F4, F5, F7, F8, F9 with file:line locations; good → nothing.

### A7. Combined graph + Drift Detection ✅
- `engine/graph.py`: one graph over code, DB and config objects, with typed edges.
- `engine/checks/drift.py`, using the rules in ARCHITECTURE §4.3: `INTERSECTING_DRIFT` (with the path, possibly crossing layers), `PROD_ONLY_CHANGE` (code: commits in `test..prod`; DB: needs a baseline), `CONFIG_DRIFT`, `UNRELATED_DRIFT`.

**Done when:** every drift row in `EXPECTED.md` is reported with the right code and path, both with and without a DB baseline. ✅
- `engine/graph.py`: the union of T and R edges in every layer plus code → DB links; shortest one-direction path (release ⇒ drift or drift ⇒ release), `max_hops` default 2.
- `engine/checks/drift.py`: drift = R ≠ T minus what Patch Verification reported (subjects and their paths). PROD_ONLY_CHANGE (code: commits in T..P by patch-id; DB: P ≠ baseline), INTERSECTING_DRIFT, UNRELATED_DRIFT, CONFIG_DRIFT for keys read by release files (env_specific skipped; a key missing in prod is left to CONFIG_MISSING).
- Inputs: `CodeRelease` gains the T..P / P..T commits; `Release` gains `ConfigRelease` and the code → DB links of both sides.
- Demo: good → G1–G3 and G5–G9 with their paths (G3 becomes INTERSECTING_DRIFT without a baseline); flawed → F12, F14–F18 and the DB drift of F19.

### A8. Environment Consistency ✅
- `engine/checks/consistency.py`, using the rules in ARCHITECTURE §4.2.
- DB: `SYNTAX_ERROR`, `UNRESOLVED_DEPENDENCY`, `STATEMENT_FAILED`, `DESTRUCTIVE_CHANGE`, `SIGNATURE_CHANGE`, `DATA_CHANGE`.
- Cross-layer and code: `CODE_DB_MISMATCH`, `CONFIG_MISSING`, `DEPENDENCY_CHANGE`.

**Done when:** every consistency row in `EXPECTED.md` is detected, with no other consistency findings on the good release. ✅
- Failed shadow statements are classified by SQLSTATE: 42601 → SYNTAX_ERROR; undefined table/column/function/object/schema → UNRESOLVED_DEPENDENCY; anything else → STATEMENT_FAILED. Release routines whose bodies name missing objects are also UNRESOLVED_DEPENDENCY, unless PATCH_OBJECT_MISSING already covers them.
- DESTRUCTIVE_CHANGE: dropped objects/columns (not a table's own columns twice), narrowed column types (known widenings excluded), NOT NULL without a default on existing rows, TRUNCATE, UPDATE/DELETE without WHERE. Other data statements → DATA_CHANGE.
- SIGNATURE_CHANGE: a routine dropped or re-signed while DB bodies or code still call it.
- CODE_DB_MISMATCH with a "found as" hint; CONFIG_MISSING (BLOCKER without a fallback, MEDIUM with one); DEPENDENCY_CHANGE for npm packages added, removed or on a new major.
- Demo: good → G4 (DATA_CHANGE) and G10 (date-fns) only; flawed → F3a, F6, F10, F11, F13.

### A9. Scoring, report, CLI ✅
- `engine/scoring.py`: severity weights mapped to a 0–100 score and a level (`LOW`/`MEDIUM`/`HIGH`/`BLOCKER`). Each point is traceable to a finding.
- Report renderers: **JSON** (stable, versioned schema), **Markdown** (also used for the PR comment), and **JUnit XML** for CI. Findings grouped by layer and check, with paths and diffs.
- `deployrisk.yml` project config (ARCHITECTURE §6): environments, schemas, code root, ignore rules (with a required reason, for auditability), severity overrides.
- CLI (`typer`):
  ```
  deployrisk analyze --config deployrisk.yml \
      --release-ref release/142-flawed \
      --sql-patch demo/patches/flawed \
      --format md --out report.md --fail-on high
  deployrisk snapshot --env prod --out prod.json     # e.g. save a DB baseline after a deployment
  ```
- DSN passwords come from env vars or `~/.pgpass`, and are never printed.

**Done when:** the full end-to-end run on the demo, good and flawed, gives a report that matches `EXPECTED.md` exactly, and the exit code is correct for `--fail-on`. ✅
- `engine/scoring.py`: level = highest severity (INFO-only → LOW); score = sum of points (BLOCKER 40, HIGH 15, MEDIUM 5, LOW 2, INFO 0) held inside the level's band (LOW 0–24, MEDIUM 25–49, HIGH 50–79, BLOCKER 80–100). The JSON report lists each finding's points.
- `engine/analysis.py` runs the three checks in order, applies severity overrides and ignore rules; ignored findings stay in the report with their reason, but don't count.
- `project.py` reads `deployrisk.yml` with `${VAR}` / `${VAR:-default}`; `runner.py` builds the release from git, the databases, the shadow and the config files. The baseline can be a DSN or a JSON file from `deployrisk snapshot`.
- `report/`: Markdown (summary, one table per check, diffs and commits in `<details>`), JSON (schema v1 + scoring), JUnit (a failure per finding at or above `--fail-on`).
- `make demo` writes both demo reports. good → HIGH, 50/100, G1–G10; flawed → BLOCKER, 100/100, F1–F19 (22 findings). Exit codes 0/1/2.

### ✅ Milestone A: "Engine works"
- The demo E2E test (code + DB + config) is green in CI and coverage of `engine/` is ≥ 80%.
  - CI (`.github/workflows/ci.yml`) runs lint, types and every test against the docker-compose stack with `DEPLOYRISK_REQUIRE_DB=1`, so a database that is down fails the run instead of skipping the integration tests. Then `make coverage-engine` (fails under 80%; currently 99%) and `make demo`, whose reports are kept as a build artifact.
- Tag `v0.1.0` (the package version is 0.1.0).
- **Demo-able to pilot candidates from a laptop:** `make install up seed demo`.

---

## Phase B: Integration and service

### B1. GitHub Action + PR comment ✅
- `action.yml` (Docker or composite) that runs `deployrisk analyze` with the PR head as the release ref, plus the SQL patch folder if the PR changes one.
- Posts or updates a **single sticky PR comment** with the Markdown report, and sets a check run status (pass, warn or fail).
- An example workflow in `examples/github/`.

**Done when:** a PR on the demo app repo with the flawed release gets the comment and a failing check.
- ✅ `action.yml`: a composite action (setup-python, `pip install core`, `deployrisk github`). Inputs reach the script only through env vars (no `${{ }}` in `run:`), so a branch name can't inject shell.
- ✅ `deployrisk github`: release = the PR head; the SQL patch = the folder, `.zip` or `.sql` the PR changes under `patch-root` (two changed patches are an error); writes `report.md/.json/.xml`, the job summary, outputs (`level`, `score`, `verdict`, …) and `::error`/`::warning` annotations on repo files; exits 1 only on `fail`.
- ✅ The verdict: `fail` at `fail-on`, `warn` at `warn-on` (annotations and the comment), else `pass`. It needs only `pull-requests: write`, not the Checks API.
- ✅ One sticky comment, found again by a hidden marker and updated; shortened at a section boundary past 60,000 characters. A failing comment API call is a warning, never hides the result.
- ✅ Git resolves `env/test` as `origin/env/test` when only the remote branch exists (an Actions checkout).
- ✅ `examples/github/deployrisk.yml`; CI runs the action itself on the demo: flawed → `fail BLOCKER 100`, good → `warn HIGH 50`.
- ✅ The "done when" PR: the demo app is published as [vedatcinbatexe/loyalty-web](https://github.com/vedatcinbatexe/loyalty-web) (built by `demo/make_app_repo.sh`; its workflow starts the simulated databases from this repo). [PR #1](https://github.com/vedatcinbatexe/loyalty-web/pull/1) (flawed) gets a failing check, the BLOCKER 100/100 comment with 22 findings and 17 annotations; [PR #3](https://github.com/vedatcinbatexe/loyalty-web/pull/3) (good) passes with a HIGH 50/100 warning. Demo PRs must never be merged: `env/prod` has to stay the pre-release prod.

### B2. Test Impact ✅
- ✅ `connectors/coverage.py`: lcov parsing (merged across reports, paths matched to repo paths by suffix), changed lines (R vs P), and pgTAP files read statically with the function-body reference extractor.
- ✅ `engine/checks/test_impact.py`: `UNTESTED_CHANGE` MEDIUM (nothing ran, not in the report, or no DB test references the object) or LOW (partially run). Continuation lines of a multi-line statement take that statement's hits.
- ✅ `deployrisk.yml`: `tests.coverage`, `tests.db`, `modules` (path prefixes, DB schemas). `--coverage` on `analyze` and `github`, `coverage` input on the action.
- ✅ Report: a "Test coverage of the change" section (share of changed objects tested, counts per module); `test_impact` in the JSON report.
- ✅ Test files are no longer drift, and pgTAP files aren't mistaken for SQL patches.
- ⬜ Next.js route rules for modules, and Cobertura/JaCoCo for other languages: with those connectors.

**Done when:** ✅ the demo app has a Vitest suite and pgTAP tests (`demo/make_coverage.sh` runs the real suite at each release ref). Flagged: good → the expiring-points route, `CampaignBadge.tsx`, `loyalty.points_expiring` (HIGH 65/100, 13 findings, 67% of changes tested); flawed → the route, the reverted transactions route, `public.points_expiring`, `purge_expired_points` (BLOCKER 100/100, 26 findings, 43%). See demo/EXPECTED.md G11–G13, F20–F23.

### B3. App store (Postgres) ✅
- An SQLAlchemy + Alembic schema from ARCHITECTURE §8: project, environment, run, snapshot, snapshot_object, snapshot_edge, finding, report, approval, deployment_outcome.
- The CLI can optionally `--store <dsn>` to persist runs. That's the start of the history the ML phase needs.

**Done when:** ✅ migration `0001` goes up, down to base and up again, and the schema it builds equals the models (a test compares them). `deployrisk analyze --store` / `github --store` record every run, failed ones too, and `deployrisk store runs` lists the history. Snapshots keep hashes and metadata for every object, but text only for the objects a finding names; config values are never stored.

### B4. API + worker ✅
- FastAPI: CRUD for projects and environments (credentials referenced, not stored in plain text), `POST /runs`, `GET /runs/{id}`, `GET /runs/{id}/report`, `POST /runs/{id}/approval`, `POST /runs/{id}/outcome`.
- Worker on a Postgres-backed queue executes the runs (the `run` table itself, claimed with `FOR UPDATE SKIP LOCKED`; see the decision log).
- API-key auth for the MVP. SSO/LDAP comes after the MVP.
- OpenAPI docs and contract tests.
- `api/Dockerfile` (one image for api and worker), with `api` and `worker` services added to `docker-compose.yml`.

**Done when:** ✅ a run created through the API and executed by the worker produces a report JSON equal to `deployrisk analyze`'s for the same release (a test compares them), and an approval is stored with an audit entry. Verified in docker too: `make service`, then the demo project created over HTTP and analyzed by the containerized worker (good release: HIGH 65, 13 findings, 67% tested). The contract is `api/openapi.json`; a test keeps it current.

### ✅ Milestone B: "Service works"
Tag `v0.2.0`. GitHub flow and API usable together.

---

## Phase C: UI and packaging

### C1. Web UI (Next.js + TypeScript) ⬜
- Pages: projects → environments → run list → **report view** (findings grouped by layer, check and severity; side-by-side diffs; dependency paths across code, DB and config) → approve or reject with a comment.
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
- [ ] Patch Verification, Drift Detection and Environment Consistency working across **code (TS/JS via git), PostgreSQL and config**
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
- **More languages** for the import graph: Java, C#, Python.
- **More config sources:** Kubernetes ConfigMaps/Secrets, Vault (key names only).
- **Deployed-version discovery:** read the running commit from a `/version` endpoint or CI/CD deployment records.
- SSO/LDAP, RBAC, ISO 27001 readiness.
