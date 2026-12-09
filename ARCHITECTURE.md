# DeployRisk — MVP Architecture

> Status: **v0.3**. The scope covers **application code + database + configuration** (see §12, Decision Log).

## 1. Goal of the MVP

The MVP follows the business plan's milestone (Sep 2027): "environment consistency check, patch verification and ready integrations, working end to end, with automated test coverage ≥ 80%."

Before a release is deployed to production, DeployRisk answers four questions:

| # | Question | Check |
|---|----------|-------|
| 1 | Is what we're shipping **exactly** what was tested? | **Patch Verification** |
| 2 | Will it work on **production** as it is today? | **Environment Consistency** |
| 3 | Does test have changes that prod lacks (or the reverse), and do they **overlap** this release? | **Drift Detection** |
| 4 | Which modules does the release touch, and are they **tested**? | **Test Impact** |

The output is a **report**: a list of findings with evidence, plus an overall risk level. The MVP score is **rule-based** and explainable. The ML score (ApacheJIT, SHAP) is **out of scope for the MVP**, but the data model stores everything it will need later (see §9).

### Non-goals for the MVP
- Running or applying the deployment. DeployRisk only reads, never writes to the target environments.
- The ML risk model, LLM explanations and multi-tenant SaaS billing.
- Deep analysis for every language and database. The MVP has deep support for **TypeScript/JavaScript (React/Next.js)** and **PostgreSQL**. Other languages get the language-agnostic checks (§3.0).

## 2. Inputs

### 2.1 What a release is
A **release** is what's about to go to prod. It has up to two parts, and at least one is required:

| Part | Form | Example |
|---|---|---|
| **Code** | a git ref: branch, tag, SHA, or a PR head | `release/142`, `v1.5.0`, `a1b2c3d` |
| **Database patch** | a folder or `.zip` of hand-prepared SQL scripts | `patches/release-142/` |

### 2.2 What an environment is
Each environment (test, prod, and optionally others like staging) is described by up to three sources:

| Source | MVP form | How we get it |
|---|---|---|
| **Deployed code** | a git ref that points at what's running: an env branch or tag (`env/prod`), or a SHA | Given in the config. Later: read from a `/version` endpoint or from CI/CD deployment records. |
| **Database** | a PostgreSQL DSN, used with a read-only role | live catalog read |
| **Configuration** | env files (`.env`), or JSON/YAML flattened to keys | a path per environment. Later: Kubernetes ConfigMaps/Secrets, Vault (key names only). |

### 2.3 All input types

| # | Input | MVP? | Used by |
|---|---|---|---|
| 1 | **Application code** (any language), via git | ✅ | all checks |
| 1a | ↳ **TypeScript/JavaScript import graph** (React, Next.js, Node) | ✅ | drift paths, missing modules, test impact |
| 1b | ↳ Import graphs for Java, C#, Python, … | later | same as 1a |
| 2 | **PostgreSQL** objects (tables, views, functions, triggers, …) | ✅ | all checks |
| 2a | ↳ Oracle, MSSQL | later | |
| 3 | **Configuration** (env vars, app settings) | ✅ | consistency, drift |
| 4 | **Dependencies** (`package.json` + lockfile; later `pom.xml`, `.csproj`, …) | ✅ | consistency, drift |
| 5 | **Test results and coverage** (lcov for JS/TS, JaCoCo, Cobertura, pgTAP) | Phase B | test impact |
| 6 | **Deployment history** (outcomes, rollbacks, incidents) | stored from Phase B | ML score later |

## 3. Core idea: everything is a Snapshot

Every source is turned into the same normalized structure, and every check is a comparison between snapshots.

```
Snapshot                                            # core/src/deployrisk/engine/model.py
  meta:    layer (code|db|config), source, environment, ref, captured_at
  objects: Map<ObjectKey, ObjectVersion>               # all in meta.layer
  edges:   Set<Edge(src → dst, kind)>                  # src is in this snapshot; dst may be anywhere
           kinds: imports, uses_package, calls, reads, writes, depends_on, reads_config

ObjectKey      = (kind, namespace, name)
                 e.g. (FILE,     -,       src/lib/points.ts)
                      (FUNCTION, loyalty, calc_points(bigint,numeric,text))
                      (COLUMN,   loyalty, campaign.max_bonus_points)
                      (CONFIG,   -,       CAMPAIGN_CAP_ENABLED)
                      (PACKAGE,  npm,     date-fns)
ObjectVersion  = { hash, text?, metadata }      # equal hash = same object; text only for diffs
```

The same finding codes work across layers. `INTERSECTING_DRIFT` means the same thing whether the path goes through TypeScript imports, SQL function calls, or **from code into the database**.

### 3.1 Code snapshots (git)
- A snapshot is the file tree at a ref (`git ls-tree` plus blob hashes). It's cheap, and identical files have identical hashes.
- **Edges** for TS/JS come from `import … from`, `export … from`, `require()` and `import()`, resolved with `tsconfig.json` `paths` (e.g. `@/lib/x`), `index.ts` files and extensions.
- **Code → DB edges:** SQL text in code (string or template literals) is scanned for `schema.object` references to known schemas, and `.rpc('name')` style calls are picked up too. This connects a Next.js API route to `loyalty.calc_points`.
- **Code → config edges:** `process.env.X` and `import.meta.env.X`.
- **Git gives direction for free:** `git rev-list test..release`, `prod..test` and so on tell which side has which commits. No baseline is needed for code.

### 3.2 Database snapshots and the shadow database
Parsing a hand-written SQL patch and comparing its text with what the catalog reports is fragile. For example, `pg_get_viewdef` rewrites `BETWEEN` into `>= AND <=`, adds aliases and casts, and reorders function header clauses. So DeployRisk **lets Postgres itself canonicalize the patch**:

1. Copy prod's **schema** (no data) into a disposable **shadow database** (`pg_dump --schema-only` with the read-only role, then restore into the shadow).
2. Apply the patch to the shadow, **one statement at a time, each in its own savepoint**. A failing statement becomes a finding, and the run continues.
3. Snapshot the shadow through the same catalog connector as test and prod.

Every comparison is now **catalog against catalog**, the same normal form on both sides. Function bodies (`prosrc`) are stored exactly as written, so they go through **normalization** (comments, whitespace, keyword case, dollar-quote tags). A light statement parser maps each shadow object back to the **file and line** in the patch, for evidence.

- The shadow is a separate Postgres server that DeployRisk owns: `pg-shadow` in the compose stack, shipped in the on-prem package. It is **never** the customer's test or prod. Its major version must match prod's.
- Every write DeployRisk does happens in the shadow. Customer environments are still only read.
- Data statements (`INSERT`/`UPDATE`/`DELETE`) run against an empty shadow. They're checked for syntax and object references, and classified, but never compared.
- **DB edges** come from `pg_depend` / `pg_rewrite` (views, FKs, triggers) plus references extracted from PL/pgSQL bodies, which `pg_depend` doesn't track.

**Baseline (DB only, optional).** `test ≠ prod` says that an object differs, but not which side changed. With a baseline (prod as of the last release), the direction is known: `prod ≠ baseline` means it changed on prod, e.g. a hotfix. The baseline can be a live DB or a saved snapshot. DeployRisk will save one after each successful deployment. Without one, DB drift is reported without a direction.

### 3.3 Config snapshots
- Key → **keyed digest** of the value (HMAC-SHA256 with a random key per analysis run). Values are never stored or shown, because they may be secrets. A plain hash of a short value like `true` or `180` could be reversed by guessing; a per-run key makes stored digests useless outside that run. A report says "`PAYMENT_TIMEOUT` differs between test and prod" without showing either value.
- `.env`, JSON and YAML are flattened to dotted keys.
- Keys that are expected to differ per environment (connection strings, hostnames) are listed under `config.env_specific` in `deployrisk.yml` and never reported as drift.

## 4. Checks (the deterministic engine)

Notation, per layer: **T** = what test runs, **P** = what prod runs, **R** = prod after the release. For code, R is the release ref. For the DB, R is the shadow (prod + SQL patch). For config, R = P (the MVP doesn't change config). The **release set** is the set of objects where R ≠ P, i.e. what the release actually changes, **plus every DB object a patch statement targets, even if the statement failed** (otherwise a failed `CREATE OR REPLACE VIEW` would hide the view from every check).

### 4.0 Language-agnostic baseline
Every repository, whatever its language, gets the file- and commit-level checks: release vs test, test vs prod, commits on each side. Import-graph features (paths, "missing" detection) need a supported language (TS/JS in the MVP). Without one, drift is still reported, but as unconnected (INFO) unless it touches the same file.

### 4.1 Patch Verification: is the release what was tested?

| Code | Severity | Layer | Rule |
|---|---|---|---|
| `PATCH_OBJECT_DIFFERS` | HIGH | db | an object in the release set exists in T, but R ≠ T (with a line diff) |
| `PATCH_OBJECT_MISSING` | BLOCKER | db | exists in T but not in P, isn't created by the patch, and a release object **references** it |
| `PATCH_OBJECT_EXTRA` | HIGH | db | the patch creates or changes an object with no counterpart in T |
| `PATCH_WRONG_TARGET` | HIGH | db | an EXTRA object that matches a T object under another schema, name or signature (replaces EXTRA) |
| `UNTESTED_CODE` | HIGH | code | a file in the release set where R ≠ T. Evidence: the commits in `T..R` that touch it, compared by **patch-id**, so a faithful cherry-pick counts as tested and only genuinely new commits are listed (e.g. pushed after QA sign-off) |
| `MISSING_MODULE` | BLOCKER | code | a release file imports a module that exists in T but not in R (e.g. a commit left out of a cherry-picked release) |
| `PROD_CHANGE_REVERTED` | HIGH | code, db | the release would **undo a change that exists only in prod**. Code: a release-set file touched by commits in `R..P` (e.g. the release branch was cut from an old tag and loses a hotfix). DB (needs a baseline): the patch replaces an object where P ≠ B. |

> Why "missing" requires a reference: an object that differs between T and P but isn't in the release could be a forgotten change **or** unreleased work-in-progress on test. Without a release manifest, the tool can't tell which. So unreferenced differences are reported as drift (§4.3), and only *referenced, non-existent* objects are definite `MISSING` findings.

### 4.2 Environment Consistency: will it run on prod?

| Code | Severity | Layer | Rule |
|---|---|---|---|
| `SYNTAX_ERROR` | BLOCKER | db | Postgres rejects a patch statement with a syntax error |
| `UNRESOLVED_DEPENDENCY` | BLOCKER | db | a statement fails because an object or column doesn't exist, or a PL/pgSQL body references something missing in R |
| `STATEMENT_FAILED` | BLOCKER | db | any other error while applying a statement |
| `DESTRUCTIVE_CHANGE` | HIGH | db | `DROP TABLE/COLUMN/FUNCTION/VIEW/INDEX`, `TRUNCATE`, type narrowing, `NOT NULL` without a default, `UPDATE`/`DELETE` without `WHERE` |
| `SIGNATURE_CHANGE` | HIGH | db, code→db | function arguments changed while callers (SQL or code) still use the old signature |
| `DATA_CHANGE` | INFO | db | a qualified data statement, listed for the reviewer |
| `CODE_DB_MISMATCH` | BLOCKER | code→db | code in R references a DB object that doesn't exist in the DB's R (e.g. the code calls `loyalty.points_expiring`, but the SQL patch created it in `public`) |
| `CONFIG_MISSING` | BLOCKER | code→config | code in R reads an env var, without a fallback, that prod's config doesn't define (MEDIUM when the code has a fallback, like `?? '365'`) |
| `DEPENDENCY_CHANGE` | MEDIUM | code | `package.json` / lockfile: packages added, removed, or with a major version change between P and R |

### 4.3 Drift Detection: will prod behave like test did?
- Drift is the set of objects where R ≠ T that weren't already reported by §4.1. In other words, what will still differ from test **after** the release.
- Walk the combined graph (code imports, SQL dependencies, code→DB and code→config edges) up to N hops (default 2) from release objects. A path must keep **one direction**: release ⇒ drift (the release depends on the drift object) or drift ⇒ release (the drift object depends on the release). Two objects that merely share a dependency (e.g. both import `lib/db.ts`) are **not** connected; otherwise every shared utility would connect everything.

| Code | Severity | Rule |
|---|---|---|
| `INTERSECTING_DRIFT` | HIGH | a drift object is connected to the release; the path is attached, e.g. `app/api/points/route.ts → lib/points.ts → lib/tier.ts` or `calc_points → get_tier_multiplier` |
| `PROD_ONLY_CHANGE` | MEDIUM | the drift exists because prod has a change test never had (code: commits in `T..P`; DB: needs a baseline), e.g. a hotfix. Reported whether or not it's connected; the path is attached when it is. |
| `CONFIG_DRIFT` | MEDIUM | a config key read by release code has different values in test and prod (value hashes only) |
| `UNRELATED_DRIFT` | INFO | drift not connected to the release |

### 4.4 Test Impact: did a test exercise the change? (Phase B)
Evidence, all optional (nothing is assessed for a side whose evidence wasn't given):
- **Code:** lcov line hits (Vitest, Jest, c8, istanbul) from the test run of the release. The lines the release adds or changes (R vs P, from the git blobs) are checked against them. Coverage tools record a multi-line statement on its first line, so an unrecorded changed line takes the hits of the nearest recorded line above it in the same paragraph; a changed line with none (a type, a comment) isn't executable. Report paths (absolute CI paths, or relative to the app) are matched to repo paths by suffix.
- **DB:** pgTAP files at the release ref. They are read statically with the function-body reference extractor: a test that calls or selects from an object covers it. Functions, procedures and views the patch changes are assessed.
- Test files (`*.test.*`, `*.spec.*`, `__tests__/`, `__mocks__/`) are not assessed, and are not drift (§4.3): they don't ship.

| Finding | Severity | When |
|---|---|---|
| `UNTESTED_CHANGE` | MEDIUM | none of a changed file's changed executable lines ran; a changed file isn't in the coverage report (no test loaded it); a changed DB routine or view is referenced by no DB test. Lowered to LOW when only some of a file's changed executable lines ran. |

The report adds a "Test coverage of the change" section: the share of changed objects a test exercised, and tested / partially / untested counts per **module** (`modules` in `deployrisk.yml`: repo path prefixes and DB schemas; the first match wins). JaCoCo and Cobertura (other languages) come with their connectors.

### 4.5 Rule-based risk level (MVP)
Each finding has a severity (`BLOCKER`, `HIGH`, `MEDIUM`, `LOW`, `INFO`). The report's overall level comes from weighted rules that are fully explainable. A 0–100 number is derived from the same rules so the UI and API shape stays the same when the ML model replaces it later.

## 5. Connectors (pluggable)

```
interface SnapshotSource {
  snapshot(spec) -> Snapshot
}
```

| Connector | MVP? | Notes |
|-----------|------|-------|
| **Git** | ✅ | A local clone. Uses the `git` CLI (no GPL libraries). The GitHub API comes with the integration. |
| **TS/JS import graph** | ✅ | `tree-sitter` + `tree-sitter-typescript` (MIT). Handles `.ts/.tsx/.js/.jsx/.mjs/.cjs`, `tsconfig` paths, and Next.js `app/` and `pages/` conventions. |
| **PostgreSQL catalog** | ✅ | Live, read-only. Tables, columns, constraints, indexes, views, matviews, functions, procedures, triggers, sequences, types. |
| **Shadow database** | ✅ | §3.2 |
| **SQL patch folder** | ✅ | Folder or zip. Lexical order or `manifest.txt`. Statement splitter, file and line mapping. |
| **Config files** | ✅ | `.env`, JSON, YAML |
| **npm dependencies** | ✅ | `package.json` + `package-lock.json` / `pnpm-lock.yaml` / `yarn.lock` |
| Coverage reports | Phase B | lcov, JaCoCo, Cobertura, pgTAP |
| Oracle catalog | later | `ALL_SOURCE`, `ALL_DEPENDENCIES`, `DBMS_METADATA` |
| Java / C# / Python import graphs | later | |

Database credentials are always **read-only**. Repositories are read through a local clone and never pushed to.

## 6. System Components

```
             ┌──────────────┐     ┌────────────────┐
  CI step ──▶│   CLI        │     │   Web UI       │◀── team lead / DBA
 (GH Action) │ deployrisk   │     │ reports,       │
             │ analyze ...  │     │ approvals      │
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
                    │ read-only                        writes only here
       ┌────────────┼──────────────┬──────────────┐        ▼
       ▼            ▼              ▼              ▼   ┌──────────┐
   Git repo      Test DB        Prod DB      Config   │ pg-shadow│
                                             files    └──────────┘
```

- **Engine (library):** the snapshot model, normalizers, graph and checks. It's pure and has no I/O beyond the connectors, so it's the most heavily tested part.
- **CLI:** runs the engine locally and prints or exports a report (JSON, Markdown, JUnit XML for CI). Exit code ≠ 0 when the risk is ≥ a threshold. This is the fastest route to a pilot.
- **API + worker:** stores runs and history, serves the UI, receives webhooks. One image, two commands (`deployrisk-api serve` / `worker`). The API only queues runs; the worker, on a host that can reach the customer's databases and repositories, executes them with the same `pipeline.analyze` as the CLI, so a stored report is exactly the CLI's. Paths in run requests and project settings (repo, SQL patch, coverage, config files) must be inside the worker's `DEPLOYRISK_WORKSPACE`. API keys (`Authorization: Bearer` or `X-API-Key`) are stored as SHA-256 digests; every change is attributed to the key's name in `audit_log`. Contract: `api/openapi.json`.
- **Web UI:** project and environment setup, a run list, the report view with diffs and dependency paths, and the approve/reject flow with an audit trail.
- **Integrations (MVP):** **GitHub only**: a GitHub Action that runs the CLI on a PR, plus a PR comment with the Markdown report. GitLab, Jenkins, Jira and SonarQube come after the MVP. The CLI is CI-agnostic.

### Project configuration (`deployrisk.yml`)
```yaml
project: loyalty
repo: .                                   # local git clone
code:
  language: typescript
  root: .                                 # where package.json / tsconfig.json live
database:
  schemas: [loyalty, reporting]
config:
  env_specific: [DATABASE_URL]          # expected to differ; never reported as drift
environments:
  test:
    git_ref: env/test
    db: ${DEPLOYRISK_TEST_DSN}
    config: config/test.env
  prod:
    git_ref: env/prod
    db: ${DEPLOYRISK_PROD_DSN}
    baseline_db: ${DEPLOYRISK_BASELINE_DSN}   # optional
    config: config/prod.env
shadow_db: ${DEPLOYRISK_SHADOW_DSN}     # or a mapping: dsn, pg_dump (command), dump_source
drift:
  max_hops: 2
ignore:                                   # suppressed findings stay in the report, with the reason
  - code: UNRELATED_DRIFT
    subject: "reporting.*"
    reason: reporting schema is owned by the BI team
severity:                                 # per-code overrides
  DATA_CHANGE: low
tests:                                    # Test Impact evidence (§4.4)
  coverage: [coverage/lcov.info]          # lcov globs, relative to this file (or --coverage)
  db: [db/tests/*.sql]                    # pgTAP globs over repo paths, read at the release ref
modules:                                  # how the report groups changed objects
  - name: points
    paths: [src/lib/points.ts, src/app/api/points]
  - name: database
    schemas: [loyalty]
```
```
deployrisk analyze --release-ref release/142 --sql-patch patches/release-142/ --fail-on high
```

## 7. Tech Stack

| Part | Choice | Why |
|------|--------|-----|
| Engine + CLI + worker | **Python 3.12** | the ML phase (ApacheJIT, SHAP) needs Python anyway, so it's one language for engine and ML |
| Git | the `git` CLI through `subprocess` | no extra dependency or licence questions; the same behaviour customers' tools have |
| TS/JS parsing | `tree-sitter` + `tree-sitter-typescript` (MIT) | a real parser, fast, no Node.js runtime needed in the image |
| DB driver | `psycopg` 3 | |
| SQL parsing | `sqlglot` (MIT), postgres dialect, with a tokenizer fallback | ⚠️ `pglast` would give the real Postgres parser, but it is **GPL-3**, which conflicts with the plan's MIT/Apache-only policy, so it's excluded |
| PL/pgSQL bodies | dollar-quote extraction, then tokenizer-based reference extraction | enough for dependency edges |
| API | **FastAPI** | same language as the engine; OpenAPI for free |
| Queue | the `run` table in the app store, claimed with `FOR UPDATE SKIP LOCKED` | no Redis or Kafka needed, which makes on-prem simpler |
| App store | **SQLAlchemy 2** + **Alembic** (MIT) | typed models; migrations run by `deployrisk store upgrade` |
| App DB | **PostgreSQL** | |
| UI | **Next.js + TypeScript** (later phase) | matches Vedat's experience |
| Packaging | Docker Compose (on-prem first), Helm later | banks need on-prem from day one |
| Tests | pytest against the compose databases | lets us reach the ≥ 80% coverage target with real DBs |

## 8. Data Model (app store)

`core/src/deployrisk/store/models.py`, migrated by Alembic (`core/src/deployrisk/store/migrations/`).

```
project(id, name, settings jsonb, created_at)
environment(id, project_id, name, kind[test|prod|other], git_ref, db_config_ref, baseline_db_ref, config_source_ref)
run(id, project_id, release_ref, sql_patch_ref, status[queued|running|succeeded|failed], request jsonb,
    error, triggered_by, created_at, started_at, finished_at)                 -- also the work queue
snapshot(id, run_id, environment_id, environment, layer, source, ref, captured_at)
snapshot_object(snapshot_id, kind, namespace, name, hash, normalized_text, metadata jsonb)
snapshot_edge(snapshot_id, from_key, to_key, kind)
finding(id, run_id, check, code, severity, layer, object_key, message, location, path, evidence jsonb,
        suppressed_reason)
report(run_id, risk_level, score, summary jsonb, document jsonb)          -- document = the report JSON
approval(id, run_id, decision[approved|rejected], user, comment, decided_at)
deployment_outcome(run_id, deployed_at, result[success|rollback|incident], notes, recorded_by, recorded_at)
                                                                           -- ML training labels for later
api_key(id, name, key_hash, created_at, revoked_at)
audit_log(id, at, actor, action, run_id, details jsonb)
```

`normalized_text` is kept only for objects a finding names (its subject or path); every other object keeps its hash and metadata. Config objects never keep text.

Secrets such as DB passwords are **never stored in the app DB**. An environment holds a reference (`env:NAME` or `file:/path`, Vault later) that the worker resolves when a run needs it; the API rejects anything else. Config **values** from customer environments are never stored; only hashes are.

## 9. Security & Compliance (MVP-level)
- Read-only access to target databases. **Only schema and source metadata** is read, never data rows.
- Git repositories are read-only (a local clone). Source code stays on the customer's server in on-prem installs.
- Config values are hashed and never displayed.
- Developer identity in commits is pseudonymized before it reaches any analytics or ML store (KVKK).
- No outbound network calls by default. The on-prem install must work fully offline.
- Every approval and rejection goes to an audit log.

## 10. Path to the ML phase (post-MVP)
- `deployment_outcome` gives the labels. `run`, `finding` and git diff stats give the features (JIT features in the style of Kamei et al.: lines added/deleted, files touched, entropy, developer experience, and so on). They're language-agnostic, which is why ApacheJIT applies.
- An offline training pipeline on ApacheJIT first (target AUC ≥ 0.75), then per-customer calibration.
- SHAP explanations get attached to the report in the same `finding`/`evidence` shape.

## 11. Repository Layout

A monorepo. **Each deployable component has its own directory and its own `Dockerfile`**, and a root `docker-compose.yml` brings everything up.

```
deployrisk/
  docker-compose.yml        # local stack: pg-test, pg-prod, pg-shadow, app-db, core (+ api, worker, web as they're built)
  .env.example              # compose overrides; copy to .env (git-ignored)
  docker/postgres/init/     # init scripts for pg-test / pg-prod (read-only role)
  core/                     # Python package `deployrisk`: engine, connectors, CLI     → Dockerfile
    src/deployrisk/{engine,connectors,cli}/
    tests/
  api/                      # FastAPI service + worker (depends on core)           → Dockerfile
    src/deployrisk_api/  openapi.json  tests/
  web/                      # Next.js UI                                           → Dockerfile
  demo/                     # demo: DB environments, SQL patches, Next.js app history, configs, EXPECTED.md
  docs/
```

### Docker conventions
- Images are multi-stage with a slim runtime stage, run as a non-root user, use pinned base image tags, and have a `HEALTHCHECK` for services.
- `api` and `worker` share one image with different commands. The core image includes `git` and `postgresql-client` (for `pg_dump`).
- Local ports: `app-db` 54320, `pg-test` 54321, `pg-prod` 54322, `pg-shadow` 54323, `api` 54380 (web gets its own when it's added).
- Customer environments are only ever accessed with the read-only role. In the local stack, `deployrisk_ro` has `pg_read_all_data` and `default_transaction_read_only = on`.

## 12. Decision Log

| Date | Decision |
|------|----------|
| 2026-12-09 | First database: **PostgreSQL**. Oracle comes later through the same connector interface. |
| 2026-12-09 | Language: **Python** for the engine, CLI, API and later the ML. |
| 2026-12-09 | Environment access: a **live read-only DB connection**. |
| 2026-12-09 | Build order: **engine + CLI first**; then the API, then the UI. |
| 2026-12-09 | UI: **Next.js + TypeScript**, later phase. |
| 2026-12-09 | Integrations in the MVP: **GitHub (Actions + PR comment)** only. |
| 2026-12-09 | Data: a generated **demo dataset**. |
| 2026-12-09 | `pglast` is excluded (GPL-3); use `sqlglot` (MIT). |
| 2026-12-09 | **Shadow database** (§3.2): the SQL patch is applied to a disposable copy of prod's schema, and every DB comparison is catalog against catalog. |
| 2026-12-09 | **Optional baseline** for the DB (§3.2) gives DB drift a direction. Git gives code drift a direction natively. |
| 2026-12-09 | `MISSING` findings only for objects or modules that the release **references** and that don't exist in prod. Other test-only differences are drift. |
| 2026-12-09 | Python env with `venv` + `pip` and a standard `pyproject.toml` (hatchling); `uv` is optional. |
| 2026-12-09 | **Scope widened: application code + database + configuration**, not SQL only. A release = a git ref (code) and/or a SQL patch folder. Environments = deployed git ref + DB + config files. |
| 2026-12-09 | First language with deep analysis: **TypeScript/JavaScript (React/Next.js)**, via `tree-sitter` (MIT). Other languages get the language-agnostic git checks until their import graph is added. |
| 2026-12-09 | Code↔DB and code↔config edges are first-class: a finding path can cross layers (Next.js route → SQL function). |
| 2026-12-09 | In the MVP, the deployed commit per environment is given as a git ref (e.g. `env/test`, `env/prod`). Reading it from a `/version` endpoint or CI/CD comes later. |
| 2026-12-09 | Graph paths must keep one direction; sharing a dependency doesn't connect two objects. |
| 2026-12-09 | New finding `PROD_CHANGE_REVERTED`: a release that would undo a prod-only change (e.g. a hotfix lost because the release branch was cut from an old tag). |
| 2026-12-09 | Code comparison between release and test uses git **patch-id**, so cherry-picked commits count as tested. |
| 2026-12-09 | Snapshots and reports serialize to **deterministic JSON** with a `schema_version`, so saved baselines are byte-stable and diffable. |
| 2026-12-09 | Config values are compared through a **per-run HMAC**, not a plain hash. |
| 2026-12-09 | Finding codes, their check and default severity live in one registry (`FINDING_SPECS`); a test keeps ARCHITECTURE §4 and `demo/EXPECTED.md` in sync with it. |
| 2026-12-09 | Function bodies are compared **token by token** after normalization (comments, whitespace, line breaks and keyword/identifier case removed; literals, capitalised quoted identifiers and numbers kept). Line breaks don't affect equality; diffs still point at original line numbers. Type aliases (`int`/`integer`) and number formats (`1.0`/`1.00`) are deliberately **not** normalized. |
| 2026-12-09 | Our own SQL tokenizer (`deployrisk.sql.tokenizer`) instead of a parser library: it's shared by normalization, the statement splitter and body reference extraction, and it never fails on odd input. |
| 2026-12-09 | Catalog object versions are built from Postgres's own canonical output (`pg_get_viewdef`, `pg_get_constraintdef`, `format_type` …), so differently written scripts that create the same schema give the same hashes. Column order is metadata, not part of the version. Extension-owned objects are skipped. |
| 2026-12-09 | `pg_depend` doesn't see inside function bodies, so DB edges from routines come from a token scan of the body (calls, reads, writes). Schema-qualified references that resolve to nothing are kept on the routine as `unresolved`: the evidence for PATCH_OBJECT_MISSING / UNRESOLVED_DEPENDENCY. Dynamic SQL (`EXECUTE '…'`) is not analyzed. |
| 2026-12-09 | The prod schema dump is replayed into the shadow by our own statement splitter, so no `psql` is needed (psql meta-commands like `\restrict` are skipped). `pg_dump` comes from the PostgreSQL apt repo in the core image (Debian's is too old). Its command is configurable, e.g. the one inside the `pg-shadow` container. |
| 2026-12-09 | Code snapshots: a file's version is its git blob id, so refs are compared without reading files. `import type` counts as an edge, since a changed type is a changed contract. Code→DB references are stored on the file and resolved against a DB snapshot when needed (`link_code_to_db`), because only the DB knows whether a name is a function or a view, and which overloads exist. |
| 2026-12-09 | A config read "has a fallback" when the code handles absence: `?? x`, `|| x`, or a comparison (`=== 'true'`). Only reads without one can be CONFIG_MISSING. Destructuring defaults (`const { X = 1 } = process.env`) and dynamic keys aren't recognized yet. |
| 2026-12-09 | Checks are pure functions over plain inputs (`engine/checks/inputs.py`: snapshots, applied statements, commit lists); they never call a database or git. The runner gathers the inputs. |
| 2026-12-09 | Statement targets map to catalog keys by name: an unqualified name means `public`, and a routine target matches every overload (argument types as written can't be compared to catalog types without a parser). |
| 2026-12-09 | UNTESTED_CODE needs a release commit that was never on test (by patch-id). A file where R ≠ T only because test has extra commits is drift (§4.3), not untested code. |
| 2026-12-09 | Consistency classifies a failed statement by SQLSTATE, not by message text: messages are localized, codes aren't. A type change counts as destructive unless it's a known widening (larger integer, longer or unbounded varchar, wider numeric, anything → text). |
| 2026-12-09 | The GitHub Action is a composite action that installs the CLI, not a Docker action: it runs on the customer's own (often self-hosted) runner, next to their databases, and needs no image registry. It uses only the standard library for the GitHub API and only `pull-requests: write`: pass/warn/fail is the job result plus annotations, not a Checks API run (which needs a GitHub App). |
| 2026-12-09 | The catalog always reads every non-system schema; `database.schemas` only tells which SQL strings in code are DB references. A patch can put objects in the wrong schema (`public.points_expiring`), and reading only the configured schemas would hide that. |
| 2026-12-09 | The risk level is the highest severity; the 0–100 score is the sum of per-finding points held inside that level's band. The score never contradicts the level, and every point is traceable to a finding. Ignored findings stay in the report with their reason but don't count. |
| 2026-12-09 | The drift graph is the union of T's and R's edges (code, DB, config) plus the code → DB links of both sides: a dependency that exists on either side can carry the risk. Objects already reported by Patch Verification, and the objects on those findings' paths, aren't drift again. |
| 2026-12-09 | Test Impact reads pgTAP tests statically (which objects they reference) instead of running them: no test database or pg_prove is needed, and the answer is about the tests that ship with the release. Coverage reports are produced by the customer's own test run and passed in; a configured report that's missing is an error, never "nothing is tested". Test files are excluded from drift and from SQL patch auto-detection. |
| 2026-12-09 | In the shadow, `BEGIN`/`COMMIT` and psql meta-commands in a patch are skipped (DeployRisk owns the transaction), and `CREATE/DROP INDEX CONCURRENTLY` is applied without `CONCURRENTLY` (same result on an empty shadow); both are recorded on the statement. |
| 2026-12-09 | The worker's queue is the `run` table (`FOR UPDATE SKIP LOCKED`) instead of `procrastinate`: one less dependency, the queue state *is* the run status the API shows, and nothing but the app store's Postgres is needed. |
| 2026-12-09 | The app store keeps **hashes and metadata for every snapshot object, but text only for objects a finding names**, and never config values. History stays small and the evidence behind every finding stays reviewable. The full report is stored as its JSON, so every format renders from the store exactly as from the CLI. |
| 2026-12-09 | Credentials are **references** (`env:NAME`, `file:/path`) resolved by the worker; the API never receives or returns a DSN. Paths in project settings and run requests are confined to the worker's workspace. API keys are stored as SHA-256 digests and shown once. |
| 2026-12-09 | The CLI and the worker share `deployrisk.pipeline.analyze`; a project created through the API is parsed by the same `parse_project` as `deployrisk.yml`. A test asserts that a run through the API produces the CLI's report. |
