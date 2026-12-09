-- HOTFIX (INC-5521): applied directly to PROD during an incident and never
-- back-ported to TEST. Rejects negative or zero amounts.
CREATE OR REPLACE PROCEDURE loyalty.post_transaction(p_account_id bigint, p_amount numeric, p_category text)
LANGUAGE plpgsql
AS $$
DECLARE
    v_member_id bigint;
    v_points    integer;
BEGIN
    IF p_amount IS NULL OR p_amount <= 0 THEN
        RAISE EXCEPTION 'amount must be positive, got %', p_amount;
    END IF;

    SELECT member_id INTO STRICT v_member_id
      FROM loyalty.account
     WHERE id = p_account_id;

    v_points := loyalty.calc_points(v_member_id, p_amount, p_category);

    INSERT INTO loyalty.txn (account_id, amount, merchant_category, points)
    VALUES (p_account_id, p_amount, p_category, v_points);

    UPDATE loyalty.account
       SET balance = balance + v_points
     WHERE id = p_account_id;
END;
$$;
