-- "While I was there": a cleanup routine. Never deployed to TEST.
CREATE OR REPLACE PROCEDURE loyalty.purge_expired_points(p_before timestamptz)
LANGUAGE plpgsql
AS $$
BEGIN
    DELETE FROM loyalty.txn WHERE created_at < p_before;
END;
$$;
