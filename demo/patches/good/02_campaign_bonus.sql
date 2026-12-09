-- RELEASE-142 / step 2: new helper
CREATE OR REPLACE FUNCTION loyalty.campaign_bonus(
    p_base_points INTEGER,
    p_multiplier  NUMERIC,
    p_cap         INTEGER
)
RETURNS INTEGER
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    v_bonus integer;
BEGIN
  -- bonus = the extra points above the base (multiplier 2.0 doubles them)
  v_bonus := floor(p_base_points * (p_multiplier - 1))::integer;
  IF p_cap IS NOT NULL THEN
      v_bonus := LEAST(v_bonus, p_cap);   -- RELEASE-142 cap
  END IF;
  RETURN GREATEST(v_bonus, 0);
END;
$$;
