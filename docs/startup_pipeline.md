# System startup pipeline

Entrypoints: `startup.py` and `python -m market_data.startup` (`market_data/startup.py`).

## Startup flowchart

```mermaid
flowchart TD
    A["system_startup()"] --> B["1. verify_volume_mounted(data_dir)"]
    B -- "Not mounted or missing" --> E1["Raise StartupError\n(fail fast)"]
    B -- "Mounted" --> C["2 & 3. ensure_pgdata_dir(pgdata_dir)"]
    C -- "Does not exist" --> C1["mkdir pgdata_dir\n(fresh initdb on container boot)"]
    C -- "Contains PG_VERSION" --> C2["Reuse existing PG cluster"]
    C -- "Only .DS_Store" --> C3["Remove .DS_Store\n(clean empty dir for initdb)"]
    C -- "Non-empty without PG_VERSION" --> E2["Raise StartupError\n(never silently wipe)"]
    C1 --> D["4a. write_docker_compose()\n(atomic write, 0o600)"]
    C2 --> D
    C3 --> D
    D --> D1["4b. docker info\n(fail fast if daemon off)"]
    D1 --> D2["4c. docker compose up -d --wait\n(waits for pg_isready healthcheck)"]
    D2 --> D3["4d. DatabasePool.open() + init_schema()"]
    D3 --> S5["5. Sync market_data.assets\n(unless --skip-asset-sync)"]
    S5 --> S6["Sync market_data.market_calendar\n(unless --skip-calendar-sync)"]
    S6 --> S7["Sync market_data.corporate_actions\n(unless --skip-corporate-actions-sync)"]
    S7 --> S8{"Audit or summary flags?"}
    S8 -- "--audit-data" --> A1["Run BarDataAuditor synchronously"]
    S8 -- "--audit-data-bg" --> A2["Spawn detached incremental audit\n(logs/audit_data.log)"]
    S8 -- "--full-audit-bg" --> A3["Spawn detached full audit\n(logs/audit_data.log)"]
    S8 -- "--run-summary" --> SUM["Run MarketDataSummaryRunner synchronously"]
    S8 -- "None (default)" --> DONE["Return SystemStartupResult JSON"]
    A1 --> DONE
    A2 --> DONE
    A3 --> DONE
    SUM --> DONE
```

## Execution sequence

```mermaid
sequenceDiagram
    participant CLI as startup.py
    participant FS as External Volume (/Volumes/backtesting_main)
    participant DC as Docker / Postgres
    participant DB as DatabasePool
    participant ALP as Alpaca API

    CLI->>FS: verify_volume_mounted(data_dir)
    CLI->>FS: ensure_pgdata_dir(pgdata_dir)
    CLI->>CLI: write_docker_compose() from env/config.toml
    CLI->>DC: docker info && docker compose up -d --wait
    DC-->>CLI: Postgres healthy
    CLI->>DB: open() + init_schema(init.sql)
    CLI->>ALP: get_all_assets(US_EQUITY, ACTIVE + INACTIVE)
    ALP-->>DB: bulk COPY upsert market_data.assets
    CLI->>ALP: get_calendar(2016-01-01 to today + 365d)
    ALP-->>DB: bulk COPY upsert market_data.market_calendar
    CLI->>ALP: get_corporate_actions(max_process_date - 7d to today)
    ALP-->>DB: bulk COPY upsert market_data.corporate_actions
```

## Function reference

| Module | Function | Responsibility |
|---|---|---|
| `market_data/db/compose.py` | `render_docker_compose(cfg)` | Renders YAML from `PostgresConfig` with double-quoting (`$` escaped as `$$`) and a `pg_isready` healthcheck using `$$POSTGRES_USER` and `$$POSTGRES_DB` |
| `market_data/db/compose.py` | `write_docker_compose(cfg, output_path)` | Writes `docker-compose.yml` atomically through a temp file and `os.replace` with `0o600` permissions |
| `market_data/startup.py` | `verify_volume_mounted(target_dir)` | Checks `/Volumes/<name>` mount status on macOS (or ancestor mount point) and raises `StartupError` if unmounted |
| `market_data/startup.py` | `ensure_pgdata_dir(pgdata_dir)` | Verifies volume mount, creates a missing directory, reuses an existing `PG_VERSION` cluster, cleans stray `.DS_Store`, or raises `StartupError` on an unexpected non-empty directory |
| `market_data/startup.py` | `start_database(cfg)` | Regenerates `docker-compose.yml`, checks `docker info`, and runs `docker compose -f ... up -d --wait` |
| `market_data/startup.py` | `startup_sync_assets(db)` | Syncs US equity assets (active and inactive) from Alpaca into `market_data.assets` |
| `market_data/startup.py` | `startup_sync_calendar(db)` | Syncs the US trading calendar into `market_data.market_calendar` |
| `market_data/startup.py` | `startup_sync_corporate_actions(db)` | Syncs corporate actions incrementally into `market_data.corporate_actions` |
| `market_data/startup.py` | `system_startup(...)` | Runs all startup steps and returns `SystemStartupResult` |

## CLI flags (`python startup.py`)

| Flag | Effect |
|---|---|
| `--compose-only` | Only regenerate `docker-compose.yml` from `env/config.toml` and exit |
| `--skip-asset-sync` | Skip syncing `market_data.assets` |
| `--skip-calendar-sync` | Skip syncing `market_data.market_calendar` |
| `--skip-corporate-actions-sync` | Skip syncing `market_data.corporate_actions` |
| `--audit-data` | Run `BarDataAuditor` synchronously after startup syncs |
| `--audit-data-bg` | Launch incremental `BarDataAuditor` detached (`logs/audit_data.log`) |
| `--full-audit-bg` | Launch full `BarDataAuditor` (`--full-audit`) detached (`logs/audit_data.log`) |
| `--run-summary` | Run incremental `market_data.summary` aggregation (`1Hour` and `1Day` ET bars) synchronously |
