# Module: `gui/`

## Purpose

The `gui/` module is a read-only, Postgres-independent NiceGUI + Plotly web app with two pages sharing a dark theme: `/` (Candle & Volume Viewer directly over the Nautilus catalog) and `/events` (Run Review Dashboard with funnel totals, Orders table, Order Lifetime visualizer, and event payload inspector).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `gui/settings.py` | 59 | Defensive config loader (works without `env/config.toml`) | `DEFAULT_CATALOG_PATH`, `DEFAULT_ENV_PATH`, `GuiSettings`, `load_settings()` |
| `gui/models.py` | 294 | Typed Pydantic V2 DTOs for both pages | `BarTypeRef`, `CandlePoint`, `IndicatorSeries`, `FilterRule`, `FilterSummary`, `MissionRef`, `FunnelTotals`, `EventsSummary`, `TraceFilter`, `EventRow`, `OrderLifecycleStep`, `OrderSummary`, `TradePositionSpan` |
| `gui/discovery.py` | 83 | Cached catalog bar-type discovery & symbol filtering | `clear_bar_types_cache()`, `parse_instrument_symbol()`, `list_bar_types()`, `filter_symbols()` |
| `gui/bar_loader.py` | 163 | Fast PyArrow bar loader with interval pruning & in-memory `RTH ↔ ETH` filtering | `NY_TZ`, `RTH_START`, `RTH_END`, `filter_session_df()`, `load_bars_df()` |
| `gui/event_loader.py` | 910 | Discovers missions, loads events via `EventReader`, builds order summaries & connected position steps | `ET_TZ`, `UTC_TZ`, `LoadedMissionEvents`, `discover_missions()`, `load_mission_events()`, `build_order_summaries()`, `build_connected_lifecycle_steps()`, `filter_order_summaries()`, `filter_event_rows()` |
| `gui/app.py` | 294 | Centralizes `ViewerState`, builds `/` layout, registers `/events` | `ViewerState`, `build_ui()` |
| `gui/events_page.py` | 1537 | Centralizes `EventsState` and renders `/events` dashboard | `EventsState`, `register_events_page()` |
| `gui/components/nav.py` | 131 | Shared dark-theme CSS & `36px` top toolbar navigation | `VIEWER_SHARED_CSS`, `apply_viewer_theme()`, `render_top_nav()` |
| `gui/components/plotly_chart.py` | 187 | Candlestick + volume subplot builder & theme constants | `BG_COLOR`, `GRID_COLOR`, `TEXT_COLOR`, `build_plotly_figure()`, `PlotlyChart` |
| `gui/components/event_funnel.py` | 101 | Opportunity funnel chart builder | `build_event_funnel_figure()` |
| `gui/components/order_lifetime.py` | 468 | Order milestone & linked position lifetime timeline chart | `build_order_lifetime_figure()` |
| `gui/components/event_detail_dialog.py` | 138 | Modal event envelope & JSON payload inspector | `EventDetailDialog` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        CLI["launch_gui.py"]
        TST["tests/gui/\ntest_gui_core.py\ntest_events_gui.py"]
    end

    subgraph Pages["gui/ Pages & Loaders"]
        APP["app.py (/)"]
        EVP["events_page.py (/events)"]
        BL["bar_loader.py"]
        DISC["discovery.py"]
        EL["event_loader.py"]
        MOD["models.py"]
        SET["settings.py"]
    end

    subgraph Comp["gui/components/"]
        NAV["nav.py"]
        PC["plotly_chart.py"]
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
    TST --> PC
    TST --> EF
    TST --> OL
    TST --> MOD
    TST --> SET

    APP --> EVP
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
- **Repo boundary modules:** `gui/bar_loader.py` → `market_data.catalog_codec`; `gui/event_loader.py` → `event.{reader,schemas,store}`.
- **UI wiring:** `gui/app.py` registers `/` and delegates `/events` to `gui/events_page.py`; both share `gui/components/nav.py` and `gui/settings.py`.
- **Tests:** `tests/gui/test_gui_core.py` covers `bar_loader`, `discovery`, `plotly_chart`, and `settings`; `tests/gui/test_events_gui.py` covers `event_loader`, `event_funnel`, `order_lifetime`, and `models`.

---

## Related Documentation
- Overview & launch command: [gui_viewer.md](../gui_viewer.md)
- Event data producer: [event.md](event.md)
