# Market Data Provider Layer (`market_data/provider/`)

Phase 1 integration layer that bridges the PostgreSQL-backed `market_data` service and Nautilus Parquet catalog to the backtesting engine through clean, read-only, protocol-driven adapters.

## Feature Process Diagram

```mermaid
flowchart TD
    subgraph PG["PostgreSQL (market_data.*)"]
        T_CAL[("market_calendar\n(ET + UTC, early close)")]
        T_AST[("assets\n(exchange, status, class)")]
        T_NBI[("nautilus_bar_index\n(status per symbol-month)")]
        T_CA[("corporate_actions\n((id, symbol) + JSONB)")]
    end

    subgraph Provider["market_data/provider/"]
        CAL["TradingCalendarService\ncalendar.py\n(cached range, DST-safe ET↔UTC,\nshift_trading_days, early-close clamp)"]
        CA["CorporateActionIndex\ncorporate_actions.py\n(range query & symbol grouping)"]
        UNI["UniverseProvider\nuniverse.py\n• PostgresUniverseProvider\n• StaticUniverseProvider"]
        LOAD["CatalogBarLoader\ncatalog_loader.py\n• verify_coverage()\n• filename interval pruning\n• vectorized 128-bit fixed-point decode\n• Bar.from_raw_arrays_to_list()"]
    end

    CAT[("Nautilus Parquet Catalog\ndata/bar/&lt;bar_type&gt;/*.parquet\ndata/equity/&lt;instrument_id&gt;/*.parquet")]
    BT["Backtesting Consumers\n(MissionManager, MissionConfigBuilder,\nRunner, Validator, Composer, Evaluator)"]

    T_CAL --> CAL
    T_CA --> CA
    T_AST --> UNI
    T_NBI --> UNI
    CA -. "optional exclusion\nby action_types" .-> UNI
    T_NBI --> LOAD
    CAT --> LOAD

    CAL --> BT
    UNI --> BT
    LOAD --> BT
```

## Module Reference

| Module | Public API | Responsibility |
|---|---|---|
| `market_data/provider/calendar.py` | `TradingCalendarService`, `MarketSessionWindow`, `et_datetime_to_naive_utc`, `utc_to_ny_time`, `next_et_time_utc` | Cached trading-day queries, DST-aware ET to UTC conversion and next-ET scheduling, early-close detection and clamping, and trading-day shifting for warmup windows (logs a warning when falling back to calendar days). |
| `market_data/provider/corporate_actions.py` | `CorporateActionIndex` | Batched window queries over `CorporateActionsRepository.get_by_symbols_in_range()` grouped by symbol. |
| `market_data/provider/universe.py` | `UniverseProvider`, `PostgresUniverseProvider`, `StaticUniverseProvider`, `iter_year_months` | Resolves tradable symbols with verified `nautilus_bar_index` status (`transformed`, `audited_match`, `replaced`) and optional corporate-action exclusion. |
| `market_data/provider/catalog_loader.py` | `CatalogBarLoader`, `CatalogLoadResult`, `CatalogCoverageError` | Checks `nautilus_bar_index` coverage (warn or raise), prunes catalog parquet files by filename interval, decodes 128-bit fixed-point OHLCV columns via NumPy/PyArrow, and returns sorted Nautilus `Bar` objects. |

## Verification

```bash
python -m unittest tests/market_data/test_provider.py tests/market_data/test_catalog_transformer.py tests/gui/test_gui_core.py -v
```
