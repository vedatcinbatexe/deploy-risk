-- RELEASE-142 / step 3: expose the cap
-- (copied from an early draft, before the column was renamed)
create or replace view loyalty.v_active_campaigns as
    select c.id, c.name, c.merchant_category, c.bonus_multiplier, c.ends_at,
           c.bonus_cap as max_bonus_points
    from loyalty.campaign as c
    where now() between c.starts_at and c.ends_at;
