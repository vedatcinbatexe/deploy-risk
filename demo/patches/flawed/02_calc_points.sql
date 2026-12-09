-- RELEASE-142 / step 2: points calculation with campaign cap
-- (campaign_bonus helper "is already there", so it was not included)
CREATE OR REPLACE FUNCTION loyalty.calc_points(p_member_id BIGINT, p_amount NUMERIC, p_category TEXT)
RETURNS INTEGER
LANGUAGE plpgsql
STABLE
AS $function$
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
     LIMIT 1;

    RETURN v_base + loyalty.campaign_bonus(v_base, coalesce(v_mult, 1.00), v_cap);
END;
$function$;
