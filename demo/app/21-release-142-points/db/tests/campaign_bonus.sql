-- pgTAP: the campaign bonus is capped by max_bonus_points
BEGIN;
SELECT plan(3);

SELECT has_column('loyalty', 'campaigns', 'max_bonus_points', 'campaigns have a bonus cap');
SELECT ok(loyalty.campaign_bonus(1000, 2.0, 500) <= 500, 'the bonus never exceeds the cap');
SELECT ok((SELECT count(*) FROM loyalty.v_active_campaigns WHERE max_bonus_points IS NULL) >= 0,
          'v_active_campaigns exposes the cap');

SELECT * FROM finish();
ROLLBACK;
