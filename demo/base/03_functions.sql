CREATE FUNCTION loyalty.get_tier_multiplier(p_member_id bigint)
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

    RETURN coalesce(v_mult, 1.00);
END;
$$;

CREATE FUNCTION loyalty.calc_points(p_member_id bigint, p_amount numeric, p_category text)
RETURNS integer
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_rate  numeric;
    v_bonus numeric;
BEGIN
    SELECT base_rate INTO v_rate
      FROM loyalty.point_rule
     WHERE merchant_category = p_category;

    IF v_rate IS NULL THEN
        v_rate := 0.0100;
    END IF;

    SELECT coalesce(max(c.bonus_multiplier), 1.00) INTO v_bonus
      FROM loyalty.campaign c
     WHERE (c.merchant_category IS NULL OR c.merchant_category = p_category)
       AND now() BETWEEN c.starts_at AND c.ends_at;

    RETURN floor(p_amount * v_rate * loyalty.get_tier_multiplier(p_member_id) * v_bonus)::integer;
END;
$$;

CREATE PROCEDURE loyalty.post_transaction(p_account_id bigint, p_amount numeric, p_category text)
LANGUAGE plpgsql
AS $$
DECLARE
    v_member_id bigint;
    v_points    integer;
BEGIN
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

CREATE FUNCTION loyalty.refresh_member_tier()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    UPDATE loyalty.member m
       SET tier_code = (
               SELECT t.code
                 FROM loyalty.tier t
                WHERE t.min_points <= NEW.balance
                ORDER BY t.min_points DESC
                LIMIT 1)
     WHERE m.id = NEW.member_id;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_account_tier
AFTER UPDATE OF balance ON loyalty.account
FOR EACH ROW EXECUTE FUNCTION loyalty.refresh_member_tier();
