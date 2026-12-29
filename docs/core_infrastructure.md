# Core infrastructure and shared foundation

This reference document describes the root foundation modules and shared interfaces imported across the `backtesting` repository:

- `config.py`
- `log_config.py`
- `schemas.py`
- `util.py`
- `protocols/provider.py`
- `mixin/mixin.py`

## Configuration and protocol boundary flow

```mermaid
flowchart LR
    TOML["env/config.toml\n(gitignored)"] --> CFG["config.py\nlazy __getattr__ + lru_cache"]
    CFG --> MODELS["Validated Pydantic V2 Configs\nPROJECT_CONFIG, POSTGRES_CONFIG,\nSYMBOL_CONFIG, NAUTILUS_CONFIG,\nVENUE_ENV_CONFIG, ALPACA_CONFIG,\nMARKET_DATA_CONFIG, DATA_AUDIT_CONFIG,\nIB_CONFIG (optional)"]

    NT["NautilusTrader Runtime\n(Strategy, Portfolio, Clock, Cache, OrderFactory)"] -. "structural Protocol match" .-> PROT["protocols/provider.py\nAccountInfoProvider\nClockProvider\nOrderFactoryMethodProvider\nCacheInfoProvider"]
    PROT --> DOM["Domain Managers\nTradingRuleManager, OrderValidator,\nOrderTicketComposer, SignalManager"]
```

## Module reference

### `config.py`

`config.py` resolves `PROJECT_ROOT = Path(__file__).resolve().parent` and `ENV_PATH = PROJECT_ROOT / "env" / "config.toml"`. It loads `env/config.toml` lazily on first attribute access through module-level `__getattr__()` and caches the parsed dictionary with `@lru_cache(maxsize=1)`. Importing `config` has no filesystem side effects.

Call `clear_config_cache()` in tests or tools when `env/config.toml` changes during the same process.

| Export | Source section | Notes |
|---|---|---|
| `PROJECT_CONFIG` | `[project]` | Project paths, run `flag` (for example `"paper"`), and `proxy` (`"gateway"` or `"tws"`) |
| `POSTGRES_CONFIG` | `[database.postgres]` | Connection and Docker Compose settings |
| `IB_CONFIG` | `[IB]` | Optional. Returns `None` if `[IB]` or `<flag>_<proxy>_port` is missing |
| `SYMBOL_CONFIG` | `[symbol]` | Symbol defaults |
| `NAUTILUS_CONFIG` | `[nautilus]` | Catalog path, record path, and Nautilus settings |
| `VENUE_ENV_CONFIG` | `[venue]` | Venue name and fee environment settings |
| `ALPACA_CONFIG` | `[alpaca]` | Alpaca API credentials |
| `MARKET_DATA_CONFIG` | `[market-data]` | Storage root and bar download settings |
| `DATA_AUDIT_CONFIG` | `[market-data.audit]` | Defaults to `{}` when omitted |

Accessing a lazy export raises `FileNotFoundError` if `env/config.toml` does not exist. The standalone `gui/` subsystem avoids importing `config.py` and uses `gui/settings.py` instead.

### `log_config.py`

`log_config.py` exposes `DEFAULT_LOG_DIR`, `logger`, and `configure_logging()`. Importing `log_config` does not create directories or modify `loguru` handlers.

Call `configure_logging(log_dir=None, *, enable_file_logging=True, level="DEBUG", colorize=True)` explicitly to attach these sinks:

- Standard error (`sys.stderr`): configured `level`, optional colorization.
- `<log_dir>/app_{time:YYYY-MM-DD}.log`: `10 MB` rotation, `30 days` retention, UTF-8 encoding.
- `<log_dir>/structured_{time:YYYY-MM-DD}.jsonl`: serialized JSONL capturing only records with `"payload"` in `record["extra"]`.

### `schemas.py`

`schemas.py` is the central Pydantic V2 schema library shared by configuration, legacy IB and Alpaca historical bar tasks, Nautilus identifiers, and backtesting presets.

| Family | Key models |
|---|---|
| Environment and infrastructure | `AlpacaConfig`, `MarketDataConfig`, `DataAuditConfig`, `PostgresConfig`, `ProjectConfig`, `NautilusConfig`, `VenueEnvConfig`, `SymbolInfo` |
| IBKR (legacy historical tasks) | `IBInfo`, `IBConnectionPoolInfo`, `IBConnectionInfo`, `IBHistoricalBarRequest`, `HistoricalBarBase`, `HistoricalBarTask`, `HistoricalBarRequest`, `HistoricalBar`, `IbkrBar`, `USStockDefault` |
| Watchlist and filter DSL | `Field`, `Operator`, `UniversalStockPoolCondition` |
| Nautilus identifiers | `NautilusEquityTask`, `NautilusInstrumentId`, `NautilusBarType`, `build_bar_type_str()` |
| Backtesting and presets | `DataConfig`, `VenueConfig`, `SessionConfig`, `ManagerConfig`, `CatalogConfig`, `BacktestingConfig`, `SweepConfig`, `VenuePreset`, `ManagerPreset`, `BarPreset`, `CatalogPreset`, `WarmupDataDatetimeDeltaPreset`, `BacktestingPreset` |

### `util.py`

`util.py` contains shared runtime helpers used across ingestion, orchestration, and analysis.

| Symbol | Purpose |
|---|---|
| `PacingController` | Thread-safe monotonic cooldown gate (`acquire()`, `reset()`, `remaining`, `ready`) |
| `RequestIdManager` | Thread-safe monotonically increasing integer ID allocator |
| `find_files(root_dir, pattern)` | Iterative stack-based regex file finder that skips missing or unreadable directories |
| `load_class_from_path(path)` | Imports `"module.path:ClassName"` through `importlib` |
| `enum_value_factory(items)` | Unwraps `Enum` values to `.value` for dictionary serialization |
| `PydanticModelPandasDataframeTransformer` | Bidirectional conversion between Pydantic V2 models (including computed fields) and Pandas DataFrames with nullable dtype mapping |

### `protocols/provider.py`

`protocols/provider.py` defines `typing.Protocol` interfaces that decouple domain classes from concrete NautilusTrader strategy and actor instances. Unit tests can pass lightweight doubles without starting an engine.

- `AccountInfoProvider`: `balance_total(currency) -> Money | None`
- `ClockProvider`: `utc_now() -> datetime.datetime`
- `OrderFactoryMethodProvider`: `market(...)`, `stop_market(...)`
- `CacheInfoProvider`: `bars(...)`, `instrument(...)`, `positions_open(...)`, `positions_closed()`, `orders_open(...)`, `orders_inflight(...)`

### `mixin/mixin.py`

- `DailyResetMixin`: callback registration pattern (`_init_daily_reset()`, `_register_daily_reset(cb)`) so actors and strategies can reset intraday managers at session rollover.

## Related documentation

- System overview and ER diagrams: [architecture.md](architecture.md)
- Root entrypoints and file connections: [modules/root_entrypoints.md](modules/root_entrypoints.md)
