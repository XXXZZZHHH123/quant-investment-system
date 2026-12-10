-- L02 Core DuckDB Schema (7 Tables)
-- Idempotent DDL for Stage 4 MVP Point-in-Time (PIT) data layer.
-- All timestamps use TIMESTAMPTZ; business cutoffs are evaluated in America/New_York.

CREATE TABLE IF NOT EXISTS dim_issuer (
    issuer_id VARCHAR NOT NULL,
    cik VARCHAR,
    legal_name VARCHAR NOT NULL,
    country_inc VARCHAR,
    sic_code VARCHAR,
    effective_from DATE NOT NULL,
    effective_to DATE,
    available_at TIMESTAMPTZ NOT NULL,
    source_id VARCHAR NOT NULL,
    revision_id INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (issuer_id, effective_from, revision_id)
);

CREATE TABLE IF NOT EXISTS dim_security (
    security_id VARCHAR NOT NULL,
    issuer_id VARCHAR NOT NULL,
    share_class VARCHAR,
    security_type VARCHAR NOT NULL,
    currency VARCHAR NOT NULL,
    is_common_stock BOOLEAN NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    available_at TIMESTAMPTZ NOT NULL,
    source_id VARCHAR NOT NULL,
    revision_id INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (security_id, effective_from, revision_id)
);

CREATE TABLE IF NOT EXISTS dim_listing (
    listing_id VARCHAR NOT NULL,
    security_id VARCHAR NOT NULL,
    exchange_mic VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    is_primary_listing BOOLEAN NOT NULL,
    trading_status VARCHAR NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    available_at TIMESTAMPTZ NOT NULL,
    source_id VARCHAR NOT NULL,
    revision_id INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (listing_id, effective_from, revision_id)
);

CREATE TABLE IF NOT EXISTS calendar_market_settlement (
    market VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    is_trading_day BOOLEAN NOT NULL,
    is_early_close BOOLEAN NOT NULL DEFAULT FALSE,
    regular_open_et TIME,
    regular_close_et TIME,
    is_settlement_day BOOLEAN NOT NULL,
    holiday_note VARCHAR,
    PRIMARY KEY (market, trade_date)
);

CREATE TABLE IF NOT EXISTS fact_daily_bar_raw (
    security_id VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    source_id VARCHAR NOT NULL,
    price_basis VARCHAR NOT NULL,
    open_raw DECIMAL(24, 8),
    high_raw DECIMAL(24, 8),
    low_raw DECIMAL(24, 8),
    close_raw DECIMAL(24, 8),
    volume_raw BIGINT,
    volume_scope VARCHAR,
    open_condition_flag VARCHAR,
    close_condition_flag VARCHAR,
    available_at TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (security_id, trade_date, source_id, price_basis)
);

CREATE TABLE IF NOT EXISTS fact_fundamental_pit (
    issuer_id VARCHAR NOT NULL,
    security_id VARCHAR,
    metric_name VARCHAR NOT NULL,
    period_start DATE NOT NULL,
    period_end DATE NOT NULL,
    accession_no VARCHAR NOT NULL,
    value_numeric DECIMAL(28, 8),
    unit VARCHAR NOT NULL,
    currency VARCHAR,
    fiscal_year INTEGER,
    fiscal_period VARCHAR,
    filing_type VARCHAR NOT NULL,
    filing_date DATE,
    accepted_at TIMESTAMPTZ,
    available_at TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL,
    revision_id INTEGER NOT NULL DEFAULT 1,
    security_scope_key VARCHAR NOT NULL
        CHECK (security_scope_key = COALESCE('security:' || security_id, 'issuer')),
    PRIMARY KEY (issuer_id, metric_name, period_start, period_end, accession_no, security_scope_key)
);

CREATE TABLE IF NOT EXISTS fact_corporate_action (
    action_id VARCHAR NOT NULL,
    revision_id INTEGER NOT NULL DEFAULT 1,
    security_id VARCHAR NOT NULL,
    action_type VARCHAR NOT NULL,
    declared_at TIMESTAMPTZ,
    ex_date DATE,
    record_date DATE,
    effective_date DATE,
    pay_date DATE,
    cash_amount DECIMAL(24, 8),
    ratio DECIMAL(24, 10),
    successor_security_id VARCHAR,
    zero_commission BOOLEAN NOT NULL DEFAULT FALSE,
    available_at TIMESTAMPTZ NOT NULL,
    source_id VARCHAR NOT NULL,
    PRIMARY KEY (action_id, revision_id)
);
