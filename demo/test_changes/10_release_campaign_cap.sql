-- RELEASE-142: campaign bonus cap.
-- This is what the developer ran on TEST and what QA signed off.
-- It should go to prod. The patches in ../patches/ are the hand-prepared
-- versions of this change.

ALTER TABLE loyalty.campaign ADD COLUMN max_bonus_points integer;
ALTER TABLE loyalty.campaign
    ADD CONSTRAINT ck_campaign_max_bonus_pos CHECK (max_bonus_points IS NULL OR max_bonus_points > 0);

CREATE FUNCTION loyalty.campaign_bonus(p_base_points integer, p_multiplier numeric, p_cap integer)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    v_bonus integer;
BEGIN
    v_bonus := floor(p_base_points * (p_multiplier - 1))::integer;
    IF p_cap IS NOT NULL THEN
        v_bonus := least(v_bonus, p_cap);
    END IF;
    RETURN greatest(v_bonus, 0);
END;
$$;

CREATE OR REPLACE FUNCTION loyalty.calc_points(p_member_id bigint, p_amount numeric, p_category text)
RETURNS integer
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_rate  numeric;
    v_base  integer;
    v_mult  numeric;
    v_cap   integer;
BEGIN
    SELECT base_rate INTO v_rate
      FROM loyalty.point_rule
     WHERE merchant_category = p_category;

    IF v_rate IS NULL THEN
        v_rate := 0.0100;
    END IF;

    v_base := floor(p_amount * v_rate * loyalty.get_tier_multiplier(p_member_id))::integer;

    SELECT c.bonus_multiplier, c.max_bonus_points INTO v_mult, v_cap
      FROM loyalty.campaign c
     WHERE (c.merchant_category IS NULL OR c.merchant_category = p_category)
       AND now() BETWEEN c.starts_at AND c.ends_at
     ORDER BY c.bonus_multiplier DESC
     LIMIT 1;

    RETURN v_base + loyalty.campaign_bonus(v_base, coalesce(v_mult, 1.00), v_cap);
END;
$$;

CREATE OR REPLACE VIEW loyalty.v_active_campaigns AS
SELECT c.id,
       c.name,
       c.merchant_category,
       c.bonus_multiplier,
       c.ends_at,
       c.max_bonus_points
  FROM loyalty.campaign c
 WHERE now() BETWEEN c.starts_at AND c.ends_at;

CREATE FUNCTION loyalty.points_expiring(p_before timestamptz)
RETURNS bigint
LANGUAGE sql
STABLE
AS $$
    SELECT coalesce(sum(t.points), 0)
      FROM loyalty.txn t
     WHERE t.created_at < p_before;
$$;

UPDATE loyalty.campaign SET max_bonus_points = 500 WHERE name = 'Summer Travel';
