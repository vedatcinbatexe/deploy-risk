-- RELEASE-142 / step 4: expose the cap
create or replace view loyalty.v_active_campaigns as
    select c.id, c.name, c.merchant_category, c.bonus_multiplier, c.ends_at, c.max_bonus_points
    from loyalty.campaign as c
    where now() between c.starts_at and c.ends_at;
