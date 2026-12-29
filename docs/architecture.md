# System architecture and database schema

This reference document describes the `backtesting` workspace: data ingestion, catalog transformation, mission orchestration, the NautilusTrader execution engine, event storage, and the NiceGUI viewer.

---

## High-Level Architecture

```mermaid
flowchart LR
    CFG["env/config.toml\n(gitignored credentials & settings)"] --> COMP["market_data/db/compose.py\n(realtime generator, 0o600)"]
    CFG --> START["startup.py\n(system_startup)"]
    CFG --> AUDIT["audit_data.py\n(BarDataAuditor)"]
    CFG --> TRANS["transform_data.py\n(CatalogTransformRunner)"]
    CFG --> SUM["market_data.summary.runner\n(MarketDataSummaryRunner)"]
    CFG --> MAIN["main.py\n(backtesting CLI)"]
    CFG -. "optional fallback" .-> GUI["launch_gui.py\n(NiceGUI Viewer)"]

    COMP --> DC["docker-compose.yml\n(gitignored)"]
    DC --> PG[("PostgreSQL 17\nschemas: market_data, backtesting")]
    VOL["/Volumes/backtesting_main\n(external volume)"] --> PGDATA["pgdata/"]
    VOL --> RAW["data/<SYMBOL>/<TF>/*.parquet\n(raw monthly bars)"]
    VOL --> CAT["catalog/\n(Nautilus ParquetDataCatalog)"]
    VOL --> SUMDIR["summary/<job>/YYYY-MM.parquet\n(1Hour & 1Day ET summaries)"]
    PGDATA --> PG

    ALP["Alpaca APIs\n(Trading + Market Data + Corp Actions)"] --> START
    ALP --> AUDIT
    START --> PG
    AUDIT --> PG
    AUDIT --> RAW

    RAW --> TRANS
    TRANS --> CAT
    TRANS --> PG

    RAW --> SUM
    PG --> SUM
    SUM --> SUMDIR
    SUM --> PG

    PG --> MAIN
    CAT --> MAIN
    MAIN --> ENG["NautilusTrader BacktestEngine\n(actor, strategy, signal, order, position)"]
    ENG --> EVT["record_dir/<preset>/<run_id>/<mission>/events/*.parquet"]
    ENG --> RPT["record_dir/<preset>/<run_id>/reports/<mission>.html"]

    CAT --> GUI
    EVT --> GUI
```

### Key configuration sources

- **`env/config.toml`** (gitignored): Single source of truth for Postgres credentials and container settings (`[database.postgres]`), Alpaca API keys (`[alpaca]`), external volume paths (`[project]`, `[market-data]`), audit tuning (`[market-data.audit]`), Nautilus catalog paths (`[nautilus]`), and venue settings (`[venue]`). Loaded lazily through [`config.py`](../config.py). The GUI reads it defensively in [`gui/settings.py`](../gui/settings.py) so it runs without Postgres or `config.toml`.
- **`docker-compose.yml`** (gitignored): Generated atomically from `[database.postgres]` with `0o600` permissions before starting Postgres.

---

## Package Dependency Layers

```mermaid
flowchart TD
    ENT["CLI Entrypoints\nstartup.py | audit_data.py | transform_data.py | main.py | launch_gui.py"]
    ORCH["Orchestration\npreset/ | mission/ | oos/ | runner.py"]
    ENG["Trading Engine\nactor/ | strategy/ | indicator/ | watchlist/\ntrading_signal/ | candidate/ | trading_rule/\norder/ | position/ | fee/"]
    OBS["Observability & Analysis\nevent/ | gui/ | analysis/"]
    DATA["Data Platform\nmarket_data/\n(db, asset, calendar, corporate_actions, data, transformer, summary, provider, catalog_codec)"]
    FOUND["Foundation\nconfig.py | log_config.py | schemas.py | util.py\nprotocols/provider.py | mixin/mixin.py"]

    ENT --> ORCH
    ENT --> DATA
    ENT --> OBS
    ORCH --> ENG
    ORCH --> DATA
    ORCH --> OBS
    ENG --> OBS
    ENG --> FOUND
    ORCH --> FOUND
    DATA --> FOUND
    OBS --> FOUND
    OBS --> DATA
```

---

## Database Schemas

### 1. `market_data` Schema

Defined and migrated idempotently in `market_data/db/init.sql` (applied via `market_data/db/init_db.py` using pooled connections from `market_data/db/pool.py`; Alpaca API throttling lives in `market_data/rate_limiter.py`).

```mermaid
erDiagram
    ASSETS {
        uuid id PK
        text symbol
        text name
        text exchange
        text asset_class
        text status
        timestamp created_at
        timestamp edited_at
    }

    MARKET_CALENDAR {
        date date PK
        timestamp open
        timestamp close
        timestamp open_utc
        timestamp close_utc
        timestamp session_open
        timestamp session_close
        timestamp session_open_utc
        timestamp session_close_utc
        date settlement_date
        timestamp created_at
        timestamp edited_at
    }

    CORPORATE_ACTIONS {
        uuid id PK
        text symbol PK
        text corporate_action_type
        text cusip
        date process_date
        date ex_date
        date effective_date
        date record_date
        date payable_date
        jsonb payload
        timestamp created_at
        timestamp edited_at
    }

    BAR_INDEX {
        bigserial id PK
        text symbol UK
        text timeframe UK
        smallint year UK
        smallint month UK
        timestamp started_at
        timestamp ended_at
        text file_path
        boolean is_checked
        timestamp checked_at
        boolean is_audited
        timestamp audited_at
    }

    SYMBOL_AUDIT_STATE {
        text symbol PK
        text timeframe PK
        timestamp last_checked_at
        timestamp last_audited_at
        boolean has_no_data
        boolean is_inactive_complete
    }

    NAUTILUS_BAR_INDEX {
        text symbol PK
        text bar_type PK
        smallint year PK
        smallint month PK
        text timeframe
        text venue
        text status
        text source_file_path
        timestamp source_audited_at
        text catalog_file_path
        integer raw_bar_count
        timestamp raw_first_bar_at
        timestamp raw_last_bar_at
        integer catalog_bar_count
        timestamp catalog_first_bar_at
        timestamp catalog_last_bar_at
        text mismatch_reason
        text error_message
        timestamp audited_at
        timestamp transformed_at
        timestamp updated_at
    }

    SUMMARY_INDEX {
        text timeframe PK
        smallint year PK
        smallint month PK
        text source_timeframe
        timestamp started_at_et
        timestamp ended_at_et
        timestamp started_at_utc
        timestamp ended_at_utc
        text output_file_path
        integer source_file_count
        timestamp source_max_audited_at
        integer row_count
        integer symbol_count
        timestamp built_at
        timestamp updated_at
    }

    SUMMARY_SYMBOLS {
        text timeframe PK, FK
        smallint year PK, FK
        smallint month PK, FK
        text symbol PK
        integer row_count
        timestamp updated_at
    }

    ASSETS ||--o{ BAR_INDEX : "symbol"
    ASSETS ||--o{ SYMBOL_AUDIT_STATE : "symbol"
    ASSETS ||--o{ CORPORATE_ACTIONS : "symbol"
    BAR_INDEX ||--o{ NAUTILUS_BAR_INDEX : "symbol, timeframe, year, month"
    BAR_INDEX ||--o{ SUMMARY_INDEX : "timeframe, year, month"
    SUMMARY_INDEX ||--o{ SUMMARY_SYMBOLS : "timeframe, year, month (ON DELETE CASCADE)"
```

#### `market_data` Indexes
- `market_data.assets`: `idx_assets_symbol (symbol)`, `idx_assets_exchange_status (exchange, status)`
- `market_data.bar_index`: `UNIQUE (symbol, timeframe, year, month)`, `idx_bar_index_symbol (symbol)`, `idx_bar_index_ym (year, month)`
- `market_data.corporate_actions`: `PRIMARY KEY (id, symbol)`, `idx_corporate_actions_symbol (symbol)`, `idx_corporate_actions_type_process_date (corporate_action_type, process_date)`, `idx_corporate_actions_ex_date (ex_date)`
- `market_data.nautilus_bar_index`: `PRIMARY KEY (symbol, bar_type, year, month)`, `idx_nautilus_bar_index_symbol_tf (symbol, timeframe)`, `idx_nautilus_bar_index_ym (year, month)`, `idx_nautilus_bar_index_status (status)`
- `market_data.summary_index`: `PRIMARY KEY (timeframe, year, month)`, `idx_summary_index_ym (year, month)`, `idx_summary_index_et_range (timeframe, started_at_et, ended_at_et)`, `idx_summary_index_utc_range (timeframe, started_at_utc, ended_at_utc)`
- `market_data.summary_symbols`: `PRIMARY KEY (timeframe, year, month, symbol)`, `FOREIGN KEY (timeframe, year, month) REFERENCES market_data.summary_index (ON DELETE CASCADE)`, `idx_summary_symbols_ym (year, month)`, `idx_summary_symbols_symbol_tf (symbol, timeframe, year, month)`

### 2. `backtesting` Schema

Defined and migrated idempotently in `mission/sql/init.sql`.

```mermaid
erDiagram
    RUNS {
        uuid run_id PK
        text preset_name
        jsonb params_json
        text status "active | completed | failed"
        text oos_status "pending | running | completed | skipped | failed"
        timestamp created_at
        timestamp updated_at
    }

    PRESETS {
        uuid run_id PK, FK
        integer preset_index PK
        jsonb config_json
    }

    MISSIONS {
        uuid run_id PK, FK
        text mission_id PK
        text name
        text cycle
        text kind "is | oos"
        integer preset_index
        timestamp data_start_datetime
        timestamp data_end_datetime
        jsonb config_json
        text status "pending | running | completed | failed"
        numeric ending_balance
        text error_message
        timestamp started_at
        timestamp finished_at
    }

    PRESET_EVALUATIONS {
        uuid run_id PK, FK
        text cycle PK
        text kind PK
        integer preset_index PK
        jsonb metrics_json
        boolean passed_gates
        jsonb failed_gate_reasons
        double base_score
        double neighbor_score
        integer neighbor_count
        double final_score
        integer rank
        boolean selected
        boolean is_fallback
        jsonb sweep_coords_json
        timestamp created_at
    }

    OOS_SELECTIONS {
        uuid run_id PK, FK
        text cycle PK
        text selector
        jsonb config_json
        text status "pending_oos | completed | no_qualifying_preset | failed"
        integer trials_count
        jsonb selected_preset_indices
        jsonb wfe_return_json
        jsonb wfe_sharpe_json
        timestamp created_at
        timestamp updated_at
    }

    RUNS ||--o{ PRESETS : "run_id (ON DELETE CASCADE)"
    RUNS ||--o{ MISSIONS : "run_id (ON DELETE CASCADE)"
    RUNS ||--o{ PRESET_EVALUATIONS : "run_id (ON DELETE CASCADE)"
    RUNS ||--o{ OOS_SELECTIONS : "run_id (ON DELETE CASCADE)"
```

#### `backtesting` Indexes
- `backtesting.runs`: `idx_runs_preset_created (preset_name, created_at DESC)`
- `backtesting.missions`: `idx_missions_run_kind_status (run_id, kind, status)`

---

## Timestamp and timezone conventions

NautilusTrader runs internally in UTC. User and config input datetimes (such as `trading_start` and `daily_reset_at`) may be specified in US Eastern (`America/New_York`). All timestamp columns in Postgres use `TIMESTAMP WITHOUT TIME ZONE`:

| Category | Columns / Fields | Clock Used |
|---|---|---|
| **System / audit metadata (`market_data`)** | `created_at`, `edited_at`, `checked_at`, `audited_at`, `last_checked_at`, `last_audited_at` | **Current local time** (`datetime.datetime.now()`) |
| **Backtesting run & mission metadata (`backtesting`)** | `runs.created_at`, `runs.updated_at`, `missions.started_at`, `missions.finished_at` | **Current local time** (`_local_now_naive()`) |
| **Market bar boundaries & parquet bars** | `bar_index.started_at`, `bar_index.ended_at`, `nautilus_bar_index.*_bar_at`, `summary_index.started_at_utc`, `summary_index.ended_at_utc`, summary Parquet `started_at_utc` / `ended_at_utc`, raw & catalog parquet timestamps | **UTC (naive)** |
| **Aggregated summary parquet bars & index (ET)** | `summary_index.started_at_et`, `summary_index.ended_at_et`, summary Parquet `started_at_et` / `ended_at_et` (`timestamp[us]`), `date` (`date32`) | **US Eastern (`America/New_York`, naive)** |
| **Market calendar (original)** | `market_calendar.open`, `close`, `session_open`, `session_close` | **US Eastern (`America/New_York`)** |
| **Market calendar (derived)** | `market_calendar.open_utc`, `close_utc`, `session_open_utc`, `session_close_utc` | **UTC** (DST-aware conversion from `America/New_York`) |
| **Backtesting mission data windows** | `missions.data_start_datetime`, `missions.data_end_datetime` | **UTC** |
| **Events Parquet store (`event/`)** | `EventEnvelope.ts` (and payload event timestamps) | **UTC** (displayed in **US/Eastern** in the `/events` GUI) |

---

## Related Documentation
- Data pipeline: [startup_pipeline.md](startup_pipeline.md), [market_data_sync.md](market_data_sync.md), [bar_data_auditor.md](bar_data_auditor.md), [catalog_transformer.md](catalog_transformer.md), [market_data_provider.md](market_data_provider.md)
- Backtesting engine: [backtesting_entrypoint.md](backtesting_entrypoint.md), [trading_engine_runtime.md](trading_engine_runtime.md), [signals_candidates_rules.md](signals_candidates_rules.md), [order_position_lifecycle.md](order_position_lifecycle.md)
- Observability & foundation: [event_system.md](event_system.md), [gui_viewer.md](gui_viewer.md), [analysis_tools.md](analysis_tools.md), [core_infrastructure.md](core_infrastructure.md)
