-- WIP (LOY-977): December tier promo. NOT part of RELEASE-142 and not approved.
-- It is still on TEST, and calc_points() calls this function, so QA tested
-- RELEASE-142 with this behaviour active. Prod won't have it.
CREATE OR REPLACE FUNCTION loyalty.get_tier_multiplier(p_member_id bigint)
RETURNS numeric
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_mult numeric;
BEGIN
    SELECT t.multiplier
      INTO v_mult
      FROM loyalty.member m
      JOIN loyalty.tier t ON t.code = m.tier_code
     WHERE m.id = p_member_id;

    IF extract(month FROM now()) = 12 THEN
        v_mult := coalesce(v_mult, 1.00) + 0.10;   -- December promo
    END IF;

    RETURN coalesce(v_mult, 1.00);
END;
$$;
