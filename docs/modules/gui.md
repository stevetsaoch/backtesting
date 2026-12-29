# Module: `gui/`

## Purpose

The `gui/` module is a read-only, Postgres-independent NiceGUI + Plotly web app with three pages sharing a dark theme: `/` (Candle & Volume Viewer directly over the Nautilus catalog, with URL deep-link support), `/events` (Run Review Dashboard with funnel totals, Orders table, Order Lifetime visualizer, and event payload inspector), and `/summary` (Market Data Summary & Universe Sandbox with Coverage heatmap, streaming Universe Screener, and pluggable-indicator Symbol Inspector).

## Files Inventory

| File | Role | Key Symbols |
|---|---|---|
| `gui/settings.py` | Defensive config loader (works without `env/config.toml`) | `DEFAULT_CATALOG_PATH`, `DEFAULT_SUMMARY_DIR`, `DEFAULT_ENV_PATH`, `GuiSettings`, `load_settings()` |
| `gui/models.py` | Typed Pydantic V2 DTOs for `/`, `/events`, and `/summary` | `BarTypeRef`, `IndicatorSeries`, `FilterRule`, `MissionRef`, `OrderSummary`, `TradePositionSpan`, `SummaryMonthMeta`, `SummaryMonthDetail`, `ScreenerFilterSpec`, `ScreenerSymbolRow`, `ScreenerResult` |
| `gui/discovery.py` | Cached catalog bar-type discovery & symbol filtering | `clear_bar_types_cache()`, `parse_instrument_symbol()`, `list_bar_types()`, `filter_symbols()` |
| `gui/bar_loader.py` | Fast PyArrow bar loader with interval pruning & in-memory `RTH ↔ ETH` filtering | `NY_TZ`, `RTH_START`, `RTH_END`, `filter_session_df()`, `load_bars_df()` |
| `gui/event_loader.py` | Thin facade re-exporting `gui/events/` loaders, formatters, filters, and order lifecycle builders | `ET_TZ`, `UTC_TZ`, `LoadedMissionEvents`, `discover_missions()`, `load_mission_events()`, `build_order_summaries()`, `build_connected_lifecycle_steps()`, `filter_order_summaries()`, `filter_event_rows()` |
| `gui/events/` | Package holding `/events` data, formatting, filter, state, table, and tab modules | `events_tab.py`, `filters.py`, `formatting.py`, `loading.py`, `order_lifetime_panel.py`, `orders.py`, `orders_tab.py`, `page.py`, `state.py`, `tables.py` |
| `gui/summary_indicators.py` | Pluggable indicator registry (`VWAP`, `SMA`, `EMA`, and custom plugins) with warm-up calculation | `IndicatorRequest`, `SummaryIndicatorPlugin`, `SUMMARY_INDICATOR_REGISTRY`, `register_summary_indicator()`, `compute_indicator_series()` |
| `gui/summary_loader.py` | Thin facade re-exporting `gui/summary/` discovery, registry, screener, and warm-up symbol loader | `SCREENER_METRIC_REGISTRY`, `discover_summary_months()`, `inspect_summary_month()`, `aggregate_screener_universe()`, `apply_screener_filters()`, `load_symbol_summary()`, `combine_daily_sessions_df()` |
| `gui/summary/` | Package holding `/summary` discovery, registry, screener, symbol loader, state, and tab modules | `coverage_tab.py`, `discovery.py`, `inspector_tab.py`, `page_state.py`, `registry.py`, `screener.py`, `screener_tab.py`, `symbol_loader.py` |
| `gui/app.py` | Centralizes `ViewerState`, builds `/` layout with URL deep-link support, registers `/events` and `/summary` | `ViewerState`, `resolve_symbol_query_param()`, `build_ui()` |
| `gui/events_page.py` | Thin facade re-exporting `EventsState`, table columns, and `register_events_page()` from `gui/events/` | `EventsState`, `register_events_page()` |
| `gui/summary_page.py` | Thin facade delegating `/summary` tabs and state to `gui/summary/` | `SummaryPageState`, `register_summary_page()` |
| `gui/components/nav.py` | Shared dark-theme CSS & `36px` top toolbar navigation | `VIEWER_SHARED_CSS`, `apply_viewer_theme()`, `render_top_nav()` |
| `gui/components/plotly_chart.py` | Candlestick + volume subplot builder & theme constants | `BG_COLOR`, `GRID_COLOR`, `TEXT_COLOR`, `build_plotly_figure()`, `PlotlyChart` |
| `gui/components/summary_charts.py` | Coverage heatmap, screener funnel, WebGL scatter, and symbol summary chart builders | `build_coverage_heatmap_figure()`, `build_screener_funnel_figure()`, `build_screener_scatter_figure()`, `build_symbol_summary_figure()` |
| `gui/components/event_funnel.py` | Opportunity funnel chart builder | `build_event_funnel_figure()` |
| `gui/components/order_lifetime.py` | Order milestone & linked position lifetime timeline chart | `build_order_lifetime_figure()` |
| `gui/components/event_detail_dialog.py` | Modal event envelope & JSON payload inspector | `EventDetailDialog` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        CLI["launch_gui.py"]
        TST["tests/gui/\ntest_gui_core.py\ntest_events_gui.py\ntest_summary_gui.py"]
    end

    subgraph Pages["gui/ Pages & Loaders"]
        APP["app.py (/)"]
        EVP["events_page.py (/events)"]
        SMP["summary_page.py (/summary)"]
        BL["bar_loader.py"]
        DISC["discovery.py"]
        EL["event_loader.py"]
        SL["summary_loader.py"]
        SI["summary_indicators.py"]
        MOD["models.py"]
        SET["settings.py"]
    end

    subgraph Comp["gui/components/"]
        NAV["nav.py"]
        PC["plotly_chart.py"]
        SC["summary_charts.py"]
        EF["event_funnel.py"]
        OL["order_lifetime.py"]
        ED["event_detail_dialog.py"]
    end

    subgraph Repo["Imports From This Repo"]
        CC["market_data/catalog_codec.py"]
        EVT["event/{reader,schemas,store}.py"]
    end

    CLI --> APP
    CLI --> SET
    TST --> BL
    TST --> DISC
    TST --> EL
    TST --> SL
    TST --> SI
    TST --> PC
    TST --> SC
    TST --> EF
    TST --> OL
    TST --> MOD
    TST --> SET

    APP --> EVP
    APP --> SMP
    APP --> BL
    APP --> DISC
    APP --> NAV
    APP --> PC
    APP --> MOD
    APP --> SET
    EVP --> EL
    EVP --> NAV
    EVP --> EF
    EVP --> OL
    EVP --> ED
    EVP --> MOD
    EVP --> SET
    SMP --> SL
    SMP --> SI
    SMP --> NAV
    SMP --> PC
    SMP --> SC
    SMP --> MOD
    SMP --> SET
    SL --> SI
    SL --> MOD
    SI --> MOD
    SC --> PC
    SC --> MOD
    BL --> CC
    DISC --> MOD
    EL --> EVT
    EL --> MOD
    EF --> PC
    EF --> MOD
    NAV --> PC
    OL --> PC
    OL --> EL
    OL --> MOD
    ED --> MOD
```

---

## Per-File Connection Summary

- **Leaf modules inside `gui/`:** `gui/settings.py` (no repo imports), `gui/models.py` (no repo imports), `gui/components/plotly_chart.py` (no repo imports; exports dark-theme color constants reused across `components/`).
- **Repo boundary modules:** `gui/bar_loader.py` → `market_data.catalog_codec`; `gui/event_loader.py` → `event.{reader,schemas,store}`. `gui/summary_loader.py` reads Parquet files directly with zero Postgres or `market_data` runtime dependencies.
- **UI wiring:** `gui/app.py` registers `/` (supporting `?symbol=&start=&end=` deep-links) and delegates `/events` to `gui/events_page.py` and `/summary` to `gui/summary_page.py`; all three pages share `gui/components/nav.py` and `gui/settings.py`.
- **Tests:** `tests/gui/test_gui_core.py` covers `bar_loader`, `discovery`, `plotly_chart`, and `settings`; `tests/gui/test_events_gui.py` covers `event_loader`, `event_funnel`, `order_lifetime`, and `models`; `tests/gui/test_summary_gui.py` covers `summary_loader`, `summary_indicators`, `summary_charts`, sidecar/plugin expandability, deep-link resolution, and `settings`.

---

## Related Documentation
- Overview & launch command: [gui_viewer.md](../gui_viewer.md)
- Event data producer: [event.md](event.md)
- Summary Parquet producer: [market_data/summary.md](market_data/summary.md)
