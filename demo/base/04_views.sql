CREATE VIEW loyalty.v_member_summary AS
SELECT m.id,
       m.email,
       m.tier_code,
       a.balance,
       (SELECT count(*) FROM loyalty.txn x WHERE x.account_id = a.id) AS txn_count
  FROM loyalty.member m
  JOIN loyalty.account a ON a.member_id = m.id;

CREATE VIEW loyalty.v_active_campaigns AS
SELECT c.id,
       c.name,
       c.merchant_category,
       c.bonus_multiplier,
       c.ends_at
  FROM loyalty.campaign c
 WHERE now() BETWEEN c.starts_at AND c.ends_at;

CREATE VIEW reporting.v_daily_points AS
SELECT date_trunc('day', t.created_at)::date AS day,
       sum(t.points)                        AS points
  FROM loyalty.txn t
 GROUP BY 1;
