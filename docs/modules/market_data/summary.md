# Module: `market_data/summary/`

## Purpose

The `market_data/summary/` subpackage provides a pluggable, multi-timezone, incremental monthly summarization framework over canonical UTC raw bar files (`1Sec` and `1Min`), plus a pure-Python streaming universe screener and discovery engine. It aggregates UTC raw bars into 12 canonical summary timeframes across any valid IANA market timezone in a single read pass per raw source, writes Parquet files under `<summary_dir>/<tz_slug>/<timeframe>/<YYYY>-<MM>.parquet`, and tracks built-month metadata (`timezone`, `timeframe`, `source_timeframe`, `symbol_count`, `row_count`, and market-local + UTC month bounds) in `market_data.summary_index` and `market_data.summary_symbols`.

## Files Inventory

| File | Role | Key Symbols |
|---|---|---|
| `market_data/summary/__init__.py` | Lightweight public package exports (omits `runner` to keep `python -m market_data.summary.runner` warning-free) | `BAR_SUMMARY_ARROW_SCHEMA`, `MarketBarSummaryBundle`, `SummaryTimeframe`, `SUMMARY_TIMEFRAMES`, `resolve_market_timezone`, `SummaryIndexRepository`, etc. |
| `market_data/summary/timeframes.py` | Single source of truth for canonical raw/summary timeframes, case-insensitive alias normalization, metadata specs, and strict raw-to-summary lineage validation | `RawTimeframe`, `SummaryTimeframe`, `RAW_TIMEFRAMES`, `SUMMARY_TIMEFRAMES`, `RAW_TO_SUMMARY_TIMEFRAMES`, `TimeframeSpec`, `SummaryAssignment`, `normalize_raw_timeframe()`, `normalize_summary_timeframe()`, `validate_summary_assignment()`, `resolve_summary_assignments()` |
| `market_data/summary/timezones.py` | Canonical IANA timezone <-> human-readable folder slug normalization, alias resolution, and DST-aware local-to-UTC conversion | `DEFAULT_MARKET_TIMEZONE`, `DEFAULT_TIMEZONE_SLUG`, `CURATED_TIMEZONES`, `MarketTimezoneInfo`, `normalize_market_timezone()`, `timezone_to_slug()`, `slug_to_timezone()`, `timezone_display_label()`, `resolve_market_timezone()`, `local_datetime_to_naive_utc()` |
| `market_data/summary/protocol.py` | Summary job protocols, canonical 16-column Arrow schema (`started_at_local`/`ended_at_local` + `started_at_utc`/`ended_at_utc`), and atomic Zstd Parquet writer | `BAR_SUMMARY_ARROW_SCHEMA`, `empty_bar_summary_table()`, `MonthSummaryContext`, `SummaryJobOutput`, `SummaryJob`, `MultiOutputSummaryJob`, `write_parquet_atomic()` |
| `market_data/summary/repository.py` | Timezone-scoped parameterized Postgres CRUD for `market_data.summary_index` and `market_data.summary_symbols` | `SummaryIndexRepository` |
| `market_data/summary/bar_aggregator.py` | Multi-timezone contiguous calendar session segmentation, vectorized sub-minute/intraday/daily/weekly/monthly aggregation, prior-month spillover reader, and single-pass bundle | `CalendarMonthSegments`, `CalendarWeekSpec`, `build_calendar_month_segments()`, `build_calendar_month_weeks()`, `build_calendar_week_segments()`, `local_month_bounds()`, `aggregate_symbol_bars()`, `read_symbol_month_window()`, `MarketBarSummaryBundle`, `ETBarSummaryBundle` |
| `market_data/summary/runner.py` | Multi-source, multi-timezone incremental monthly orchestrator, per-job watermark staleness checks (including `1Week` prior-month dependencies), and CLI entrypoint | `ResolvedSummaryPlan`, `parse_assign_spec()`, `resolve_cli_summary_plan()`, `MarketDataSummaryRunner`, `run_market_data_summary()`, `main()` |
| `market_data/summary/screener.py` | Multi-timezone summary Parquet discovery, DST-safe `started_at_utc` sidecar joins, legacy `started_at_et` read fallback, and streaming universe screener | `discover_summary_timezones()`, `discover_summary_months()`, `sidecar_path()`, `read_month_with_sidecar()`, `aggregate_screener_universe()`, `run_screener()` |
| `market_data/summary/screener_models.py` | Frozen Pydantic V2 DTOs for discovery and screening (`timezone` + all 12 `SummaryTimeframe` values with alias normalization) | `SummaryMonthMeta`, `SummaryMonthDetail`, `ScreenerFilterSpec`, `ScreenerSymbolRow`, `ScreenerResult` |

---

## Canonical Timeframes, Lineage & Timezone Contract

- **Explicit UTC Raw-Data Invariant**: All raw bar inputs (`1Tick`, `1Sec`, `1Min`) are strictly canonical UTC timestamps.
- **Strict Raw-to-Summary Rules (No Chaining, Fail Fast)**:
  - `1Tick` → `()` *(registered raw source with empty allowed-summary set; summary assignments fail fast)*
  - `1Sec` → `5Sec`, `10Sec`, `15Sec`, `30Sec`
  - `1Min` → `5Min`, `10Min`, `15Min`, `30Min`, `1Hour`, `1Day`, `1Week`, `1Month`
  - Summary-to-summary chaining (e.g., `5Min -> 1Hour`) and cross-source mismatches (e.g., `1Sec -> 5Min`, `1Min -> 5Sec`) raise `ValueError` immediately at config, CLI, and runner boundaries.
  - Case-insensitive aliases are normalized on input (e.g., `1s`→`1Sec`, `5s`→`5Sec`, `1m`→`1Min`, `5m`→`5Min`, `1h`/`1hr`→`1Hour`, `1d`→`1Day`, `1w`/`1wk`→`1Week`, `1mo`/`1mon`→`1Month`).
- **Curated Market Timezone Slugs & Extensible IANA Support**:
  - `new_york` ↔ `America/New_York` *(default; aliases: `et`, `us_eastern`, `ny`)*
  - `tokyo` ↔ `Asia/Tokyo` *(aliases: `jst`, `jp`)*
  - `taipei` ↔ `Asia/Taipei` *(aliases: `tpe`, `tw`)*
  - `hong_kong` ↔ `Asia/Hong_Kong` *(aliases: `hkt`, `hk`)*
  - `london` ↔ `Europe/London` *(aliases: `uk`, `lon`)*
  - `utc` ↔ `UTC` *(aliases: `gmt`, `z`)*
  - Any other valid `zoneinfo.ZoneInfo` IANA timezone (e.g., `America/Chicago`, `Europe/Berlin`) is accepted with a reversible filesystem-safe slug (`america__chicago`, `europe__berlin`). Invalid timezones fail fast.

---

## Storage Layout, Sessions, `1Week`/`1Month` & Postgres Schema

- **Output directory layout**:
  - Base summaries: `<summary_dir>/<tz_slug>/<timeframe>/<YYYY>-<MM>.parquet` (e.g., `summary/new_york/1Day/2024-01.parquet`, `summary/tokyo/1Day/2024-01.parquet`).
  - Optional indicator sidecars: `<summary_dir>/<tz_slug>/indicators_<timeframe>/<YYYY>-<MM>.parquet`.
  - Readers automatically fall back to legacy flat `<summary_dir>/<timeframe>/` for `America/New_York` and map legacy `started_at_et`/`ended_at_et` columns in memory to `started_at_local`/`ended_at_local`.
- **Parquet schema (`BAR_SUMMARY_ARROW_SCHEMA`, Zstd compressed, sorted by `symbol, date, started_at_utc, session`)**:
  - `symbol` (`string`), `date` (`date32`)
  - `started_at_local`, `ended_at_local` (`timestamp[us]`, naive market-local wall-clock)
  - `started_at_utc`, `ended_at_utc` (`timestamp[us]`, naive UTC)
  - `session` (`string`: `overnight`, `pre`, `rth`, `post`)
  - `open`, `high`, `low`, `close`, `volume`, `vwap` *(nullable when `volume == 0`)*, `dollar_volume` (`float64`), `trade_count` (`int64`), `bar_count` (`int32`).
- **Sidecar join keys**:
  - Sub-minute (`5Sec..30Sec`) and intraday (`5Min..30Min`, `1Hour`): `["symbol", "started_at_utc", "session"]` (DST fall-back collision-free).
  - Daily / weekly / monthly (`1Day`, `1Week`, `1Month`): `["symbol", "date", "session"]`.
- **Calendar-aware `1Week` (zero look-ahead) & `1Month`**:
  - `1Week`: Groups market-local trading days by ISO week `(iso_year, iso_week)` and assigns each week **exclusively** to the `(year, month)` of its last trading day (`week_end_date`). Cross-month weeks (e.g., Mon Jan 29 – Fri Feb 2, 2024) are excluded from January and built completely in February by peeking into prior-month raw files. Re-auditing prior-month raw files automatically invalidates affected `1Week` watermarks.
  - `1Month`: Aggregates all trading days in `(year, month)` per session with `date = last_trading_day_of_month`.
- **Postgres tables (idempotently migrated in `market_data/db/init.sql`, defaulting existing rows to `'America/New_York'`)**:
  - `market_data.market_calendar`: `PRIMARY KEY (timezone, date)`.
  - `market_data.summary_index`: `PRIMARY KEY (timezone, timeframe, year, month)` with `source_timeframe`, `started_at_local`/`ended_at_local`, `started_at_utc`/`ended_at_utc`, watermarks, and row/symbol counts.
  - `market_data.summary_symbols`: `PRIMARY KEY (timezone, timeframe, year, month, symbol)` with `ON DELETE CASCADE` FK to `summary_index (timezone, timeframe, year, month)`.

---

## Configuration (`env/config.toml`) & CLI Usage

Optional `[market-data.summary]` section (defaults to `America/New_York` and `1Min -> ["1Hour", "1Day"]` when omitted):

```toml
[market-data.summary]
market_timezone = "America/New_York"

[market-data.summary.assignments]
1Sec = ["5Sec", "15Sec"]
1Min = ["5Min", "15Min", "1Hour", "1Day", "1Week", "1Month"]
```

```bash
# Run configured [market-data.summary] timezone and assignments
python -m market_data.summary.runner --workers 4

# Override timezone and raw-to-summary assignments via CLI
python -m market_data.summary.runner \
  --timezone tokyo \
  --assign 1Min=5Min,1Hour,1Day,1Week,1Month \
  --start-ym 2024-01 --end-ym 2024-12

# Multi-source run (1Sec + 1Min) into a scratch directory without Postgres index writes
python -m market_data.summary.runner \
  --timezone America/New_York \
  --assign 1Sec=5Sec,15Sec \
  --assign 1Min=5Min,1Hour,1Day,1Week \
  --summary-dir /tmp/test_summary

# Legacy --timeframe / --jobs flags (mutually exclusive with --assign)
python -m market_data.summary.runner --timeframe 1Min --jobs 1Hour 1Day

# Startup hook with optional overrides
python startup.py --run-summary --summary-timezone new_york --summary-assign 1Min=1Hour,1Day
```

---

## Related Documentation
- System architecture & `summary_index` ER schema: [architecture.md](../../architecture.md)
- Startup pipeline: [startup_pipeline.md](../../startup_pipeline.md)
- Database layer: [db.md](db.md)
- Read-only GUI explorer (`/summary`): [gui_viewer.md](../../gui_viewer.md) & [gui.md](../gui.md)
