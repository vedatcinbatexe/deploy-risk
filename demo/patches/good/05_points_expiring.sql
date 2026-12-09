-- RELEASE-142 / step 5: reporting helper
CREATE OR REPLACE FUNCTION loyalty.points_expiring(p_before TIMESTAMPTZ)
RETURNS BIGINT
LANGUAGE sql
STABLE
AS $$
    SELECT coalesce(sum(t.points), 0)
      FROM loyalty.txn t
     WHERE t.created_at < p_before;
$$;
