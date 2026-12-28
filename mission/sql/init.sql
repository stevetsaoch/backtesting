CREATE SCHEMA IF NOT EXISTS backtesting;

CREATE TABLE IF NOT EXISTS backtesting.runs (
    run_id       UUID PRIMARY KEY,
    preset_name  TEXT NOT NULL,
    params_json  JSONB NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('active', 'completed', 'failed')),
    created_at   TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at   TIMESTAMP WITHOUT TIME ZONE NOT NULL
);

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
