# Core Infrastructure & Shared Foundation

This document covers the root foundation modules and small shared interfaces imported across the `backtesting` repository:

- `config.py`
- `log_config.py`
- `schemas.py`
- `util.py`
- `protocols/provider.py`
- `mixin/mixin.py`

---

## Configuration & Protocol Boundary Flow

```mermaid
flowchart LR
    TOML["env/config.toml\n(gitignored)"] --> CFG["config.py\nPROJECT_ROOT / ENV_PATH"]
    CFG --> MODELS["Validated Pydantic V2 Configs\nPROJECT_CONFIG, POSTGRES_CONFIG,\nSYMBOL_CONFIG, NAUTILUS_CONFIG,\nVENUE_ENV_CONFIG, ALPACA_CONFIG,\nMARKET_DATA_CONFIG, DATA_AUDIT_CONFIG,\nIB_CONFIG (optional)"]

    NT["NautilusTrader Runtime\n(Strategy / Portfolio / Clock / Cache / OrderFactory)"] -. "structural Protocol match" .-> PROT["protocols/provider.py\nAccountInfoProvider\nClockProvider\nOrderFactoryMethodProvider\nCacheInfoProvider"]
    PROT --> DOM["Domain Managers\nTradingRuleManager, OrderValidator,\nOrderTicketComposer, SignalManager, etc."]
```

---

## Module Reference

### `config.py`
Resolves `PROJECT_ROOT = Path(__file__).resolve().parent` and reads `env/config.toml` eagerly at import time using `toml.load`. Validates each TOML section into typed Pydantic models from `schemas.py`:

| Export | Source Section | Notes |
|---|---|---|
| `PROJECT_CONFIG` | `[project]` | Project paths, run `flag` (`paper`), `proxy` (`gateway` / `tws`) |
| `POSTGRES_CONFIG` | `[database.postgres]` | Connection & Docker Compose settings |
| `IB_CONFIG` | `[IB]` | Optional (`None` if missing or not `flag == "paper"`) |
| `SYMBOL_CONFIG` | `[symbol]` | Symbol defaults |
| `NAUTILUS_CONFIG` | `[nautilus]` | Catalog path & Nautilus settings |
| `VENUE_ENV_CONFIG` | `[venue]` | Venue name and fee/env settings |
| `ALPACA_CONFIG` | `[alpaca]` | Alpaca API credentials |
| `MARKET_DATA_CONFIG` | `[market-data]` | Storage root and bar download settings |
| `DATA_AUDIT_CONFIG` | `[market-data.audit]` | Defaults to `{}` if section omitted |

> **Gotcha:** Importing `config.py` fails immediately if `env/config.toml` is missing. The standalone `gui/` subsystem intentionally avoids importing `config.py` and uses `gui/settings.py` instead.

### `log_config.py`
Configures the repository-wide `loguru` logger and ensures `logs/` exists:
- `stderr`: `DEBUG` level, colorized.
- `logs/app_{time:YYYY-MM-DD}.log`: `DEBUG`, `10 MB` rotation, `30 days` retention.
- `logs/structured_{time:YYYY-MM-DD}.jsonl`: serialized JSONL capturing only records containing `"payload"` in `record["extra"]`.

### `schemas.py`
Central Pydantic V2 schema library shared by config, legacy IB/Alpaca historical bar tasks, Nautilus identifiers, and backtesting presets/sweeps:

| Family | Key Models |
|---|---|
| **Environment / Infra** | `AlpacaConfig`, `MarketDataConfig`, `DataAuditConfig`, `PostgresConfig`, `ProjectConfig`, `NautilusConfig`, `VenueEnvConfig`, `SymbolInfo` |
| **IBKR (Legacy / Historical)** | `IBInfo`, `IBConnectionPoolInfo`, `IBConnectionInfo`, `IBHistoricalBarRequest`, `HistoricalBarBase`, `HistoricalBarTask`, `HistoricalBarRequest`, `HistoricalBar`, `IbkrBar`, `USStockDefault` |
| **Watchlist / Filter DSL** | `Field`, `Operator`, `UniversalStockPoolCondition` |
| **Nautilus Identifiers** | `NautilusEquityTask`, `NautilusInstrumentId`, `NautilusBarType`, `build_bar_type_str()` |
| **Backtesting & Presets** | `DataConfig`, `VenueConfig`, `SessionConfig`, `ManagerConfig`, `CatalogConfig`, `BacktestingConfig`, `SweepConfig`, plus paired `*PresetInbound` / `*PresetOutbound` models |

### `util.py`
General-purpose helpers used across ingestion, orchestration, and analysis:

| Symbol | Purpose |
|---|---|
| `PacingController` | Thread-safe monotonic cooldown gate (`acquire()`, `reset()`, `remaining`, `ready`) |
| `RequestIdManager` | Thread-safe monotonically increasing integer ID allocator |
| `find_files(root_dir, pattern)` | Iterative stack-based regex file finder (skips missing/unreadable dirs) |
| `load_class_from_path(path)` | Imports `"module.path:ClassName"` via `importlib` |
| `enum_value_factory(items)` | Unwraps `Enum` values to `.value` for dict serialization |
| `PydanticModelPandasDataframeTransformer` | Bidirectional conversion between Pydantic V2 models (incl. computed fields) and Pandas DataFrames with nullable dtype mapping |

### `protocols/provider.py`
`typing.Protocol` interfaces that decouple domain classes from concrete NautilusTrader strategy/actor instances (making unit tests straightforward without booting a full engine):
- `AccountInfoProvider`: `balance_total(currency) -> Money | None`
- `ClockProvider`: `utc_now() -> datetime.datetime`
- `OrderFactoryMethodProvider`: `market(...)`, `stop_market(...)`
- `CacheInfoProvider`: `bars(...)`, `instrument(...)`, `positions_open(...)`, `positions_closed()`, `orders_open(...)`, `orders_inflight(...)`

### `mixin/mixin.py`
- `DailyResetMixin`: callback registration pattern (`_init_daily_reset()`, `_register_daily_reset(cb)`) so actors and strategies can reset intraday managers at session rollover.
- `FileNameMixin`: shared Parquet filename constants (`PRESETS_PARQUET`, `MISSIONS_PARQUET`).
