# Mission & Preset Refactor (`mission/`, `preset/`)

Phase 2 integrates `MissionManager` and `MissionConfigBuilder` with the `market_data/provider/` layer, replacing legacy `_missions/*.parquet` symbol discovery and slow `ParquetDataCatalog.bars()` calls while keeping backwards-compatible fallbacks.

## New Mission Initialization Flow

```mermaid
flowchart TD
    PR["PresetRegistry & PresetRepository\n(presets.parquet; catalog_path from NAUTILUS_CONFIG)"] --> MM["MissionManager\n(mission/manager.py)"]
    UNI["UniverseProvider\n(PostgresUniverseProvider / StaticUniverseProvider)"] --> MM
    CAL["TradingCalendarService\n(market_data/provider/calendar.py)"] --> MM

    MM --> WF["_generate_walk_forward_windows()\n_to_datetime_range() -> resolve_trading_window_utc()\n(fallback: 00:00:00..23:59:59)"]
    WF --> SYM["_get_symbols(start_dt, end_dt)\n-> universe_provider.get_symbols()\n(fallback: legacy DuckDB _missions/*.parquet)"]
    SYM --> MF[("missions.parquet\n(IS rows + OOS placeholder rows)")]

    MF --> MI["get_mission_configs() / get_debug_mission_configs()\n-> MissionInbound"]
    MI --> MB["MissionConfigBuilder\n(mission/builder.py)"]
    CAL --> MB
    LOAD["CatalogBarLoader\n(market_data/provider/catalog_loader.py)"] --> MB

    MB --> WU["_resolve_warmup_start_datetime()\nshift_trading_days() when calendar_service set"]
    MB --> CC["_build_catalog_config(..., symbol_size=None)\n(deduplicated full & debug paths)\n-> loader.load(instrument_ids, bar_types, start, end)"]
    MB --> FM["FillModel\n(prob_slippage fixed from prob_fill_on_limit)"]
    WU --> MO["MissionOutbound"]
    CC --> MO
    FM --> MO
    MM -. "update_mission_status()\nSQL-safe quote escaping + con.close()" .-> MF
```

## Key Changes

| File | Change |
|---|---|
| `mission/manager.py` | Accepts `universe_provider` & `calendar_service`; `_to_datetime_range()` resolves UTC trading windows; `_get_symbols(start, end)` delegates to `UniverseProvider`; `update_mission_status()` escapes quotes in file paths and closes DuckDB connection. |
| `mission/builder.py` | Accepts `catalog_loader` & `calendar_service`; merges `_build_catalog_config()` & `_debug_build_catalog_config()`; resolves day-based warmup deltas via `shift_trading_days()`; fixes `FillModel(prob_slippage=preset.prob_slippage)`. |
| `preset/presets/consolidation_and_breakout_example.py` | Replaces hardcoded `/Volumes/backtesting_main/catalog` with `NAUTILUS_CONFIG.catalog_path`. |
| `tests/backtesting/test_mission_refactor.py` | End-to-end unit test using `StaticUniverseProvider`, `TradingCalendarService`, and `CatalogBarLoader` against a temporary Nautilus catalog. |

## Verification

```bash
python -m unittest tests/backtesting/test_mission_refactor.py -v
```
