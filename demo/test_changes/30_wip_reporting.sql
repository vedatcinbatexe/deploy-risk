-- WIP (RPT-310): an extra column for the BI team. Unrelated to RELEASE-142.
CREATE OR REPLACE VIEW reporting.v_daily_points AS
SELECT date_trunc('day', t.created_at)::date AS day,
       sum(t.points)                        AS points,
       count(*)                             AS txn_count
  FROM loyalty.txn t
 GROUP BY 1;
