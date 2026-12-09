-- Reference data and a few members. DeployRisk compares schema and code, never rows.
INSERT INTO loyalty.tier (code, name, min_points, multiplier) VALUES
    ('BASIC',  'Basic',  0,    1.00),
    ('SILVER', 'Silver', 1000, 1.25),
    ('GOLD',   'Gold',   5000, 1.50);

INSERT INTO loyalty.point_rule (merchant_category, base_rate) VALUES
    ('GROCERY', 0.0100),
    ('TRAVEL',  0.0200),
    ('FUEL',    0.0050);

INSERT INTO loyalty.campaign (name, merchant_category, starts_at, ends_at, bonus_multiplier) VALUES
    ('Summer Travel', 'TRAVEL', '2026-06-01', '2030-01-01', 2.00);

INSERT INTO loyalty.member (email, full_name) VALUES
    ('member1@example.test', 'Demo Member One'),
    ('member2@example.test', 'Demo Member Two');

INSERT INTO loyalty.account (member_id) SELECT id FROM loyalty.member;

CALL loyalty.post_transaction(1, 1500.00, 'TRAVEL');
CALL loyalty.post_transaction(2, 320.50, 'GROCERY');
