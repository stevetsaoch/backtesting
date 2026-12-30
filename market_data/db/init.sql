CREATE SCHEMA IF NOT EXISTS market_data;

CREATE TABLE IF NOT EXISTS market_data.assets (
    id          UUID PRIMARY KEY,
    symbol      TEXT NOT NULL,
    name        TEXT,
    exchange    TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    edited_at   TIMESTAMP WITHOUT TIME ZONE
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
    checked_at   TIMESTAMP WITHOUT TIME ZONE,
    is_audited   BOOLEAN NOT NULL DEFAULT FALSE,
    audited_at   TIMESTAMP WITHOUT TIME ZONE,
    UNIQUE (symbol, timeframe, year, month)
);

-- Preserve existing checked_date / audited_date data before ADD COLUMN IF NOT EXISTS
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'bar_index'
          AND column_name = 'checked_date'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'bar_index'
          AND column_name = 'checked_at'
    ) THEN
        ALTER TABLE market_data.bar_index RENAME COLUMN checked_date TO checked_at;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'bar_index'
          AND column_name = 'audited_date'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'bar_index'
          AND column_name = 'audited_at'
    ) THEN
        ALTER TABLE market_data.bar_index RENAME COLUMN audited_date TO audited_at;
    END IF;
END $$;

ALTER TABLE market_data.bar_index
    ADD COLUMN IF NOT EXISTS is_checked BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS checked_at TIMESTAMP WITHOUT TIME ZONE,
    ADD COLUMN IF NOT EXISTS is_audited BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS audited_at TIMESTAMP WITHOUT TIME ZONE;

-- Idempotently convert any existing TIMESTAMPTZ columns to naive UTC TIMESTAMP
DO $$
DECLARE
    rec RECORD;
BEGIN
    FOR rec IN
        SELECT *
        FROM (VALUES
            ('assets',    'created_at'),
            ('assets',    'edited_at'),
            ('bar_index', 'started_at'),
            ('bar_index', 'ended_at'),
            ('bar_index', 'checked_at'),
            ('bar_index', 'audited_at')
        ) AS t(tbl, col)
    LOOP
        IF EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'market_data'
              AND table_name = rec.tbl
              AND column_name = rec.col
              AND data_type = 'timestamp with time zone'
        ) THEN
            EXECUTE format(
                'ALTER TABLE market_data.%I ALTER COLUMN %I TYPE TIMESTAMP WITHOUT TIME ZONE USING %I AT TIME ZONE ''UTC''',
                rec.tbl,
                rec.col,
                rec.col
            );
        END IF;
    END LOOP;
END $$;

CREATE INDEX IF NOT EXISTS idx_bar_index_symbol
    ON market_data.bar_index (symbol);
CREATE INDEX IF NOT EXISTS idx_bar_index_ym
    ON market_data.bar_index (year, month);

CREATE TABLE IF NOT EXISTS market_data.symbol_audit_state (
    symbol               TEXT NOT NULL,
    timeframe            TEXT NOT NULL,
    last_checked_at      TIMESTAMP WITHOUT TIME ZONE,
    last_audited_at      TIMESTAMP WITHOUT TIME ZONE,
    has_no_data          BOOLEAN NOT NULL DEFAULT FALSE,
    is_inactive_complete BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (symbol, timeframe)
);

CREATE TABLE IF NOT EXISTS market_data.market_calendar (
    timezone          TEXT NOT NULL DEFAULT 'America/New_York',
    date              DATE NOT NULL,
    open              TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    close             TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    open_utc          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    close_utc         TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    session_open      TIMESTAMP WITHOUT TIME ZONE,
    session_close     TIMESTAMP WITHOUT TIME ZONE,
    session_open_utc  TIMESTAMP WITHOUT TIME ZONE,
    session_close_utc TIMESTAMP WITHOUT TIME ZONE,
    settlement_date   DATE,
    created_at        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    edited_at         TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (timezone, date)
);

-- Idempotently migrate legacy market_calendar (PK (date)) -> composite PK (timezone, date)
ALTER TABLE market_data.market_calendar
    ADD COLUMN IF NOT EXISTS timezone TEXT NOT NULL DEFAULT 'America/New_York';

DO $$
DECLARE
    pk_name TEXT;
    pk_cols INT;
BEGIN
    SELECT c.conname, array_length(c.conkey, 1)
    INTO pk_name, pk_cols
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'market_data'
      AND t.relname = 'market_calendar'
      AND c.contype = 'p';

    IF pk_name IS NOT NULL AND pk_cols = 1 THEN
        EXECUTE format('ALTER TABLE market_data.market_calendar DROP CONSTRAINT %I', pk_name);
        ALTER TABLE market_data.market_calendar ADD PRIMARY KEY (timezone, date);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_market_calendar_tz_date
    ON market_data.market_calendar (timezone, date);

CREATE TABLE IF NOT EXISTS market_data.corporate_actions (
    id                    UUID NOT NULL,
    symbol                TEXT NOT NULL,
    corporate_action_type TEXT NOT NULL,
    cusip                 TEXT,
    process_date          DATE,
    ex_date               DATE,
    effective_date        DATE,
    record_date           DATE,
    payable_date          DATE,
    payload               JSONB NOT NULL,
    created_at            TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    edited_at             TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id, symbol)
);

-- Migrate existing single-column PK (id) -> composite PK (id, symbol) and expand multi-symbol rows
DO $$
DECLARE
    pk_name TEXT;
    pk_cols INT;
BEGIN
    SELECT c.conname, array_length(c.conkey, 1)
    INTO pk_name, pk_cols
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'market_data'
      AND t.relname = 'corporate_actions'
      AND c.contype = 'p';

    IF pk_name IS NOT NULL AND pk_cols = 1 THEN
        UPDATE market_data.corporate_actions
        SET symbol = COALESCE(NULLIF(TRIM(symbol), ''), NULLIF(TRIM(cusip), ''), '')
        WHERE symbol IS NULL;

        EXECUTE format('ALTER TABLE market_data.corporate_actions DROP CONSTRAINT %I', pk_name);
        ALTER TABLE market_data.corporate_actions ALTER COLUMN symbol SET NOT NULL;
        ALTER TABLE market_data.corporate_actions ADD PRIMARY KEY (id, symbol);

        INSERT INTO market_data.corporate_actions (
            id, symbol, corporate_action_type, cusip,
            process_date, ex_date, effective_date, record_date, payable_date,
            payload, created_at, edited_at
        )
        SELECT DISTINCT
            ca.id,
            TRIM(kv.val) AS sym,
            ca.corporate_action_type,
            ca.cusip,
            ca.process_date,
            ca.ex_date,
            ca.effective_date,
            ca.record_date,
            ca.payable_date,
            ca.payload,
            ca.created_at,
            ca.edited_at
        FROM market_data.corporate_actions ca
        CROSS JOIN LATERAL jsonb_each_text(ca.payload) AS kv(k, val)
        WHERE (kv.k = 'symbol' OR kv.k LIKE '%\_symbol' ESCAPE '\')
          AND kv.val IS NOT NULL
          AND TRIM(kv.val) <> ''
          AND TRIM(kv.val) <> ca.symbol
        ON CONFLICT (id, symbol) DO NOTHING;
    END IF;
END $$;

DROP INDEX IF EXISTS market_data.idx_corporate_actions_symbols;
ALTER TABLE market_data.corporate_actions DROP COLUMN IF EXISTS symbols;

CREATE INDEX IF NOT EXISTS idx_corporate_actions_symbol
    ON market_data.corporate_actions (symbol);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_type_process_date
    ON market_data.corporate_actions (corporate_action_type, process_date);
CREATE INDEX IF NOT EXISTS idx_corporate_actions_ex_date
    ON market_data.corporate_actions (ex_date);

CREATE TABLE IF NOT EXISTS market_data.nautilus_bar_index (
    symbol               TEXT NOT NULL,
    timeframe            TEXT NOT NULL,
    venue                TEXT NOT NULL,
    bar_type             TEXT NOT NULL,
    year                 SMALLINT NOT NULL,
    month                SMALLINT NOT NULL,
    status               TEXT NOT NULL,
    source_file_path     TEXT NOT NULL,
    source_audited_at    TIMESTAMP WITHOUT TIME ZONE,
    catalog_file_path    TEXT,
    raw_bar_count        INTEGER,
    raw_first_bar_at     TIMESTAMP WITHOUT TIME ZONE,
    raw_last_bar_at      TIMESTAMP WITHOUT TIME ZONE,
    catalog_bar_count    INTEGER,
    catalog_first_bar_at TIMESTAMP WITHOUT TIME ZONE,
    catalog_last_bar_at  TIMESTAMP WITHOUT TIME ZONE,
    mismatch_reason      TEXT,
    error_message        TEXT,
    audited_at           TIMESTAMP WITHOUT TIME ZONE,
    transformed_at       TIMESTAMP WITHOUT TIME ZONE,
    updated_at           TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (symbol, bar_type, year, month)
);

CREATE INDEX IF NOT EXISTS idx_nautilus_bar_index_symbol_tf
    ON market_data.nautilus_bar_index (symbol, timeframe);
CREATE INDEX IF NOT EXISTS idx_nautilus_bar_index_ym
    ON market_data.nautilus_bar_index (year, month);
CREATE INDEX IF NOT EXISTS idx_nautilus_bar_index_status
    ON market_data.nautilus_bar_index (status);

CREATE TABLE IF NOT EXISTS market_data.summary_index (
    timezone              TEXT NOT NULL DEFAULT 'America/New_York',
    timeframe             TEXT NOT NULL,
    source_timeframe      TEXT NOT NULL,
    year                  SMALLINT NOT NULL,
    month                 SMALLINT NOT NULL,
    started_at_local      TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    ended_at_local        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    started_at_utc        TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    ended_at_utc          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    output_file_path      TEXT NOT NULL,
    source_file_count     INTEGER NOT NULL DEFAULT 0,
    source_max_audited_at TIMESTAMP WITHOUT TIME ZONE,
    row_count             INTEGER NOT NULL DEFAULT 0,
    symbol_count          INTEGER NOT NULL DEFAULT 0,
    built_at              TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at            TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (timezone, timeframe, year, month)
);

-- Idempotently migrate legacy summary_index columns
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'summary_name'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'timeframe'
    ) THEN
        ALTER TABLE market_data.summary_index RENAME COLUMN summary_name TO timeframe;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'started_at_et'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'started_at_local'
    ) THEN
        ALTER TABLE market_data.summary_index RENAME COLUMN started_at_et TO started_at_local;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'ended_at_et'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'market_data'
          AND table_name = 'summary_index'
          AND column_name = 'ended_at_local'
    ) THEN
        ALTER TABLE market_data.summary_index RENAME COLUMN ended_at_et TO ended_at_local;
    END IF;
END $$;

DROP INDEX IF EXISTS market_data.idx_summary_index_status;
DROP INDEX IF EXISTS market_data.idx_summary_index_et_range;

ALTER TABLE market_data.summary_index
    ADD COLUMN IF NOT EXISTS timezone TEXT NOT NULL DEFAULT 'America/New_York',
    ADD COLUMN IF NOT EXISTS started_at_local TIMESTAMP WITHOUT TIME ZONE,
    ADD COLUMN IF NOT EXISTS ended_at_local TIMESTAMP WITHOUT TIME ZONE,
    DROP COLUMN IF EXISTS status,
    DROP COLUMN IF EXISTS expected_source_file_count,
    DROP COLUMN IF EXISTS error_message;

CREATE TABLE IF NOT EXISTS market_data.summary_symbols (
    timezone    TEXT NOT NULL DEFAULT 'America/New_York',
    timeframe   TEXT NOT NULL,
    year        SMALLINT NOT NULL,
    month       SMALLINT NOT NULL,
    symbol      TEXT NOT NULL,
    row_count   INTEGER NOT NULL DEFAULT 0,
    updated_at  TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (timezone, timeframe, year, month, symbol),
    FOREIGN KEY (timezone, timeframe, year, month)
        REFERENCES market_data.summary_index (timezone, timeframe, year, month)
        ON DELETE CASCADE
);

ALTER TABLE market_data.summary_symbols
    ADD COLUMN IF NOT EXISTS timezone TEXT NOT NULL DEFAULT 'America/New_York';

-- Idempotently migrate legacy summary_index / summary_symbols PKs, FKs, and indexes to include timezone
DO $$
DECLARE
    idx_pk_name TEXT;
    idx_pk_cols INT;
    sym_pk_name TEXT;
    sym_pk_cols INT;
    fk_rec RECORD;
    has_tz_fk BOOLEAN;
    utc_idx_cols INT;
    sym_idx_cols INT;
BEGIN
    SELECT c.conname, array_length(c.conkey, 1)
    INTO idx_pk_name, idx_pk_cols
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'market_data'
      AND t.relname = 'summary_index'
      AND c.contype = 'p';

    IF idx_pk_name IS NOT NULL AND idx_pk_cols = 3 THEN
        FOR fk_rec IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = 'market_data'
              AND t.relname = 'summary_symbols'
              AND c.contype = 'f'
        LOOP
            EXECUTE format('ALTER TABLE market_data.summary_symbols DROP CONSTRAINT %I', fk_rec.conname);
        END LOOP;

        EXECUTE format('ALTER TABLE market_data.summary_index DROP CONSTRAINT %I', idx_pk_name);
        ALTER TABLE market_data.summary_index ADD PRIMARY KEY (timezone, timeframe, year, month);
    END IF;

    SELECT c.conname, array_length(c.conkey, 1)
    INTO sym_pk_name, sym_pk_cols
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'market_data'
      AND t.relname = 'summary_symbols'
      AND c.contype = 'p';

    IF sym_pk_name IS NOT NULL AND sym_pk_cols = 4 THEN
        EXECUTE format('ALTER TABLE market_data.summary_symbols DROP CONSTRAINT %I', sym_pk_name);
        ALTER TABLE market_data.summary_symbols ADD PRIMARY KEY (timezone, timeframe, year, month, symbol);
    END IF;

    SELECT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = 'market_data'
          AND t.relname = 'summary_symbols'
          AND c.contype = 'f'
          AND array_length(c.conkey, 1) = 4
    ) INTO has_tz_fk;

    IF NOT has_tz_fk THEN
        FOR fk_rec IN
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = 'market_data'
              AND t.relname = 'summary_symbols'
              AND c.contype = 'f'
        LOOP
            EXECUTE format('ALTER TABLE market_data.summary_symbols DROP CONSTRAINT %I', fk_rec.conname);
        END LOOP;

        ALTER TABLE market_data.summary_symbols
            ADD CONSTRAINT summary_symbols_summary_index_fkey
            FOREIGN KEY (timezone, timeframe, year, month)
            REFERENCES market_data.summary_index (timezone, timeframe, year, month)
            ON DELETE CASCADE;
    END IF;

    SELECT i.indnatts
    INTO utc_idx_cols
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indexrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'market_data'
      AND c.relname = 'idx_summary_index_utc_range';

    IF utc_idx_cols IS NOT NULL AND utc_idx_cols < 4 THEN
        DROP INDEX market_data.idx_summary_index_utc_range;
    END IF;

    SELECT i.indnatts
    INTO sym_idx_cols
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indexrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'market_data'
      AND c.relname = 'idx_summary_symbols_symbol_tf';

    IF sym_idx_cols IS NOT NULL AND sym_idx_cols < 5 THEN
        DROP INDEX market_data.idx_summary_symbols_symbol_tf;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_summary_index_ym
    ON market_data.summary_index (year, month);
CREATE INDEX IF NOT EXISTS idx_summary_index_local_range
    ON market_data.summary_index (timezone, timeframe, started_at_local, ended_at_local);
CREATE INDEX IF NOT EXISTS idx_summary_index_utc_range
    ON market_data.summary_index (timezone, timeframe, started_at_utc, ended_at_utc);

CREATE INDEX IF NOT EXISTS idx_summary_symbols_ym
    ON market_data.summary_symbols (year, month);
CREATE INDEX IF NOT EXISTS idx_summary_symbols_symbol_tf
    ON market_data.summary_symbols (symbol, timezone, timeframe, year, month);
