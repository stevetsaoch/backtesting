# System Architecture & Database Schema

## High-Level Architecture

```mermaid
flowchart LR
    CFG["env/config.toml\n(gitignored credentials & settings)"] --> COMP["market_data/db/compose.py\n(realtime generator, 0o600)"]
    CFG --> START["startup.py\n(system_startup)"]
    CFG --> AUDIT["audit_data.py\n(BarDataAuditor)"]

    COMP --> DC["docker-compose.yml\n(gitignored)"]
    DC --> PG[("PostgreSQL 17\n(Docker container)")]
    VOL["/Volumes/backtesting_main\n(external volume)"] --> PGDATA["pgdata/"]
    VOL --> DATA["data/<SYMBOL>/<TF>/*.parquet"]
    PGDATA --> PG

    ALP["Alpaca APIs\n(Trading + Market Data + Corp Actions)"] --> START
    ALP --> AUDIT
    START --> PG
    AUDIT --> PG
    AUDIT --> DATA
```

### Key Configuration Sources
- **`env/config.toml`** *(gitignored)*: single source of truth for Postgres credentials & container settings (`[database.postgres]`), Alpaca API keys (`[alpaca]`), external volume paths (`[project]`, `[market-data]`), and audit tuning (`[market-data.audit]`).
- **`docker-compose.yml`** *(gitignored)*: generated atomically in realtime from `[database.postgres]` with `0o600` permissions before starting Postgres.

---

## Database Schema (`market_data`)

Defined and migrated idempotently in `market_data/db/init.sql`.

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

    ASSETS ||--o{ BAR_INDEX : "symbol"
    ASSETS ||--o{ SYMBOL_AUDIT_STATE : "symbol"
    ASSETS ||--o{ CORPORATE_ACTIONS : "symbol"
```

### Indexes
- `market_data.assets`: `idx_assets_symbol (symbol)`, `idx_assets_exchange_status (exchange, status)`
- `market_data.bar_index`: `UNIQUE (symbol, timeframe, year, month)`, `idx_bar_index_symbol (symbol)`, `idx_bar_index_ym (year, month)`
- `market_data.corporate_actions`: `PRIMARY KEY (id, symbol)`, `idx_corporate_actions_symbol (symbol)`, `idx_corporate_actions_type_process_date (corporate_action_type, process_date)`, `idx_corporate_actions_ex_date (ex_date)`

---

## Timestamp & Timezone Conventions

All timestamp columns in Postgres use `TIMESTAMP WITHOUT TIME ZONE` (no offset stored):

| Category | Columns | Clock Used |
|---|---|---|
| **System / audit metadata** | `created_at`, `edited_at`, `checked_at`, `audited_at`, `last_checked_at`, `last_audited_at` | **Current local time** (`datetime.datetime.now()`) |
| **Market bar boundaries & parquet bars** | `bar_index.started_at`, `bar_index.ended_at`, parquet `timestamp` | **UTC** (`YYYY-MM-01 00:00:00`) |
| **Market calendar (original)** | `market_calendar.open`, `close`, `session_open`, `session_close` | **US Eastern (`America/New_York`)** |
| **Market calendar (derived)** | `market_calendar.open_utc`, `close_utc`, `session_open_utc`, `session_close_utc` | **UTC** (DST-aware conversion from `America/New_York`) |
