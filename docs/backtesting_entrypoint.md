# Backtesting Entrypoint & Config Flow (`main.py`, `config.py`)

Phase 4 replaces the legacy top-level script in `main.py` with a side-effect-free CLI wired to the PostgreSQL-backed `market_data/provider/` stack, and makes `IB_CONFIG` optional/defensive in `config.py`.

## End-to-End Refactored Pipeline

```mermaid
flowchart TD
    CLI["python main.py [flags]\n(build_parser -> run_backtest)"] --> CFG["config.py\n(env/config.toml;\nIB_CONFIG optional/defensive)"]
    CFG --> PR["PresetRegistry.load_all()\n-> PresetRepository.save_presets()"]
    CFG --> POOL["DatabasePool.open()\n(PostgreSQL 17)"]

    POOL --> CAL["TradingCalendarService\n(MarketCalendarRepository)"]
    POOL --> NBI["NautilusBarIndexRepository"]
    POOL --> SYM_SW{"--symbols provided?"}

    SYM_SW -- "Yes" --> STAT["StaticUniverseProvider"]
    SYM_SW -- "No" --> PG_UNI["PostgresUniverseProvider\n(AssetRepository + NBI\n+ optional CorporateActionIndex)"]

    NBI --> LOAD["CatalogBarLoader\n(NAUTILUS_CONFIG.catalog_path,\nstrict_coverage flag)"]
    CAT[("Nautilus Parquet Catalog")] --> LOAD

    CAL --> MB["MissionConfigBuilder"]
    LOAD --> MB
    PR --> MM["MissionManager.build_missions()"]
    MB --> MM
    CAL --> MM
    STAT --> MM
    PG_UNI --> MM

    MM --> RUN["BacktestingRunner\n(calendar_service injected)\ncycle_run() or debug_cycle_run()"]
    RUN --> OUT["Events, updated missions.parquet,\nHTML tearsheet under record_path"]
    OUT --> CLOSE["finally: DatabasePool.close()"]
```

## CLI Usage

```bash
# Default debug run using Postgres universe + Nautilus catalog from env/config.toml
python main.py --preset consolidation_and_breakout_v1 --start-date 2024-01-02 --symbol-size 3 --rounds 5

# Explicit symbol list with strict nautilus_bar_index coverage check
python main.py --symbols AAPL MSFT --strict-coverage --full-run

# Exclude symbols with splits inside a walk-forward window
python main.py --exclude-corporate-actions forward_splits reverse_splits --cycle 2
```

## Key Changes

| File | Change |
|---|---|
| `config.py` | Initializes `IB_CONFIG: IBConnectionPoolInfo \| None = None` defensively when `[IB]` is missing or `flag != "paper"`. |
| `main.py` | Removes import-time execution and legacy `DataManager`/`_index.parquet` block; wires `DatabasePool`, `TradingCalendarService`, `PostgresUniverseProvider`/`StaticUniverseProvider`, `CorporateActionIndex`, `CatalogBarLoader`, `MissionConfigBuilder`, `MissionManager`, and `BacktestingRunner` behind `argparse`. |
