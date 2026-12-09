-- pgTAP: run with `pg_prove -d <test db> db/tests/*.sql`
BEGIN;
SELECT plan(3);

SELECT has_function('loyalty', 'calc_points', ARRAY['bigint', 'numeric', 'text']);
SELECT is(loyalty.calc_points(1, 0, 'grocery'), 0, 'no points for a zero amount');
SELECT cmp_ok(loyalty.calc_points(1, 100, 'grocery'), '>', 0, 'points for a purchase');

SELECT * FROM finish();
ROLLBACK;
