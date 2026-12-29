# Module: `market_data/summary/`

## Purpose

The `market_data/summary/` subpackage provides a pluggable, incremental monthly summarization framework over audited raw `1Min` bar files. Its first built-in bundle (`ETBarSummaryBundle`) aggregates audited `1Min` bars into consolidated **1-Hour (`1Hour`)** and **1-Day (`1Day`)** Parquet summaries in `America/New_York` (ET) in a single read pass per month, tracking built-month metadata (`symbol_count`, `row_count`, and exact ET + DST-adjusted UTC month bounds) in `market_data.summary_index`, plus per-symbol membership in `market_data.summary_symbols`.

## Files Inventory

| File | Role | Key Symbols |
|---|---|---|
| `market_data/summary/__init__.py` | Lightweight public package exports (omits `runner` to keep `python -m market_data.summary.runner` warning-free) | `BAR_SUMMARY_ARROW_SCHEMA`, `ETBarSummaryBundle`, `SummaryIndexRepository`, etc. |
| `market_data/summary/protocol.py` | Summary job protocols, canonical Arrow schema, and atomic Zstd Parquet writer | `ET_TIMEZONE`, `BAR_SUMMARY_ARROW_SCHEMA`, `empty_bar_summary_table()`, `MonthSummaryContext`, `SummaryJobOutput`, `SummaryJob`, `MultiOutputSummaryJob`, `write_parquet_atomic()` |
| `market_data/summary/repository.py` | Parameterized Postgres CRUD for `market_data.summary_index` and `market_data.summary_symbols` (atomic upsert + per-symbol membership sync) | `SummaryIndexRepository` |
| `market_data/summary/bar_aggregator.py` | Contiguous calendar session segmentation, vectorized ET 1-Hour / 1-Day aggregation, UTC-month boundary spillover reader, and single-pass bundle | `JOB_BAR_1HOUR_ET`, `JOB_BAR_1DAY_ET`, `CalendarMonthSegments`, `build_calendar_month_segments()`, `aggregate_symbol_bars()`, `read_symbol_month_window()`, `ETBarSummaryBundle`, `Bar1HourETJob`, `Bar1DayETJob` |
| `market_data/summary/runner.py` | Incremental monthly orchestrator, watermark staleness checks, programmatic helper, and CLI entrypoint | `DEFAULT_SUMMARY_JOBS`, `parse_year_month()`, `MarketDataSummaryRunner`, `run_market_data_summary()`, `main()` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        CLI["python -m market_data.summary.runner"]
        START["market_data/startup.py (--run-summary)"]
        TST["tests/market_data/test_summary.py"]
    end

    subgraph Sum["market_data/summary/"]
        RUN["runner.py"]
        AGG["bar_aggregator.py"]
        PROTO["protocol.py"]
        REPO["repository.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CFG["config.py (MARKET_DATA_CONFIG, POSTGRES_CONFIG)"]
        DR["market_data/data/repository.py (BarIndexRepository)"]
        CALR["market_data/calendar/repository.py (MarketCalendarRepository)"]
        CALP["market_data/provider/calendar.py (et_datetime_to_naive_utc)"]
        DB["market_data/db/ (DatabasePool, init_schema)"]
        SCH["market_data/schemas.py"]
    end

    CLI --> RUN
    START --> RUN
    TST --> RUN
    TST --> AGG
    TST --> REPO
    RUN --> AGG
    RUN --> PROTO
    RUN --> REPO
    RUN --> CFG
    RUN --> DR
    RUN --> CALR
    RUN --> DB
    RUN --> SCH
    AGG --> PROTO
    AGG --> CALP
    AGG --> SCH
    REPO --> DB
    REPO --> SCH
```

---

## Storage Layout, Sessions & ET Bucketing Rules

- **Output directory:** `<MarketDataConfig.resolved_summary_directory>/<timeframe>/YYYY-MM.parquet` (defaults to `/Volumes/backtesting_main/summary/1Hour/YYYY-MM.parquet` and `/Volumes/backtesting_main/summary/1Day/YYYY-MM.parquet`; overridable via `[market-data].summary_directory` in `env/config.toml` or `--summary-dir`). Passing a custom `--summary-dir` that differs from the configured default automatically skips Postgres `summary_index` / `summary_symbols` reads and writes so scratch runs never pollute production metadata.
- **Parquet schema (`BAR_SUMMARY_ARROW_SCHEMA`, Zstd compressed, sorted by `symbol, date, started_at_utc, session`):**
  - `symbol` (`string`), `date` (`date32`)
  - `started_at_et`, `ended_at_et` (`timestamp[us]`, naive US/Eastern wall-clock without timezone metadata)
  - `started_at_utc`, `ended_at_utc` (`timestamp[us]`, naive UTC without timezone metadata)
  - `session` (`string`)
  - `open`, `high`, `low`, `close`, `volume`, `vwap` *(nullable when `volume == 0`)*, `dollar_volume` (`float64`)
  - `trade_count` (`int64`), `bar_count` (`int32`)
  - Dollar volume & VWAP: `bar_dv = volume * coalesce(vwap, close)`; `dollar_volume = sum(bar_dv)`; `vwap = dollar_volume / volume`.
- **Calendar-driven sessions (`MarketSession`):** Every trading day `d_i` in `market_data.market_calendar` owns four contiguous, gapless UTC segments:
  1. `overnight`: `[prev_session_close_utc(d_{i-1}), session_open_utc(d_i))` — attributes `20:00–23:59 ET` and weekend/holiday prints to the **next trading day** (`overnight → pre → rth → post`).
  2. `pre`: `[session_open_utc(d_i), open_utc(d_i))` (`04:00–09:30 ET`)
  3. `rth`: `[open_utc(d_i), close_utc(d_i))` (`09:30–16:00 ET`, or `09:30–13:00 ET` on early-close days)
  4. `post`: `[close_utc(d_i), session_close_utc(d_i))` (`16:00–20:00 ET`, or `13:00–20:00 ET` on early-close days)
- **Session-pure 1-Hour alignment:** Floors in UTC to whole hours (exact for `America/New_York` `-05:00` / `-04:00` offsets while keeping DST fall-back `01:00–02:00` hours distinct) and clamps to session bounds (`pre` ends `09:00–09:30`, `rth` starts `09:30–10:00`).
- **UTC-to-ET month boundary spillover:** When an ET month's UTC window crosses UTC month boundaries (e.g., month-end `post` `19:00–20:00 ET` stored in `M+1`'s raw UTC file, or month-start `overnight` stored in `M-1`'s raw UTC file), the reader uses PyArrow predicate pushdown to pull only the boundary timestamps from adjacent months.
- **Postgres index (`market_data.summary_index`) & symbol mapping (`market_data.summary_symbols`):**
  - `market_data.summary_index`: Primary key `(timeframe, year, month)`, storing only built (non-empty) months (mirroring `bar_index`): exact ET calendar month bounds (`started_at_et = YYYY-MM-01 00:00:00`, `ended_at_et = next-month 00:00:00`) and matching DST-adjusted naive UTC bounds (`started_at_utc`, `ended_at_utc`), `output_file_path`, `source_file_count`, `source_max_audited_at`, `row_count`, `symbol_count`, `built_at`, and `updated_at`.
  - `market_data.summary_symbols`: Primary key `(timeframe, year, month, symbol)` with `FOREIGN KEY (timeframe, year, month) REFERENCES market_data.summary_index (timeframe, year, month) ON DELETE CASCADE` plus indexes on `(year, month)` and `(symbol, timeframe, year, month)`. Records every symbol included in a monthly summary file alongside its `row_count` and `updated_at`, replaced atomically in the same transaction as `summary_index`.
  - **Incremental skip & protection rules:**
    - Unfiltered re-runs skip a month (`skipped_up_to_date`) when `source_file_count`, `source_max_audited_at`, and the on-disk Parquet file are unchanged unless `--force` is set.
    - Subset runs (`--symbols`, `--exchanges`, `--statuses`) never skip as up-to-date, and protect larger existing months (`existing.symbol_count > subset_symbol_count`, returning `skipped_protected`) unless `--force` is passed.
    - Empty or failed months are reported in `SummaryRunReport` without writing incomplete or error rows to Postgres.

---

## CLI Usage

```bash
# Incremental build of both 1Hour and 1Day across all audited 1Min months
python -m market_data.summary.runner --workers 4

# Build a specific date range or subset of timeframes
python -m market_data.summary.runner --start-ym 2024-01 --end-ym 2024-12 --jobs 1Day

# Dry-run or scratch output on specific symbols without modifying Postgres index
python -m market_data.summary.runner --start-ym 2024-03 --end-ym 2024-03 --symbols AAPL MSFT --dry-run
python -m market_data.summary.runner --start-ym 2024-03 --end-ym 2024-03 --symbols AAPL --summary-dir /tmp/test_summary

# Optional startup hook
python startup.py --run-summary
```

---

## Related Documentation
- System architecture & `summary_index` ER schema: [architecture.md](../../architecture.md)
- Startup pipeline: [startup_pipeline.md](../../startup_pipeline.md)
- Database layer: [db.md](db.md)
- Read-only GUI explorer (`/summary`): [gui_viewer.md](../../gui_viewer.md) & [gui.md](../gui.md)
