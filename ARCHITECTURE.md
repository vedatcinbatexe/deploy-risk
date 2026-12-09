# DeployRisk — MVP Architecture

> Status: **v0.2**. Core decisions are agreed (see §12, Decision Log).

## 1. Goal of the MVP

The MVP follows the business plan's milestone (Sep 2027): "environment consistency check, patch verification and ready integrations, working end to end, with automated test coverage ≥ 80%."

Before a patch is deployed to production, DeployRisk answers four questions:

| # | Question | Check |
|---|----------|-------|
| 1 | Is the patch **exactly** what was tested? | **Patch Verification** |
| 2 | Will the patch work on **production** as it is today? | **Environment Consistency** |
| 3 | Does test have changes that prod lacks, and do they **overlap** this patch? | **Drift Detection** |
| 4 | Which modules does the patch touch, and are they **tested**? | **Test Impact** |

The output is a **report**: a list of findings with evidence, plus an overall risk level. The MVP score is **rule-based** and explainable. The ML score (ApacheJIT, SHAP) is **out of scope for the MVP**, but the data model stores everything it will need later (see §9).

### Non-goals for the MVP
- Running or applying the deployment. DeployRisk only reads, never writes to the target environments.
- The ML risk model, LLM explanations and multi-tenant SaaS billing.
- Support for every database. We start with one (see §4).

## 2. Core idea: everything is a Snapshot

Every source (a git ref, a live database schema, a folder of DDL exports, a patch script) is turned into the same normalized structure. Every check is then just a comparison between snapshots.

```
Snapshot
  id, source (git|db|files|patch), environment (test|prod|patch|...), captured_at
  objects: Map<ObjectKey, ObjectVersion>

ObjectKey      = (kind, schema, name)        e.g. (FUNCTION, loyalty, calc_points(integer))
                                                  (FILE, -, src/main/.../PointsService.java)
                                                  (CONFIG, app, payment.timeout.ms)
ObjectVersion  = { raw_text, normalized_text, hash(normalized), dependencies[], metadata }
```

**Normalization** makes the comparison meaningful rather than noisy. For SQL it means: lowercase keywords and unquoted identifiers (Postgres folds to lowercase), collapse whitespace, optionally strip comments, and canonicalize what `pg_get_functiondef` / `pg_get_viewdef` emit versus what a human writes (`CREATE OR REPLACE`, default `public` schema, `LANGUAGE`/volatility clause order, owner and grant noise). Function identity includes the argument types, since Postgres allows overloads. For code files, comparison is line-based after normalizing whitespace and line endings. Rules are configurable per project.

## 3. Checks (the deterministic engine)

### 3.1 Patch Verification: `patch` vs `tested`
- Parse the patch (SQL scripts and/or changed files) into object-level changes.
- For each object in the patch, compare `normalized_text` against the same object in the **tested snapshot**.
- Findings:
  - `PATCH_OBJECT_DIFFERS`: content differs from the tested version, with a line diff attached.
  - `PATCH_OBJECT_MISSING`: changed in test (relative to prod) but not in the patch, so it was probably forgotten.
  - `PATCH_OBJECT_EXTRA`: in the patch but never changed or tested in test.
  - `PATCH_WRONG_TARGET`: right content but the wrong schema, object name or function signature.

### 3.2 Environment Consistency: `patch` applied on `prod`
- Simulate `prod + patch`, purely in memory.
- Findings:
  - `UNRESOLVED_DEPENDENCY`: the patch references an object, column or package that does not exist in prod after the patch.
  - `SYNTAX_ERROR`: the script does not parse.
  - `CONFIG_MISMATCH`: config keys the patch relies on are missing or different in prod.
  - `DESTRUCTIVE_CHANGE`: DROP, TRUNCATE, column type narrowing and similar.

### 3.3 Drift Detection: `test` vs `prod`, intersected with the patch
- `drift = objects where test ≠ prod`, after excluding the patch's own changes.
- Build the dependency graph and flag drift objects that the patch's objects **depend on or are depended on by**.
- Finding: `INTERSECTING_DRIFT`: "PKG_A is in the patch and calls PKG_B; PKG_B differs between test and prod, so test behaviour may not reproduce in prod."
- Drift that doesn't touch the patch is reported as low-severity info.

### 3.4 Test Impact
- Map the changed objects to their modules (for example by package, service or path prefix rules).
- Ingest coverage reports (JaCoCo, Cobertura or lcov XML, and pgTAP results for DB code), when available.
- Finding: `UNTESTED_CHANGE`: changed lines or objects with no coverage.

### 3.5 Rule-based risk level (MVP)
Each finding has a severity (`BLOCKER`, `HIGH`, `MEDIUM`, `LOW`, `INFO`). The report's overall level comes from weighted rules that are fully explainable. A 0–100 number is derived from the same rules so the UI and API shape stays the same when the ML model replaces it later.

## 4. Source Connectors (pluggable)

```
interface SourceConnector {
  snapshot(spec) -> Snapshot
}
```

| Connector | MVP? | Notes |
|-----------|------|-------|
| **Git** (a ref, or a diff of two refs) | ✅ | local clone, or the GitHub/GitLab API |
| **Patch files** (a folder or zip of `.sql` scripts) | ✅ | **Decided: the primary patch input.** Scripts are hand-prepared and executed by a DBA. Optional ordering manifest; otherwise lexical order. |
| **PostgreSQL catalog** (live, read-only) | ✅ | **Decided: PostgreSQL first.** Primary way to see the environments. Reads `pg_catalog` / `information_schema`: tables, columns, constraints, indexes, views (`pg_get_viewdef`), functions/procedures (`pg_get_functiondef`), triggers, sequences, types. Dependencies come from `pg_depend` / `pg_rewrite` for views, **and from parsing function bodies**, because PL/pgSQL bodies are not tracked in `pg_depend`. |
| Oracle catalog | later | `ALL_SOURCE`, `ALL_DEPENDENCIES`, `DBMS_METADATA` |
| **DDL export folder** | ✅ | an offline alternative for when we can't connect to prod |
| **Config** (properties, YAML, env files) | ✅ | key-level diff |

Database credentials are always **read-only**. This must be documented and enforced in the setup docs.

## 5. System Components

```
             ┌──────────────┐     ┌────────────────┐
  CI step ──▶│   CLI        │     │   Web UI       │◀── team lead / DBA
 (Jenkins,   │ deployrisk   │     │ reports,       │
  GH Action) │ analyze ...  │     │ approvals      │
             └──────┬───────┘     └───────┬────────┘
                    │  (local mode)        │ REST
                    ▼                      ▼
             ┌─────────────────────────────────────┐
             │            API service              │
             │  projects · environments · runs ·   │
             │  reports · approvals · webhooks     │
             └──────┬───────────────────┬──────────┘
                    │ job queue          │
                    ▼                    ▼
             ┌──────────────┐     ┌──────────────┐
             │ Analysis     │     │ PostgreSQL   │  metadata, snapshots,
             │ worker       │────▶│ (app store)  │  findings, run history
             │ (engine)     │     └──────────────┘
             └──────┬───────┘
                    │ read-only
       ┌────────────┼──────────────┐
       ▼            ▼              ▼
     Git         Test DB        Prod DB / DDL export
```

- **Engine (library):** the snapshot model, normalizers, parsers and checks. It's pure and has no I/O beyond the connectors, so it's the most heavily tested part.
- **CLI:** runs the engine locally and prints or exports a report (JSON, Markdown, JUnit XML for CI). Exit code ≠ 0 when the risk is ≥ a threshold. This is the fastest route to a pilot.
- **API + worker:** stores runs and history, serves the UI, receives webhooks.
- **Web UI:** project and environment setup, a run list, the report view with diffs, and the approve/reject flow with an audit trail.
- **Integrations (MVP):** **GitHub only**: a GitHub Action that runs the CLI, plus a PR comment with the Markdown report. GitLab, Jenkins, Jira and SonarQube come after the MVP. The CLI is CI-agnostic, so Jenkins and GitLab can already call it manually.

## 6. Tech Stack

| Part | Choice | Why |
|------|--------|-----|
| Engine + CLI + worker | **Python 3.12** (decided) | the ML phase (ApacheJIT, SHAP) needs Python anyway, so it's one language for engine and ML |
| DB driver | `psycopg` 3 | |
| SQL parsing | `sqlglot` (MIT), postgres dialect, with a tokenizer fallback for statements it can't parse | ⚠️ `pglast` would give the real Postgres parser, but it is **GPL-3**, which conflicts with the plan's MIT/Apache-only policy, so it's excluded |
| PL/pgSQL bodies | dollar-quote extraction, then tokenizer-based reference extraction (identifiers followed by `(`, `FROM`/`JOIN`/`INTO`/`UPDATE` targets) | enough for dependency edges; full PL/pgSQL parsing isn't needed for the MVP |
| API | **FastAPI** | same language as the engine; OpenAPI for free |
| Queue | Postgres-backed jobs (e.g. `procrastinate`) | no Redis or Kafka needed, which makes on-prem simpler |
| App DB | **PostgreSQL** | |
| UI | **Next.js + TypeScript** (decided, **later phase**) | matches Vedat's experience; built after the engine, CLI and API are solid |
| Packaging | Docker Compose (on-prem first), Helm later | banks need on-prem from day one |
| Tests | pytest + Testcontainers (Postgres image) | lets us reach the ≥ 80% coverage target with real DBs |


## 7. Data Model (app store, first cut)

```
project(id, name, settings)
environment(id, project_id, name, kind[test|prod|other], connector_type, connector_config_ref)
run(id, project_id, patch_ref, tested_env_id, prod_env_id, status, started_at, finished_at, triggered_by)
snapshot(id, run_id, environment_id, source, captured_at)
snapshot_object(snapshot_id, kind, schema, name, hash, normalized_text, raw_text, deps jsonb)
finding(id, run_id, check, code, severity, object_key, message, evidence jsonb)
report(run_id, risk_level, score, summary)
approval(id, run_id, decision, user, comment, decided_at)
deployment_outcome(run_id, deployed_at, result[success|rollback|incident], notes)   -- ML training labels for later
```

Secrets such as DB passwords are **never stored in the app DB in plain text**. They come from environment variables or a secret file, or Vault later.

## 8. Security & Compliance (MVP-level)
- Read-only access to the target systems. No data rows are read, **only schema and source metadata**.
- Developer identity in commits is pseudonymized before it reaches any analytics or ML store (KVKK).
- No outbound network calls by default. The on-prem install must work fully offline.
- Every approval and rejection goes to an audit log.

## 9. Path to the ML phase (post-MVP)
- `deployment_outcome` gives the labels. `run`, `finding` and git diff stats give the features (JIT features in the style of Kamei et al.: lines added/deleted, files touched, entropy, developer experience, and so on).
- An offline training pipeline on ApacheJIT first (target AUC ≥ 0.75), then per-customer calibration.
- SHAP explanations get attached to the report in the same `finding`/`evidence` shape.

## 10. Repository Layout

A monorepo. **Each deployable component has its own directory and its own `Dockerfile`**, and a root `docker-compose.yml` brings everything up.

```
deployrisk/
  docker-compose.yml        # local stack: pg-test, pg-prod, app-db (+ core, api, worker, web as they're built)
  .env.example              # compose overrides; copy to .env (git-ignored)
  docker/postgres/init/     # init scripts for pg-test / pg-prod (read-only role)
  core/                     # Python package `deployrisk`: engine, connectors, CLI     → Dockerfile
    src/deployrisk/{engine,connectors,cli}/
    tests/
  api/                      # FastAPI service + worker (depends on core)           → Dockerfile
  web/                      # Next.js UI                                           → Dockerfile
  demo/                     # demo dataset: base schema, env-specific changes, patches, EXPECTED.md
  docs/
```

### Docker conventions
- Images are multi-stage with a slim runtime stage, run as a non-root user, use pinned base image tags, and have a `HEALTHCHECK` for services.
- `api` and `worker` share one image with different commands.
- Local ports: `app-db` 54320, `pg-test` 54321, `pg-prod` 54322 (api and web get theirs when they're added).
- Customer environments are only ever accessed with the read-only role. In the local stack, `deployrisk_ro` has `pg_read_all_data` and `default_transaction_read_only = on`.

## 11. MVP build order

> The detailed, step-by-step plan with acceptance criteria is in [ROADMAP.md](ROADMAP.md). This section is the summary.

**Phase A: Engine + CLI (current focus)**
1. Project skeleton: a Python package, pytest, ruff, and a Docker Compose file with **Postgres instances for test, prod and the app store**.
2. **Demo dataset:** a synthetic loyalty/payments schema seeded into test and prod with deliberate drift, plus a flawed SQL patch folder. It doubles as the test fixtures.
3. Snapshot model and Postgres normalization.
4. Postgres catalog connector (live, read-only) and the patch-folder connector.
5. **Patch Verification**.
6. **Drift Detection** with the dependency graph.
7. **Environment Consistency** (dependency resolution, destructive-change rules).
8. Rule-based scoring, and the CLI `deployrisk analyze` with JSON and Markdown output and exit codes.

**Phase B: Integration and service**
9. GitHub Action and PR comment.
10. Test Impact (coverage ingestion).
11. API, worker and app store.

**Phase C: UI and packaging**
12. Next.js UI with the report view and approvals.
13. Docker Compose on-prem package and docs.

## 12. Decision Log

| Date | Decision |
|------|----------|
| 2026-12-09 | First database: **PostgreSQL**. Oracle comes later through the same connector interface. |
| 2026-12-09 | Language: **Python** for the engine, CLI, API and later the ML. |
| 2026-12-09 | Patch input: a **folder or zip of SQL scripts**. |
| 2026-12-09 | Environment access: a **live read-only DB connection**. |
| 2026-12-09 | Build order: **engine + CLI first**; then the API, then the UI. |
| 2026-12-09 | UI: **Next.js + TypeScript**, later phase. |
| 2026-12-09 | Integrations in the MVP: **GitHub (Actions + PR comment)** only. |
| 2026-12-09 | Data: a generated **demo dataset** (test DB, prod DB, flawed patch). |
| 2026-12-09 | `pglast` is excluded (GPL-3); use `sqlglot` (MIT). |
