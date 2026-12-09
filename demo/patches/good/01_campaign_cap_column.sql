-- RELEASE-142 / step 1: schema change
-- prepared by: dev team, reviewed by: DBA
alter table loyalty.campaign
    add column max_bonus_points integer;

alter table loyalty.campaign
    add constraint ck_campaign_max_bonus_pos
    check (max_bonus_points is null or max_bonus_points > 0);
