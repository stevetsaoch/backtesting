CREATE SCHEMA IF NOT EXISTS market_data;

CREATE TABLE IF NOT EXISTS market_data.assets (
    id          UUID PRIMARY KEY,
    symbol      TEXT NOT NULL,
    name        TEXT,
    exchange    TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL,
    edited_at   TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_assets_symbol
    ON market_data.assets (symbol);
CREATE INDEX IF NOT EXISTS idx_assets_exchange_status
    ON market_data.assets (exchange, status);

CREATE TABLE IF NOT EXISTS market_data.bar_index (
    id          BIGSERIAL PRIMARY KEY,
    symbol      TEXT NOT NULL,
    timeframe   TEXT NOT NULL,
    year        SMALLINT NOT NULL,
    month       SMALLINT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    ended_at    TIMESTAMPTZ NOT NULL,
    file_path   TEXT NOT NULL,
    UNIQUE (symbol, timeframe, year, month)
);

CREATE INDEX IF NOT EXISTS idx_bar_index_symbol
    ON market_data.bar_index (symbol);
CREATE INDEX IF NOT EXISTS idx_bar_index_ym
    ON market_data.bar_index (year, month);
