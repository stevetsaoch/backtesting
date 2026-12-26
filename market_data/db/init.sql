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
    id           BIGSERIAL PRIMARY KEY,
    symbol       TEXT NOT NULL,
    timeframe    TEXT NOT NULL,
    year         SMALLINT NOT NULL,
    month        SMALLINT NOT NULL,
    started_at   TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    ended_at     TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    file_path    TEXT NOT NULL,
    is_checked   BOOLEAN NOT NULL DEFAULT FALSE,
    checked_date TIMESTAMP WITHOUT TIME ZONE,
    is_audited   BOOLEAN NOT NULL DEFAULT FALSE,
    audited_date TIMESTAMP WITHOUT TIME ZONE,
    UNIQUE (symbol, timeframe, year, month)
);

ALTER TABLE market_data.bar_index
    ADD COLUMN IF NOT EXISTS is_checked   BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS checked_date TIMESTAMP WITHOUT TIME ZONE,
    ADD COLUMN IF NOT EXISTS is_audited   BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS audited_date TIMESTAMP WITHOUT TIME ZONE;

DO $$
DECLARE
    col TEXT;
BEGIN
    FOREACH col IN ARRAY ARRAY['started_at', 'ended_at', 'checked_date', 'audited_date']
    LOOP
        IF EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'market_data'
              AND table_name = 'bar_index'
              AND column_name = col
              AND data_type = 'timestamp with time zone'
        ) THEN
            EXECUTE format(
                'ALTER TABLE market_data.bar_index ALTER COLUMN %I TYPE TIMESTAMP WITHOUT TIME ZONE USING %I AT TIME ZONE ''UTC''',
                col,
                col
            );
        END IF;
    END LOOP;
END $$;

CREATE INDEX IF NOT EXISTS idx_bar_index_symbol
    ON market_data.bar_index (symbol);
CREATE INDEX IF NOT EXISTS idx_bar_index_ym
    ON market_data.bar_index (year, month);
