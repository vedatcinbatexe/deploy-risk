CREATE TABLE loyalty.tier (
    code        text PRIMARY KEY,
    name        text         NOT NULL,
    min_points  integer      NOT NULL,
    multiplier  numeric(4,2) NOT NULL DEFAULT 1.00
);

CREATE TABLE loyalty.member (
    id          bigserial PRIMARY KEY,
    email       text        NOT NULL UNIQUE,
    full_name   text        NOT NULL,
    tier_code   text        NOT NULL DEFAULT 'BASIC' REFERENCES loyalty.tier (code),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE loyalty.account (
    id          bigserial PRIMARY KEY,
    member_id   bigint  NOT NULL REFERENCES loyalty.member (id),
    balance     integer NOT NULL DEFAULT 0,
    CONSTRAINT ck_account_balance_nonneg CHECK (balance >= 0)
);

CREATE TABLE loyalty.point_rule (
    id                 serial PRIMARY KEY,
    merchant_category  text         NOT NULL UNIQUE,
    base_rate          numeric(6,4) NOT NULL
);

CREATE TABLE loyalty.campaign (
    id                 serial PRIMARY KEY,
    name               text         NOT NULL,
    merchant_category  text,
    starts_at          timestamptz  NOT NULL,
    ends_at            timestamptz  NOT NULL,
    bonus_multiplier   numeric(4,2) NOT NULL DEFAULT 1.00
);

CREATE TABLE loyalty.txn (
    id                 bigserial PRIMARY KEY,
    account_id         bigint        NOT NULL REFERENCES loyalty.account (id),
    amount             numeric(12,2) NOT NULL,
    merchant_category  text          NOT NULL,
    points             integer       NOT NULL,
    created_at         timestamptz   NOT NULL DEFAULT now()
);

CREATE INDEX ix_txn_account ON loyalty.txn (account_id);
