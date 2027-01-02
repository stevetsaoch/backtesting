CREATE SCHEMA IF NOT EXISTS backtesting;

CREATE TABLE IF NOT EXISTS backtesting.runs (
    run_id       UUID PRIMARY KEY,
    preset_name  TEXT NOT NULL,
    params_json  JSONB NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('active', 'completed', 'failed')),
    oos_status   TEXT NOT NULL DEFAULT 'pending'
                 CHECK (oos_status IN ('pending', 'running', 'completed', 'skipped', 'failed')),
    created_at   TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at   TIMESTAMP WITHOUT TIME ZONE NOT NULL
);

ALTER TABLE backtesting.runs
    ADD COLUMN IF NOT EXISTS oos_status TEXT NOT NULL DEFAULT 'pending';

CREATE INDEX IF NOT EXISTS idx_runs_preset_created
    ON backtesting.runs (preset_name, created_at DESC);

CREATE TABLE IF NOT EXISTS backtesting.presets (
    run_id        UUID NOT NULL REFERENCES backtesting.runs(run_id) ON DELETE CASCADE,
    preset_index  INTEGER NOT NULL,
    config_json   JSONB NOT NULL,
    PRIMARY KEY (run_id, preset_index)
);

CREATE TABLE IF NOT EXISTS backtesting.missions (
    run_id               UUID NOT NULL REFERENCES backtesting.runs(run_id) ON DELETE CASCADE,
    mission_id           TEXT NOT NULL,
    name                 TEXT NOT NULL,
    cycle                TEXT NOT NULL,
    kind                 TEXT NOT NULL CHECK (kind IN ('is', 'oos')),
    preset_index         INTEGER NULL,
    data_start_datetime  TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    data_end_datetime    TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    config_json          JSONB NULL,
    status               TEXT NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    ending_balance       NUMERIC NULL,
    error_message        TEXT NULL,
    started_at           TIMESTAMP WITHOUT TIME ZONE NULL,
    finished_at          TIMESTAMP WITHOUT TIME ZONE NULL,
    PRIMARY KEY (run_id, mission_id)
);

ALTER TABLE backtesting.missions
    ADD COLUMN IF NOT EXISTS ending_balance NUMERIC NULL;

CREATE INDEX IF NOT EXISTS idx_missions_run_kind_status
    ON backtesting.missions (run_id, kind, status);

CREATE TABLE IF NOT EXISTS backtesting.preset_evaluations (
    run_id               UUID NOT NULL REFERENCES backtesting.runs(run_id) ON DELETE CASCADE,
    cycle                TEXT NOT NULL,
    kind                 TEXT NOT NULL CHECK (kind IN ('is', 'oos')),
    preset_index         INTEGER NOT NULL,
    metrics_json         JSONB NOT NULL,
    passed_gates         BOOLEAN NOT NULL,
    failed_gate_reasons  JSONB NOT NULL DEFAULT '[]'::jsonb,
    base_score           DOUBLE PRECISION NOT NULL,
    neighbor_score       DOUBLE PRECISION NULL,
    neighbor_count       INTEGER NOT NULL DEFAULT 0,
    final_score          DOUBLE PRECISION NOT NULL,
    rank                 INTEGER NULL,
    selected             BOOLEAN NOT NULL DEFAULT FALSE,
    is_fallback          BOOLEAN NOT NULL DEFAULT FALSE,
    sweep_coords_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at           TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (run_id, cycle, kind, preset_index)
);

CREATE TABLE IF NOT EXISTS backtesting.oos_selections (
    run_id                   UUID NOT NULL REFERENCES backtesting.runs(run_id) ON DELETE CASCADE,
    cycle                    TEXT NOT NULL,
    selector                 TEXT NOT NULL,
    config_json              JSONB NOT NULL,
    status                   TEXT NOT NULL
                             CHECK (status IN ('pending_oos', 'completed', 'no_qualifying_preset', 'failed')),
    trials_count             INTEGER NOT NULL,
    selected_preset_indices  JSONB NOT NULL DEFAULT '[]'::jsonb,
    wfe_return_json          JSONB NOT NULL DEFAULT '{}'::jsonb,
    wfe_sharpe_json          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at               TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at               TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (run_id, cycle)
);

CREATE TABLE IF NOT EXISTS backtesting.run_windows (
    run_id               UUID NOT NULL REFERENCES backtesting.runs(run_id) ON DELETE CASCADE,
    window_id            TEXT NOT NULL,
    cycle                TEXT NOT NULL,
    kind                 TEXT NOT NULL CHECK (kind IN ('is', 'oos')),
    data_start_datetime  TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    data_end_datetime    TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    symbols_json         JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at           TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (run_id, window_id),
    UNIQUE (run_id, cycle, kind, data_start_datetime, data_end_datetime)
);
