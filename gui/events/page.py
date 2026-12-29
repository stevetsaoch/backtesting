"""NiceGUI /events dashboard page registration and orchestration."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from loguru import logger
from nicegui import run, ui

from gui.components.event_detail_dialog import (
    CATEGORY_BADGE_COLORS,
    EventDetailDialog,
)
from gui.components.event_funnel import build_event_funnel_figure
from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.events.events_tab import EventsTabPanel
from gui.events.loading import discover_missions, load_mission_events
from gui.events.orders_tab import OrdersTabPanel
from gui.events.state import EventsState
from gui.models import (
    CATEGORY_LABELS,
    EVENT_CATEGORY_ORDER,
    EVENT_TYPE_CATEGORIES,
    OrderSummary,
    TraceFilter,
)
from gui.settings import GuiSettings


def register_events_page(settings: GuiSettings) -> None:
    """Register the read-only /events dashboard route on the NiceGUI app."""

    @ui.page("/events")
    def events_page() -> None:
        state = EventsState(settings)
        apply_viewer_theme()
        render_top_nav("/events", "Run Events Dashboard")

        # Detail modal callback wires trace buttons directly into in-memory filters
        def _apply_trace(trace: TraceFilter) -> None:
            state.trace_filter = trace
            view_tabs.set_value(events_tab)
            _refresh_table_and_chips()
            ui.notify(f"Tracing {trace.field}: {trace.value}", type="info")

        detail_dialog = EventDetailDialog(on_trace=_apply_trace)

        def _set_loading(loading: bool) -> None:
            state.is_loading = loading
            if loading:
                reload_btn.disable()
                loading_spinner.set_visibility(True)
            else:
                reload_btn.enable()
                loading_spinner.set_visibility(False)

        def _render_kpis() -> None:
            kpi_strip.clear()
            s = state.summary
            date_range = (
                f"{s.date_start_et} → {s.date_end_et}"
                if s.date_start_et and s.date_end_et
                else "—"
            )
            level_status = (
                f"{s.record_level or '—'} / {s.mission_status or '—'}"
                if s.total_events > 0
                else "—"
            )
            cards: list[tuple[str, str, str]] = [
                ("Total Events", f"{s.total_events:,}", "text-grey-1"),
                ("Symbols Seen", f"{s.unique_symbols:,}", "text-grey-1"),
                ("Date Range (ET)", date_range, "text-grey-3"),
                (
                    "Signals / Fills",
                    f"{s.signals_count:,} / {s.fills_count:,}",
                    "text-teal-4",
                ),
                ("Record Level / Status", level_status, "text-grey-2"),
            ]
            with kpi_strip:
                for label, value, color_cls in cards:
                    with ui.card().classes("viewer-card px-3 py-2 flex-1 min-w-[160px]"):
                        ui.label(label).classes("text-caption text-grey-5")
                        ui.label(value).classes(f"text-subtitle2 font-mono font-bold {color_cls}")

        def _render_event_type_chips() -> None:
            chips_container.clear()
            counts = state.summary.event_type_counts
            with chips_container:
                if not counts:
                    ui.label("Load a mission to inspect event type counts.").classes(
                        "text-caption text-grey-5"
                    )
                    return

                active_set = set(state.selected_event_types)
                for category in EVENT_CATEGORY_ORDER:
                    ev_types = sorted(
                        et
                        for et, cat in EVENT_TYPE_CATEGORIES.items()
                        if cat == category and et in counts
                    )
                    if not ev_types:
                        continue
                    ui.label(CATEGORY_LABELS[category]).classes(
                        "text-caption text-grey-5 font-semibold mt-1"
                    )
                    with ui.row().classes("w-full gap-1 wrap"):
                        for ev_type in ev_types:
                            is_active = ev_type in active_set

                            def _toggle_type(target: str = ev_type) -> None:
                                current = list(state.selected_event_types)
                                if target in current:
                                    current.remove(target)
                                else:
                                    current.append(target)
                                state.selected_event_types = current
                                events_panel.event_type_select.value = current
                                events_panel.event_type_select.update()
                                _refresh_table_and_chips()

                            color = CATEGORY_BADGE_COLORS.get(category, "teal-7")
                            btn_props = (
                                f"dense no-caps size=sm color={color}"
                                if is_active
                                else "dense outline no-caps size=sm color=grey-5"
                            )
                            ui.button(
                                f"{ev_type} ({counts[ev_type]:,})",
                                on_click=_toggle_type,
                            ).props(btn_props)

        def _refresh_table_and_chips() -> None:
            events_panel.update_rows_and_banner()
            _render_event_type_chips()

        def _sync_filter_options() -> None:
            events_panel.sync_filter_options()
            orders_panel.sync_filter_options()

        def _update_tab_labels() -> None:
            events_tab.props(f'label="Events ({len(state.all_rows):,})"')
            orders_tab.props(f'label="Orders ({len(state.all_orders):,})"')

        def _refresh_cascade_selectors() -> None:
            presets = state.preset_options()
            preset_select.options = presets
            if state.selected_preset not in presets:
                state.selected_preset = None
            preset_select.value = state.selected_preset
            preset_select.update()

            runs = state.run_options()
            run_select.options = runs
            if state.selected_run_id not in runs:
                state.selected_run_id = None
            run_select.value = state.selected_run_id
            run_select.update()

            missions = state.mission_options()
            mission_select.options = missions
            if state.selected_mission_id not in missions:
                state.selected_mission_id = None
            mission_select.value = state.selected_mission_id
            mission_select.update()

            has_missions = bool(missions)
            preset_select.set_enabled(bool(presets))
            run_select.set_enabled(bool(runs))
            mission_select.set_enabled(has_missions)

        def _redraw_mission_views() -> None:
            _render_kpis()
            funnel_plot.update_figure(build_event_funnel_figure(state.funnel))
            _sync_filter_options()
            _refresh_table_and_chips()
            orders_panel.refresh()
            _update_tab_labels()

        async def _scan_events_dir() -> None:
            raw_dir = dir_input.value.strip() if dir_input.value else ""
            state.events_dir = raw_dir
            state.scan_generation += 1
            gen = state.scan_generation

            if not raw_dir:
                state.missions = []
                state.selected_preset = None
                state.selected_run_id = None
                state.selected_mission_id = None
                state.clear_mission_data()
                _refresh_cascade_selectors()
                _redraw_mission_views()
                status_label.set_text("No events directory configured")
                return

            _set_loading(True)
            status_label.set_text("Scanning runs...")
            try:
                found = await run.io_bound(discover_missions, Path(raw_dir))
                if gen != state.scan_generation:
                    return
                state.missions = found
                # Keep selections unselected on initial load or if no longer present
                _refresh_cascade_selectors()
                if state.current_mission() is None:
                    state.clear_mission_data()
                    _redraw_mission_views()
                status_label.set_text(
                    f"Found {len(found):,} mission(s)" if found else "No missions found"
                )
            except Exception as exc:
                if gen != state.scan_generation:
                    return
                logger.exception("Failed scanning events directory {}", raw_dir)
                status_label.set_text(f"Scan error: {exc}")
                ui.notify(f"Failed to scan events dir: {exc}", type="negative")
            finally:
                if gen == state.scan_generation:
                    _set_loading(False)

        async def _load_selected_mission() -> None:
            mission = state.current_mission()
            if mission is None:
                state.clear_mission_data()
                _redraw_mission_views()
                return

            state.load_generation += 1
            gen = state.load_generation
            _set_loading(True)
            status_label.set_text(f"Loading {mission.mission_id}...")
            t0 = time.perf_counter()
            try:
                loaded = await run.io_bound(load_mission_events, mission)
                if gen != state.load_generation:
                    return
                state.all_rows = loaded.rows
                state.rows_by_seq = {r.seq: r for r in loaded.rows}
                state.summary = loaded.summary
                state.funnel = loaded.funnel
                state.symbols = loaded.symbols
                state.dates_et = loaded.dates_et
                state.all_orders = loaded.orders
                state.orders_by_id = {o.client_order_id: o for o in loaded.orders}
                by_trade: dict[str, list[OrderSummary]] = {}
                for o in loaded.orders:
                    if o.trade_id:
                        by_trade.setdefault(o.trade_id, []).append(o)
                state.orders_by_trade = by_trade
                state.positions_by_trade = loaded.positions_by_trade
                state.selected_order_id = (
                    loaded.orders[0].client_order_id if loaded.orders else None
                )
                state.show_trade_group = False
                state.selected_event_types = []
                state.selected_symbol = None
                state.selected_date_et = None
                state.search_query = ""
                state.trace_filter = None
                state.order_symbol = None
                state.order_role = None
                state.order_status = None
                state.order_side = None
                state.order_search = ""
                events_panel.search_input.value = ""
                events_panel.search_input.update()
                orders_panel.search_input.value = ""
                orders_panel.search_input.update()
                _redraw_mission_views()
                ms = (time.perf_counter() - t0) * 1000.0
                status_label.set_text(
                    f"{loaded.summary.total_events:,} evs loaded in {ms:.0f} ms"
                )
            except Exception as exc:
                if gen != state.load_generation:
                    return
                logger.exception(
                    "Failed loading mission {}/{}/{}",
                    mission.preset,
                    mission.run_id,
                    mission.mission_id,
                )
                state.clear_mission_data()
                _redraw_mission_views()
                status_label.set_text(f"Load error: {exc}")
                ui.notify(f"Failed to load mission events: {exc}", type="negative")
            finally:
                if gen == state.load_generation:
                    _set_loading(False)

        def _on_preset_change(value: str | None) -> None:
            state.selected_preset = value
            state.selected_run_id = None
            state.selected_mission_id = None
            state.clear_mission_data()
            _refresh_cascade_selectors()
            _redraw_mission_views()

        def _on_run_change(value: str | None) -> None:
            state.selected_run_id = value
            state.selected_mission_id = None
            state.clear_mission_data()
            _refresh_cascade_selectors()
            _redraw_mission_views()

        async def _on_mission_change(value: str | None) -> None:
            state.selected_mission_id = value
            await _load_selected_mission()

        def _open_event_by_row_click(e: Any) -> None:
            # NiceGUI emits (event, row, index) in args
            args = e.args if hasattr(e, "args") else None
            if not isinstance(args, (list, tuple)) or len(args) < 2:
                return
            row_dict = args[1]
            if not isinstance(row_dict, dict):
                return
            seq = row_dict.get("seq")
            if isinstance(seq, int) and seq in state.rows_by_seq:
                detail_dialog.open_for(state.rows_by_seq[seq])

        async def _on_reload_click() -> None:
            current_dir = (dir_input.value or "").strip()
            if state.current_mission() is not None and current_dir == state.events_dir:
                await _load_selected_mission()
            else:
                await _scan_events_dir()

        # -------------------- Layout --------------------
        with ui.column().classes("w-full gap-2 p-3"):
            # Top Toolbar (uniform 36px control height)
            with ui.card().classes("viewer-card w-full p-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    dir_input = (
                        ui.input(
                            label="Events Dir",
                            placeholder="Path to record dir (e.g. ./record)",
                            value=state.events_dir,
                        )
                        .props("dense outlined stack-label clearable")
                        .classes("w-72")
                    )
                    dir_input.on("keydown.enter", lambda _: _scan_events_dir())

                    preset_select = (
                        ui.select(
                            options=[],
                            label="Preset",
                            value=None,
                            on_change=lambda e: _on_preset_change(e.value),
                        )
                        .props("dense outlined stack-label options-dense clearable")
                        .classes("w-40")
                    )

                    run_select = (
                        ui.select(
                            options=[],
                            label="Run",
                            value=None,
                            on_change=lambda e: _on_run_change(e.value),
                        )
                        .props("dense outlined stack-label options-dense clearable")
                        .classes("w-48")
                    )

                    mission_select = (
                        ui.select(
                            options=[],
                            label="Mission",
                            value=None,
                            on_change=lambda e: _on_mission_change(e.value),
                        )
                        .props("dense outlined stack-label options-dense clearable")
                        .classes("w-48")
                    )

                    reload_btn = ui.button(
                        "Reload", icon="refresh", on_click=_on_reload_click
                    ).props("dense no-caps color=primary")

                    loading_spinner = ui.spinner(size="sm", color="primary")
                    loading_spinner.set_visibility(False)

                    status_label = ui.label(
                        "No events directory configured"
                        if not state.events_dir
                        else "Ready"
                    ).classes("text-caption text-grey-4 ml-auto")

            # KPI Summary Strip
            kpi_strip = ui.row().classes("w-full gap-2 wrap")

            # Summary Row: Opportunity Funnel (left) + Clickable Event-Type Breakdown (right)
            with ui.row().classes("w-full gap-2 items-stretch wrap"):
                with ui.card().classes(
                    "viewer-card p-3 flex-1 min-w-[360px] h-[324px] flex flex-col"
                ):
                    ui.label("Opportunity Funnel").classes(
                        "text-caption font-semibold text-grey-3 uppercase tracking-wide mb-1 shrink-0"
                    )
                    funnel_plot = ui.plotly(
                        build_event_funnel_figure(state.funnel, height=260)
                    ).classes("w-full flex-1 min-h-0")

                with ui.card().classes(
                    "viewer-card p-3 flex-1 min-w-[320px] h-[324px] flex flex-col"
                ):
                    ui.label("Event Types (Click to Toggle Filter)").classes(
                        "text-caption font-semibold text-grey-3 uppercase tracking-wide mb-1 shrink-0"
                    )
                    chips_container = ui.column().classes(
                        "w-full gap-1 flex-1 min-h-0 overflow-y-auto pr-1"
                    )

            # View Switcher: Events Stream vs Orders & Order Lifetime
            with ui.tabs().props(
                "dense align=left active-color=primary indicator-color=primary no-caps"
            ).classes("w-full viewer-card px-2") as view_tabs:
                events_tab = ui.tab("events", label="Events (0)", icon="list_alt")
                orders_tab = ui.tab("orders", label="Orders (0)", icon="receipt_long")

            with ui.tab_panels(view_tabs, value=events_tab).classes(
                "w-full bg-transparent p-0"
            ):
                with ui.tab_panel(events_tab).classes("w-full p-0 flex flex-col gap-2"):
                    events_panel = EventsTabPanel(
                        state,
                        on_refresh=_refresh_table_and_chips,
                        on_row_click=_open_event_by_row_click,
                    )

                with ui.tab_panel(orders_tab).classes("w-full p-0 flex flex-col gap-2"):
                    orders_panel = OrdersTabPanel(
                        state,
                        on_trace=_apply_trace,
                        on_step_click=_open_event_by_row_click,
                    )

        # Initial render (always unselected)
        _refresh_cascade_selectors()
        _redraw_mission_views()
        if state.events_dir:
            ui.timer(0.1, _scan_events_dir, once=True)
