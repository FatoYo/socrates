-- Socrates database schema (migration 1).
-- Applied by socratesdb.apply_migrations, which sets PRAGMA user_version, so this file must not.

-- Every Socrates market. market_id is the site's ResearchItemId and never changes. ticker is the
-- Socrates ticker and is NOT unique (e.g. CL is both crude oil futures and Colgate-Palmolive).
CREATE TABLE markets (
    market_id   TEXT PRIMARY KEY,
    ticker      TEXT NOT NULL,
    name        TEXT,
    sector      TEXT
);
CREATE INDEX idx_markets_ticker ON markets (ticker);

-- A market's symbol at a price-data provider. A new provider is just new rows. An empty symbol
-- means it was checked and is not available; no row means it has not been checked.
CREATE TABLE market_symbols (
    market_id   TEXT NOT NULL REFERENCES markets (market_id),
    provider    TEXT NOT NULL,          -- e.g. twelvedata
    symbol      TEXT,                   -- provider symbol, or empty when not available
    plan        TEXT,                   -- provider plan the symbol works on, e.g. basic
    checked_at  TEXT,
    PRIMARY KEY (market_id, provider)
);

-- One row per Socrates analysis the extractor has seen. The ID's first 8 hex digits are its
-- creation time, stored in created.
CREATE TABLE analyses (
    analysis_id TEXT PRIMARY KEY,
    market_id   TEXT NOT NULL REFERENCES markets (market_id),
    timeframe   TEXT NOT NULL,          -- D, W, M, Q or Y
    created     TEXT,                   -- UTC, decoded from the ID
    first_seen  TEXT NOT NULL           -- when the extractor first stored it
);
CREATE INDEX idx_analyses_market ON analyses (market_id, timeframe, created);

-- One row per timing array (one analysis). raw keeps the data request's JSON for audit.
CREATE TABLE arrays (
    analysis_id TEXT PRIMARY KEY REFERENCES analyses (analysis_id),
    array_date  TEXT NOT NULL,          -- date of the array (its second column)
    raw         TEXT,                   -- the data response as received
    fetched_at  TEXT NOT NULL
);

-- One row per array value: 12 columns x 9 indicators per array.
CREATE TABLE array_cells (
    analysis_id TEXT NOT NULL REFERENCES arrays (analysis_id),
    col         INTEGER NOT NULL,       -- 0..11, left to right
    indicator   TEXT NOT NULL,          -- aggregate, l_wave, empirical, long_term, trading_cycle,
                                        -- direction_change, panic_cycle, internal_volatility,
                                        -- overnight_volatility
    date        TEXT,                   -- full date of the column
    label       TEXT,                   -- the column label as shown (04-Dec, Jul-2026, 2032)
    value       REAL NOT NULL,          -- 0..1, the bar height
    above       INTEGER NOT NULL,       -- 1 above the midline, 0 below
    color       TEXT,                   -- set for trading_cycle (its colour decides the class)
    PRIMARY KEY (analysis_id, col, indicator)
);

-- One row per reversal, replacing the old table-per-ticker layout. A reversal is the same one when
-- its market, timeframe, direction, price and position match.
CREATE TABLE reversals (
    id              INTEGER PRIMARY KEY,
    market_id       TEXT NOT NULL REFERENCES markets (market_id),
    timeframe       TEXT NOT NULL,      -- D, W, M, Q or Y
    direction       TEXT NOT NULL,      -- bullish or bearish
    price           REAL NOT NULL,
    position        INTEGER,            -- the site's ReversalPosition number (not a rank)
    major           INTEGER NOT NULL,   -- 1 for Major
    double           INTEGER NOT NULL,  -- 1 for Double
    extended        INTEGER NOT NULL,   -- 1 for Extended
    order_number    INTEGER,            -- the site's Importance number, when shown
    status          TEXT NOT NULL,      -- active or elected
    elected_period  TEXT,               -- first day of the day, week or month it was elected in
    first_seen      TEXT NOT NULL,      -- date of the run that found it first
    source          TEXT,               -- analysis it was first seen in
    elected_source  TEXT,               -- analysis it was first seen elected in
    last_source     TEXT                -- analysis that last listed it
);
CREATE INDEX idx_reversals_market ON reversals (market_id, timeframe, status);
