# Demo: expected findings

This file is the **acceptance test** for Phase A and for Test Impact (B2). Running DeployRisk on each demo scenario (`make demo`) must produce exactly these findings: nothing missing, and nothing extra.
Finding codes and rules are defined in [ARCHITECTURE.md §4](../ARCHITECTURE.md).

## The story

The loyalty team is shipping **RELEASE-142 (campaign bonus cap)**. It touches both the **Next.js app** (`loyalty-web`) and the **database** (`loyalty` schema). A developer built it, it was deployed to TEST, and QA signed it off. Now it goes to PROD:
- the **code** as a release branch;
- the **database** as a hand-prepared SQL patch that a DBA runs.

Meanwhile:
- Two unreleased WIP features are also deployed on TEST: **LOY-977** (December tier promo, in both code and DB) and **RPT-310** (a report column, in both code and DB).
- An incident hotfix, **INC-5521**, was applied directly on PROD (in both code and DB) and never reached TEST.

### Environments

| | Code (`loyalty-web` git ref) | Database | Config |
|---|---|---|---|
| **test** | `env/test` = v1.4.0 + RELEASE-142 + LOY-977 + RPT-310 | `pg-test/app` = base + `test_changes/*` | `config/test.env` |
| **prod** | `env/prod` = v1.4.0 + INC-5521 hotfix | `pg-prod/app` = base + `prod_changes/*` | `config/prod.env` |
| **prod baseline** | (git has the history) | `pg-prod/app_baseline` = base | |

### Scenarios

| Scenario | Code release ref | SQL patch | Expected risk |
|---|---|---|---|
| **good** | `release/142`: cut from `env/prod`, both RELEASE-142 commits cherry-picked | `patches/good/` | **HIGH** (the release is right, but test results are affected by WIP drift) |
| **flawed** | `release/142-flawed`: cut from the old `v1.4.0` tag, only the second commit cherry-picked, then edited after QA | `patches/flawed/` | **BLOCKER** |

Build everything with `make up seed`. That loads the databases and builds the git repo into `demo/.generated/loyalty-web`.

### Tests (evidence for Test Impact)

The app has a Vitest suite and pgTAP tests. `make demo` passes each scenario's coverage, `demo/coverage/<scenario>.lcov`, written by `demo/make_coverage.sh` from a real `vitest run --coverage` at the release ref (re-run it after changing the demo app).

| Where | Test | Exercises |
|---|---|---|
| v1.4.0 | `src/lib/tier.test.ts` | `src/lib/tier.ts` |
| v1.4.0 | `db/tests/calc_points.sql` (pgTAP) | `loyalty.calc_points` |
| RELEASE-142 (cap UI) | `src/lib/campaign-cap.test.ts`, `src/lib/campaigns.test.ts` | `campaign-cap.ts`, `campaigns.ts` |
| RELEASE-142 (points) | `src/lib/points.test.ts` | `points.ts` (mocks `campaign-cap`, so it passes even where that file is missing) |
| RELEASE-142 (points) | `db/tests/campaign_bonus.sql` (pgTAP) | `loyalty.campaign_bonus`, `loyalty.v_active_campaigns` |

Nothing tests the expiring-points API route, `CampaignBadge.tsx`, `points_expiring` or `purge_expired_points`. Test files never count as drift: they don't ship.

## What RELEASE-142 contains

| Layer | Object | Change |
|---|---|---|
| code | `src/lib/campaign-cap.ts` | new (reads `CAMPAIGN_CAP_ENABLED`) |
| code | `src/lib/campaigns.ts` | selects `max_bonus_points` from `loyalty.v_active_campaigns` |
| code | `src/components/CampaignBadge.tsx` | shows the cap (imports `campaign-cap`) |
| code | `src/lib/points.ts` | shows the cap in the preview (imports `campaign-cap`) |
| code | `src/app/api/points/expiring/route.ts` | new; calls `loyalty.points_expiring`, reads `POINTS_EXPIRY_DAYS` |
| code | `package.json`, `package-lock.json` | adds `date-fns` |
| db | `loyalty.campaign.max_bonus_points` + `ck_campaign_max_bonus_pos` | new column and CHECK constraint |
| db | `loyalty.campaign_bonus(integer,numeric,integer)` | new function |
| db | `loyalty.calc_points(bigint,numeric,text)` | replaced; now calls `campaign_bonus` |
| db | `loyalty.v_active_campaigns` | replaced; new column `max_bonus_points` |
| db | `loyalty.points_expiring(timestamptz)` | new function |
| db | data | `UPDATE … SET max_bonus_points = 500 WHERE name = 'Summer Travel'` |

---

## Scenario `good`: `release/142` + `patches/good/`

The SQL patch is semantically identical to what's on test, but written in a different style: lowercase or uppercase keywords, different indentation, comments inside function bodies, a `$function$` dollar tag, and `create or replace` where test used `create`. **Normalization must absorb all of this.**

| # | Layer | Finding | Severity | Object | Evidence / path |
|---|---|---|---|---|---|
| G1 | db | `INTERSECTING_DRIFT` | HIGH | `loyalty.get_tier_multiplier(bigint)` | `loyalty.calc_points → loyalty.get_tier_multiplier` (test-only LOY-977) |
| G2 | db | `UNRELATED_DRIFT` | INFO | `reporting.v_daily_points` | test-only RPT-310 |
| G3 | db | `PROD_ONLY_CHANGE` | MEDIUM | `loyalty.post_transaction(bigint,numeric,text)` | prod ≠ baseline; `loyalty.post_transaction → loyalty.calc_points`. *Without a baseline: `INTERSECTING_DRIFT` HIGH instead, because the direction is unknown.* |
| G4 | db | `DATA_CHANGE` | INFO | `loyalty.campaign` | `06_data.sql:2`, qualified `UPDATE` |
| G5 | code | `INTERSECTING_DRIFT` | HIGH | `src/lib/tier.ts` | `src/lib/points.ts → src/lib/tier.ts`; test-only commit `LOY-977 (WIP)` |
| G6 | code | `PROD_ONLY_CHANGE` | MEDIUM | `src/app/api/transactions/route.ts` | commit `INC-5521` is in prod, not in test; `route.ts → loyalty.post_transaction → loyalty.calc_points` |
| G7 | code | `UNRELATED_DRIFT` | INFO | `src/lib/reports.ts` | test-only commit `RPT-310 (WIP)` |
| G8 | code | `UNRELATED_DRIFT` | INFO | `src/app/reports/page.tsx` | test-only commit `RPT-310 (WIP)` |
| G9 | config | `CONFIG_DRIFT` | MEDIUM | `POINTS_EXPIRY_DAYS` | read by `src/app/api/points/expiring/route.ts`; test ≠ prod (values not shown) |
| G10 | code | `DEPENDENCY_CHANGE` | MEDIUM | `npm:date-fns` | added, `4.1.0` |
| G11 | code | `UNTESTED_CHANGE` | MEDIUM | `src/app/api/points/expiring/route.ts` | 7 of 7 changed executable lines never ran |
| G12 | code | `UNTESTED_CHANGE` | MEDIUM | `src/components/CampaignBadge.tsx` | 3 of 3 changed executable lines never ran |
| G13 | db | `UNTESTED_CHANGE` | MEDIUM | `loyalty.points_expiring(timestamptz)` | no pgTAP test references it |

Risk **HIGH, 65/100**, 13 findings. Test coverage of the change: **67%** (campaigns 2/3, points 1/2, database 3/4).

Must **not** be reported:
- `PATCH_OBJECT_DIFFERS` for `loyalty.campaign_bonus` (its differences are only comments, case and indentation);
- `UNTESTED_CODE` for the cherry-picked commits (their patch-ids match the commits on test);
- `UNRELATED_DRIFT` for `reports.ts` caused by sharing `src/lib/db.ts` with release files (paths must keep one direction);
- `CONFIG_DRIFT` for `DATABASE_URL` (`env_specific`);
- anything for `CAMPAIGN_CAP_ENABLED` (identical in test and prod);
- `UNTESTED_CHANGE` for `campaigns.ts` (its changed lines are inside the SQL template of a statement that ran) or for the type-only change in its `Campaign` interface;
- drift for test files.

---

## Scenario `flawed`: `release/142-flawed` + `patches/flawed/`

| # | Layer | Finding | Severity | Object | Evidence / path |
|---|---|---|---|---|---|
| F1 | db | `PATCH_OBJECT_DIFFERS` | HIGH | `loyalty.calc_points(bigint,numeric,text)` | `02_calc_points.sql`: `ORDER BY c.bonus_multiplier DESC` missing (line diff) |
| F2 | db | `PATCH_OBJECT_MISSING` | BLOCKER | `loyalty.campaign_bonus(integer,numeric,integer)` | new in test, called by `loyalty.calc_points`, not in the patch (the `UNRESOLVED_DEPENDENCY` is folded in) |
| F3a | db | `UNRESOLVED_DEPENDENCY` | BLOCKER | `loyalty.v_active_campaigns` | `03_views.sql`: `column c.bonus_cap does not exist` |
| F3b | db | `PATCH_OBJECT_DIFFERS` | HIGH | `loyalty.v_active_campaigns` | the targeted view doesn't match the tested version (its statement failed) |
| F4 | db | `PATCH_WRONG_TARGET` | HIGH | `public.points_expiring(timestamptz)` | matches tested `loyalty.points_expiring` |
| F5 | db | `PATCH_OBJECT_EXTRA` | HIGH | `loyalty.purge_expired_points(timestamptz)` | `05_purge_expired_points.sql`: never on test |
| F6 | db | `DESTRUCTIVE_CHANGE` | HIGH | `loyalty.campaign` | `06_data.sql:2`: `UPDATE` without `WHERE` |
| F7 | code | `MISSING_MODULE` | BLOCKER | `src/lib/campaign-cap.ts` | imported by `src/lib/points.ts`; exists on test, but commit "show campaign bonus cap" wasn't cherry-picked |
| F8 | code | `UNTESTED_CODE` | HIGH | `src/app/api/points/expiring/route.ts` | commit "Expiring points: add grace period" isn't on test (patch-id) |
| F9 | code | `PROD_CHANGE_REVERTED` | HIGH | `src/app/api/transactions/route.ts` | release lacks prod-only commit `INC-5521`, because it was cut from `v1.4.0` |
| F10 | code→db | `CODE_DB_MISMATCH` | BLOCKER | `src/app/api/points/expiring/route.ts` | calls `loyalty.points_expiring`, which doesn't exist after the patch (F4 put it in `public`) |
| F11 | code→config | `CONFIG_MISSING` | BLOCKER | `POINTS_EXPIRY_GRACE_DAYS` | read without a fallback by `src/app/api/points/expiring/route.ts`; not defined in prod (or test) |
| F12 | config | `CONFIG_DRIFT` | MEDIUM | `POINTS_EXPIRY_DAYS` | as G9 |
| F13 | code | `DEPENDENCY_CHANGE` | MEDIUM | `npm:date-fns` | as G10 |
| F14 | code | `INTERSECTING_DRIFT` | HIGH | `src/lib/campaigns.ts` | `src/lib/campaigns.ts → loyalty.v_active_campaigns` (on test with RELEASE-142's first commit, which the release lacks) |
| F15 | code | `INTERSECTING_DRIFT` | HIGH | `src/components/CampaignBadge.tsx` | `CampaignBadge.tsx → src/lib/campaigns.ts → loyalty.v_active_campaigns` |
| F16 | code | `INTERSECTING_DRIFT` | HIGH | `src/lib/tier.ts` | as G5 |
| F17 | code | `UNRELATED_DRIFT` | INFO | `src/lib/reports.ts` | as G7 |
| F18 | code | `UNRELATED_DRIFT` | INFO | `src/app/reports/page.tsx` | as G8 |
| F19 | db | | | | G1, G2 and G3, as in `good` |
| F20 | code | `UNTESTED_CHANGE` | MEDIUM | `src/app/api/points/expiring/route.ts` | 8 of 8 changed executable lines never ran |
| F21 | code | `UNTESTED_CHANGE` | MEDIUM | `src/app/api/transactions/route.ts` | the 2 lines that differ from prod (the reverted hotfix) never ran |
| F22 | db | `UNTESTED_CHANGE` | MEDIUM | `public.points_expiring(timestamptz)` | no pgTAP test references it |
| F23 | db | `UNTESTED_CHANGE` | MEDIUM | `loyalty.purge_expired_points(timestamptz)` | no pgTAP test references it |

Risk **BLOCKER, 100/100**, 26 findings. Test coverage of the change: **43%** (points 1/3, database 2/4).

Must **not** be reported:
- anything for `01_campaign_cap_column.sql` (the column and constraint are correct);
- `UNTESTED_CODE` for the cherry-picked "cap in points preview" commit (its patch-id matches the commit on test);
- `CONFIG_MISSING` for `CAMPAIGN_CAP_ENABLED` (it's defined in prod; and `campaign-cap.ts` isn't in this release anyway);
- `PROD_ONLY_CHANGE` for `src/app/api/transactions/route.ts` (in this release it's `PROD_CHANGE_REVERTED`, F9);
- drift for `campaigns.test.ts` and `campaign-cap.test.ts`, which are on test but not in this release (test files don't ship).

---

## Verified so far (2026-12-09)

- **Database:** applying each SQL patch to a scratch copy of prod and comparing with test at catalog level:
  - **good:** all statements succeed. The differences are only `campaign_bonus` (formatting and comments in the body) and the G1–G3 drift objects.
  - **flawed:** `03_views.sql` fails with `column c.bonus_cap does not exist`. The differences are `calc_points`, `campaign_bonus` (missing), `points_expiring` (in `public` instead of `loyalty`), `purge_expired_points` (extra), `v_active_campaigns`, plus the drift objects.
- **Code:** `git diff --name-status` between the branches gives exactly the files above. `git log --cherry-pick --right-only env/test...release/142-flawed` lists only the "grace period" commit. `release/142-flawed..env/prod` lists only the INC-5521 hotfix.
- These facts are guarded by `core/tests/integration/test_demo_dataset.py` and `core/tests/test_demo_app_repo.py`; the findings above by `core/tests/integration/test_e2e_demo.py`.
