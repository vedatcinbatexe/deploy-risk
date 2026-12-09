# Demo dataset: expected findings

This file is the **acceptance test** for Phase A. Running DeployRisk on each demo patch must produce exactly these findings: nothing missing, and nothing extra.
Finding codes and checks are defined in [ARCHITECTURE.md §3](../ARCHITECTURE.md).

## The story

The loyalty team is shipping **RELEASE-142 (campaign bonus cap)**. A developer built and ran it on TEST and QA approved it. Now a hand-prepared SQL patch goes to the DBA for PROD.

| Environment | Contents |
|---|---|
| `pg-test/app` | base + RELEASE-142 (`test_changes/10_…`) + unreleased WIP `LOY-977` (`20_…`) + unreleased WIP `RPT-310` (`30_…`) |
| `pg-prod/app` | base + hotfix `INC-5521` applied directly in prod (`prod_changes/10_…`) |
| `pg-prod/app_baseline` | base only: prod as of the last release |

RELEASE-142 consists of:

| Object | Change |
|---|---|
| `loyalty.campaign.max_bonus_points` | new column |
| `loyalty.campaign.ck_campaign_max_bonus_pos` | new CHECK constraint |
| `loyalty.campaign_bonus(integer,numeric,integer)` | new function |
| `loyalty.calc_points(bigint,numeric,text)` | replaced; now calls `campaign_bonus` |
| `loyalty.v_active_campaigns` | replaced; new column `max_bonus_points` |
| `loyalty.points_expiring(timestamptz)` | new function |
| data | `UPDATE … SET max_bonus_points = 500 WHERE name = 'Summer Travel'` |

## Drift present for every patch

| # | Object | What happened | Expected finding |
|---|---|---|---|
| D1 | `loyalty.get_tier_multiplier(bigint)` | Test-only WIP (LOY-977). `calc_points`, which is in the patch, calls it, so QA tested the release with behaviour that prod won't have. | `INTERSECTING_DRIFT` **HIGH**, path `calc_points → get_tier_multiplier` |
| D2 | `reporting.v_daily_points` | Test-only WIP (RPT-310), not connected to the patch | `UNRELATED_DRIFT` **INFO** |
| D3 | `loyalty.post_transaction(bigint,numeric,text)` | Prod-only hotfix (INC-5521). It calls `calc_points`, which is in the patch, and test never had the hotfix. | With a baseline: `PROD_ONLY_CHANGE` **MEDIUM**, path `post_transaction → calc_points`. Without a baseline: `INTERSECTING_DRIFT` **HIGH**, because direction is unknown. |

## `patches/good/`: a correct patch, written differently

It's semantically identical to RELEASE-142, but in a different style: lowercase or uppercase keywords, different indentation, comments inside function bodies, a `$function$` dollar tag, and `create or replace` where test used `create`. **Normalization must absorb all of this.**

| # | Expected finding |
|---|---|
| G1 | D1, D2, D3 above |
| G2 | `DATA_CHANGE` **INFO**: `06_data.sql:2` updates `loyalty.campaign` (qualified with `WHERE`) |
| — | **Nothing else.** Specifically, there is no `PATCH_OBJECT_DIFFERS` for `campaign_bonus`, whose differences are only comments, case and indentation. |

Expected risk level: **HIGH** (because of D1). The patch itself is correct, but test results aren't a reliable predictor of prod behaviour until LOY-977 is either released or reverted on test.

## `patches/flawed/`: what goes wrong in real life

| # | File | Mistake | Expected finding |
|---|---|---|---|
| F1 | `02_calc_points.sql` | Body differs from the tested version: `ORDER BY c.bonus_multiplier DESC` is missing, so an arbitrary campaign is picked | `PATCH_OBJECT_DIFFERS` **HIGH**, with a line diff |
| F2 | (none) | `loyalty.campaign_bonus` is not in the patch, but it's new in test and `calc_points` calls it | `PATCH_OBJECT_MISSING` **BLOCKER**. Folded into it: the `UNRESOLVED_DEPENDENCY` for the call is not reported separately. |
| F3 | `03_views.sql` | References `c.bonus_cap`, an early-draft column name that doesn't exist | `UNRESOLVED_DEPENDENCY` **BLOCKER** (the statement fails: `column c.bonus_cap does not exist`), plus `PATCH_OBJECT_DIFFERS` for `loyalty.v_active_campaigns` |
| F4 | `04_points_expiring.sql` | Created without a schema, so it lands in `public` instead of `loyalty` | `PATCH_WRONG_TARGET` **HIGH**: `public.points_expiring` matches the tested `loyalty.points_expiring` |
| F5 | `05_purge_expired_points.sql` | A new procedure that was never on test | `PATCH_OBJECT_EXTRA` **HIGH** |
| F6 | `06_data.sql` | `UPDATE loyalty.campaign SET …` without `WHERE` | `DESTRUCTIVE_CHANGE` **HIGH** (an unqualified UPDATE) |
| — | — | Plus D1, D2, D3 | as above |

Unchanged and correct in the flawed patch, so they must **not** produce findings: the column and constraint in `01_campaign_cap_column.sql`.

Expected risk level: **BLOCKER**.

## Verified behaviour (2026-12-09)

When the patches are applied to a scratch copy of prod (`base + prod_changes`) and compared with test at catalog level:
- **good:** all statements succeed. The differences are only `campaign_bonus` (formatting and comments in the body) and the D1, D2 and D3 drift objects.
- **flawed:** `03_views.sql` fails with `column c.bonus_cap does not exist`. The differences are `calc_points`, `campaign_bonus` (missing), `points_expiring` (in `public` instead of `loyalty`), `purge_expired_points` (extra), `v_active_campaigns`, plus D1, D2 and D3.
