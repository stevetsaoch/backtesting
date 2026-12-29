# Module: `market_data/summary/`

## Purpose

The `market_data/summary/` subpackage provides a pluggable, incremental monthly summarization framework over audited raw `1Min` bar files. Its first built-in bundle (`ETBarSummaryBundle`) aggregates audited `1Min` bars into consolidated **1-Hour (`bar_1hour_et`)** and **1-Day (`bar_1day_et`)** Parquet summaries in `America/New_York` (ET) in a single read pass per month, tracking execution metadata and UTC coverage bounds in `market_data.summary_index`.

## Files Inventory

| File | Role | Key Symbols |
|---|---|---|
| `market_data/summary/__init__.py` | Lightweight public package exports (omits `runner` to keep `python -m market_data.summary.runner` warning-free) | `BAR_SUMMARY_ARROW_SCHEMA`, `ETBarSummaryBundle`, `SummaryIndexRepository`, etc. |
| `market_data/summary/protocol.py` | Summary job protocols, canonical Arrow schema, and atomic Zstd Parquet writer | `ET_TIMEZONE`, `BAR_SUMMARY_ARROW_SCHEMA`, `empty_bar_summary_table()`, `MonthSummaryContext`, `SummaryJobOutput`, `SummaryJob`, `MultiOutputSummaryJob`, `write_parquet_atomic()` |
| `market_data/summary/repository.py` | Parameterized Postgres CRUD for `market_data.summary_index` (stores naive UTC `started_at_utc` / `ended_at_utc`) | `SummaryIndexRepository` |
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

- **Output directory:** `<MarketDataConfig.resolved_summary_directory>/<summary_name>/YYYY-MM.parquet` (defaults to `/Volumes/backtesting_main/summary/bar_1hour_et/YYYY-MM.parquet` and `/Volumes/backtesting_main/summary/bar_1day_et/YYYY-MM.parquet`; overridable via `[market-data].summary_directory` in `env/config.toml` or `--summary-dir`).
- **Parquet schema (`BAR_SUMMARY_ARROW_SCHEMA`, Zstd compressed, sorted by `symbol, trading_date, bar_start, session`):**
  - `symbol` (`string`), `trading_date` (`date32`), `bar_start` / `bar_end` (`timestamp[us, tz=America/New_York]`), `session` (`string`)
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
- **Postgres index (`market_data.summary_index`):** Primary key `(summary_name, year, month)`, storing `status`, naive UTC `started_at_utc` & `ended_at_utc`, `output_file_path`, `source_file_count`, `source_max_audited_at`, `row_count`, `symbol_count`, `error_message`, `built_at`, and `updated_at`. Re-runs skip months whose audited source count, max `audited_at`, and output Parquet file are unchanged unless `--force` is set.

---

## CLI Usage

```bash
# Incremental build of both bar_1hour_et and bar_1day_et across all audited 1Min months
python -m market_data.summary.runner --workers 4

# Build a specific date range or subset of jobs
python -m market_data.summary.runner --start-ym 2024-01 --end-ym 2024-12 --jobs bar_1day_et

# Dry-run on specific symbols without writing Parquet or updating Postgres
python -m market_data.summary.runner --start-ym 2024-03 --end-ym 2024-03 --symbols AAPL MSFT --dry-run

# Optional startup hook
python startup.py --run-summary
```

---

## Related Documentation
- System architecture & `summary_index` ER schema: [architecture.md](../../architecture.md)
- Startup pipeline: [startup_pipeline.md](../../startup_pipeline.md)
- Database layer: [db.md](db.md)
