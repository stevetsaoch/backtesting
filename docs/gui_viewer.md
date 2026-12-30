# NiceGUI Viewer, Events & Summary Dashboard (`launch_gui.py`, `gui/`)

The `gui/` package is a read-only local web application built with **NiceGUI** and **Plotly**. Routes `/`, `/events`, and `/summary` are 100% Postgres-independent; `/data` uses an optional strictly read-only Postgres connection with graceful offline disk fallback. The four pages share the **Precision Observatory** dark theme (`gui/components/nav.py` + `gui/components/ui_helpers.py`):

1. **`/`: Candle & Volume Viewer**: inspects OHLCV candlesticks and volume directly from a Nautilus `ParquetDataCatalog` (supports URL deep-links `/?symbol=<SYM>&start=<YYYY-MM-DD>&end=<YYYY-MM-DD>`).
2. **`/events`: Run Review Dashboard**: inspects backtesting event streams, opportunity funnel totals, order summaries, and connected order-to-position lifetime timelines.
3. **`/summary`: Market Data Summary & Universe Sandbox**: inspects `1Day` and `1Hour` ET summary Parquet files across three tabs: **Coverage & Health** (Year × Month heatmap + cached symbol/session audit), **Universe Screener** (streaming multi-month coarse pre-filter sandbox with Filter Funnel, WebGL Pass/Fail scatter, and JSON/CSV export), and **Symbol Inspector** (OHLCV + pluggable VWAP/SMA/EMA overlays with automatic prior-month warm-up, Combined Daily vs. Per-Session mode, switchable sub-panes, and deep-link to `/`).
4. **`/data`: Assets & Data File Status**: inspects `market_data.assets`, `market_data.symbol_audit_state`, `market_data.bar_index`, and `market_data.nautilus_bar_index` via optional read-only Postgres (`default_transaction_read_only=on`, `connect_timeout=2s`, `statement_timeout=10000ms`) with a graceful 1.5s time-bounded `os.scandir` **DB Offline (Disk Only)** fallback and on-demand disk verification. Uses SQL-side KPI rollups, two-stage server-side pagination (200 rows/page with `Prev`/`Next` controls), lazy **Raw Files** tab loading, and async single-symbol drill-down queries.

---

## Three-Page Architecture

```mermaid
flowchart TD
    CLI["python launch_gui.py\n--catalog | --events-dir | --summary-dir | --host | --port"] --> SET["gui/settings.py\n(defensive env/config.toml fallback)"]
    SET --> UI["gui/app.py\nbuild_ui(settings)"]
    UI --> NAV["gui/components/nav.py\napply_viewer_theme() | render_top_nav()"]

    NAV --> P1["/ Candle & Volume Viewer\nViewerState (gui/app.py)"]
    P1 --> DISC["gui/discovery.py\nlist_bar_types() | filter_symbols()"]
    P1 --> BL["gui/bar_loader.py\nload_bars_df() | filter_session_df()\n(uses market_data.catalog_codec)"]
    DISC --> CAT[("Nautilus ParquetDataCatalog")]
    BL --> CAT
    BL --> PC["gui/components/plotly_chart.py\nbuild_plotly_figure()"]

    NAV --> P2["/events Run Review Dashboard\nEventsState (gui/events_page.py)"]
    P2 --> EL["gui/event_loader.py\ndiscover_missions() | load_mission_events()\nbuild_order_summaries()\nbuild_connected_lifecycle_steps()"]
    EL --> RDR["event/reader.py (EventReader)"]
    RDR --> EVT[("Per-run events/*.parquet")]
    EL --> EF["gui/components/event_funnel.py\nbuild_event_funnel_figure()"]
    EL --> OL["gui/components/order_lifetime.py\nbuild_order_lifetime_figure()"]
    P2 --> ED["gui/components/event_detail_dialog.py\nEventDetailDialog"]

    NAV --> P3["/summary Summary & Universe Sandbox\nSummaryPageState (gui/summary_page.py)"]
    P3 --> SL["gui/summary_loader.py\ndiscover_summary_months() | inspect_summary_month()\naggregate_screener_universe() | apply_screener_filters()\nload_symbol_summary()"]
    SL --> SI["gui/summary_indicators.py\nSUMMARY_INDICATOR_REGISTRY\n(VWAP, SMA, EMA + pluggable hooks)"]
    SL --> SUM[("summary/{1Day,1Hour}/YYYY-MM.parquet\n+ optional indicators_<tf>/ sidecars")]
    SL --> SC["gui/components/summary_charts.py\nheatmap | funnel | scattergl | symbol chart"]
    P3 -. "deep-link /?symbol=&start=&end=" .-> P1
```

---

## Module Breakdown

| File | Responsibility | Key Symbols |
|---|---|---|
| `launch_gui.py` | CLI entrypoint parsing `--catalog`, `--events-dir`, `--summary-dir`, `--host`, `--port` and starting NiceGUI | `parse_args()`, `main()` |
| `gui/settings.py` | Defensive settings loader; resolves catalog, events, and `[market-data]` summary directory even when `env/config.toml` is missing | `DEFAULT_SUMMARY_DIR`, `GuiSettings`, `load_settings()` |
| `gui/models.py` | Typed Pydantic V2 DTOs for `/`, `/events`, and `/summary` | `BarTypeRef`, `IndicatorSeries`, `FilterRule`, `MissionRef`, `OrderSummary`, `TradePositionSpan`, `SummaryMonthMeta`, `SummaryMonthDetail`, `ScreenerFilterSpec`, `ScreenerSymbolRow`, `ScreenerResult` |
| `gui/discovery.py` | Cached Nautilus catalog bar-type discovery & symbol filtering | `clear_bar_types_cache()`, `parse_instrument_symbol()`, `list_bar_types()`, `filter_symbols()` |
| `gui/bar_loader.py` | Fast PyArrow bar loader with filename interval pruning (`catalog_codec.py`), vectorized fixed-point decode, and in-memory `RTH ↔ ETH` filtering | `load_bars_df()`, `filter_session_df()` |
| `gui/event_loader.py` | Thin facade re-exporting `gui/events/` loaders, formatters, filters, and order lifecycle builders | `LoadedMissionEvents`, `discover_missions()`, `load_mission_events()`, `aggregate_funnel_totals()`, `compute_summary()`, `build_order_summaries()`, `build_connected_lifecycle_steps()`, `filter_order_summaries()`, `filter_event_rows()` |
| `gui/events/` | Submodules behind `gui/event_loader.py` and `gui/events_page.py` | `events_tab.py`, `filters.py`, `formatting.py`, `loading.py`, `order_lifetime_panel.py`, `orders.py`, `orders_tab.py`, `page.py`, `state.py`, `tables.py` |
| `gui/summary_indicators.py` | Pluggable indicator plugin registry (`SummaryIndicatorPlugin`) for main-pane overlays (`VWAP`, `SMA`, `EMA`) and future sub-pane indicators, with warm-up calculation | `IndicatorRequest`, `SummaryIndicatorPlugin`, `register_summary_indicator()`, `compute_indicator_series()`, `max_warmup_bars()` |
| `gui/summary_loader.py` | Thin facade re-exporting `gui/summary/` discovery, screener, registry, and warm-up symbol loader | `SCREENER_METRIC_REGISTRY`, `discover_summary_months()`, `inspect_summary_month()`, `aggregate_screener_universe()`, `apply_screener_filters()`, `load_symbol_summary()`, `combine_daily_sessions_df()`, `export_screener_spec_json()`, `export_screener_rows_csv()` |
| `gui/summary/` | Submodules behind `gui/summary_loader.py` and `gui/summary_page.py` | `coverage_tab.py`, `discovery.py`, `inspector_tab.py`, `page_state.py`, `registry.py`, `screener.py`, `screener_tab.py`, `symbol_loader.py` |
| `gui/app.py` | Centralizes `ViewerState`, builds `/` with URL deep-link support, registers `/events`, `/summary`, and `/data` | `ViewerState`, `resolve_symbol_query_param()`, `build_ui()` |
| `gui/events_page.py` | Thin facade re-exporting `EventsState`, table column definitions, and `register_events_page()` from `gui/events/` | `EventsState`, `register_events_page()` |
| `gui/summary_page.py` | Thin facade delegating `/summary` tabs and state to `gui/summary/` | `SummaryPageState`, `register_summary_page()` |
| `gui/data_status_page.py` | Thin facade re-exporting `DataStatusState` and `register_data_status_page()` from `gui/data_status/` | `DataStatusState`, `register_data_status_page()` |
| `gui/data_status/` | Read-only SQL KPI rollups, two-stage paginated queries (`200` rows/page, `Prev`/`Next`), lazy Raw Files tab, async symbol drill-down, 1.5s `os.scandir` offline fallback, on-demand disk verification, and guarded **Repair Errors** background launcher | `assets_tab.py`, `catalog_files_tab.py`, `loader.py`, `page.py`, `raw_files_tab.py`, `repair_trigger.py`, `state.py`, `symbol_detail_dialog.py` |
| `gui/components/nav.py` | Shared Precision Observatory dark-theme CSS and uniform `36px` top toolbar navigation (`Viewer`, `Events`, `Summary`, `Data Status`) | `apply_viewer_theme()`, `render_top_nav()` |
| `gui/components/ui_helpers.py` | Shared theme tokens (`FONT_SANS`, `FONT_MONO`, palette) and reusable KPI card, status badge, and empty-state builders | `render_kpi_card()`, `render_status_badge()`, `render_empty_state()` |
| `gui/components/plotly_chart.py` | Dark-theme candlestick + optional volume subplot builder with US/Eastern display & rangebreaks | `PlotlyChart`, `build_plotly_figure()` |
| `gui/components/summary_charts.py` | Dark-theme Plotly builders for `/summary` (Year×Month heatmap, screener funnel, WebGL pass/fail scatter, candlestick + overlays + extensible sub-panes) | `build_coverage_heatmap_figure()`, `build_screener_funnel_figure()`, `build_screener_scatter_figure()`, `build_symbol_summary_figure()` |
| `gui/components/event_funnel.py` | Opportunity funnel visualization builder | `build_event_funnel_figure()` |
| `gui/components/order_lifetime.py` | Timeline chart showing order milestones and linked position spans with anti-overlap milestone labels | `build_order_lifetime_figure()` |
| `gui/components/event_detail_dialog.py` | Modal inspector displaying full event envelope metadata & JSON payload | `EventDetailDialog` |

---

## Launch Command

```bash
python launch_gui.py \
  --catalog /Volumes/backtesting_main/catalog \
  --events-dir /path/to/record_dir \
  --summary-dir /Volumes/backtesting_main/summary \
  --host 127.0.0.1 \
  --port 8080
```

## Design Invariants
- **Read-only & offline-resilient**: `/`, `/events`, and `/summary` require no database. `/data` uses strictly read-only optional Postgres (`default_transaction_read_only=on`, `connect_timeout=2s`, `statement_timeout=10000ms`) with SQL-side KPI rollups, two-stage server-side pagination (`200` rows/page), lazy **Raw Files** tab loading, and async single-symbol drill-down queries. Resolved `status = 'replaced'` rows without an active `error_message` (and with matching counts/timestamps) are excluded from the **Mismatch Only** filter and active **Issue** column, while the Catalog Files detail modal still shows the prior `mismatch_reason` as historical context. When Postgres is unreachable or `env/config.toml` is missing, `/data` falls back to a 1.5s time-bounded `os.scandir` disk-only inventory banner. Disk existence verification on `/data` is strictly on-demand.
- **Non-blocking UI**: disk I/O, PyArrow loads, and streaming screener aggregations stay off the NiceGUI event loop via `nicegui.run.io_bound` (see `gui/AGENTS.md`).
- **In-memory toggles**: `RTH ↔ ETH` and `Compact ↔ Calendar` x-axis switching on `/` and `/summary`, plus Screener threshold tweaks on `/summary`, operate strictly in memory with zero disk I/O. `Compact` (default) uses a gapless bar-slot axis (collapsing weekends, holidays, closed hours, and absent bars); `Calendar` switches back to a wall-clock date axis for gap auditing.
- **Expandable Multi-Timezone Summary Layer**: `/summary` discovers `<summary_dir>/<tz_slug>/<timeframe>/<YYYY>-<MM>.parquet` folders (with automatic legacy flat `<summary_dir>/<timeframe>/` and `started_at_et` read fallback for `America/New_York`) via compact **Timezone** and **12-Timeframe** (`5Sec`..`1Month`) selectors. Charts, heatmaps, hover tooltips, and raw tables display dynamic timezone labels (`New York (America/New_York)`, `Tokyo (Asia/Tokyo)`, etc.), sub-minute `HH:MM:SS` + `"1s Bars"` vs `"1m Bars"` formatting, and a **Combine Sessions** toggle for `1Day`, `1Week`, and `1Month`. Optional pre-computed sidecar files (`<summary_dir>/<tz_slug>/indicators_<timeframe>/YYYY-MM.parquet`) auto-join on `(symbol, date, session)` for `1Day`/`1Week`/`1Month` and `(symbol, started_at_utc, session)` for sub-minute/intraday timeframes.
- **UTC storage → Market-local display**: catalog bars and event timestamps display in `America/New_York`; `/summary` displays bars in the selected market timezone's local wall-clock time (`started_at_local`).
- **Two-way `/summary` Universe Screener parity**:
  - **Load JSON / Export JSON**: Export a `ScreenerFilterSpec` JSON (including `timezone` and `timeframe`) for `main.py --prefilter` / `[universe.prefilter].spec_json_path`, or import an existing JSON (paste or `.json` upload) to populate timezone, timeframe, filter bounds, `extra_rules`, sessions, and custom screener settings.
  - **Custom Screener selector & Custom Metrics**: Registered `@register_screener` plugins from `market_data/summary/screeners/` appear in the **Screener** dropdown with editable JSON params, and registered `@register_metric` plugins automatically populate table columns, Extra Rule options, and CSV exports while keeping `/summary` 100% Postgres-independent.
