"""NiceGUI /events dashboard page for inspecting backtest run events."""

from __future__ import annotations

import time
from collections.abc import Sequence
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
from gui.event_loader import discover_missions, filter_event_rows, load_mission_events
from gui.models import (
    CATEGORY_LABELS,
    EVENT_CATEGORY_ORDER,
    EVENT_TYPE_CATEGORIES,
    EventRow,
    EventsSummary,
    FunnelTotals,
    MissionRef,
    TraceFilter,
)
from gui.settings import GuiSettings

TABLE_COLUMNS: list[dict[str, Any]] = [
    {"name": "seq", "label": "Seq", "field": "seq", "align": "right", "sortable": True},
    {
        "name": "timestamp_et",
        "label": "Time (ET)",
        "field": "timestamp_et",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "event_type",
        "label": "Event Type",
        "field": "event_type",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "symbol",
        "label": "Symbol",
        "field": "symbol",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "summary",
        "label": "Key Summary",
        "field": "summary",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "ids_label",
        "label": "IDs",
        "field": "ids_label",
        "align": "left",
        "sortable": False,
    },
]

ROWS_PER_PAGE_OPTIONS: list[int] = [25, 50, 100, 200]


def _grouped_event_type_options(available_counts: dict[str, int]) -> dict[str, str]:
    """Build ordered select options grouped by EventCategory with counts."""
    options: dict[str, str] = {}
    for category in EVENT_CATEGORY_ORDER:
        cat_label = CATEGORY_LABELS[category]
        types_in_cat = [
            ev_type
            for ev_type, cat in EVENT_TYPE_CATEGORIES.items()
            if cat == category and ev_type in available_counts
        ]
        for ev_type in sorted(types_in_cat):
            options[ev_type] = f"[{cat_label}] {ev_type} ({available_counts[ev_type]})"
    # Fallback for any unknown event type not listed in EVENT_TYPE_CATEGORIES
    for ev_type in sorted(available_counts.keys()):
        if ev_type not in options:
            options[ev_type] = f"{ev_type} ({available_counts[ev_type]})"
    return options


class EventsState:
    """Centralized in-memory state for the /events dashboard page."""

    def __init__(self, settings: GuiSettings) -> None:
        self.events_dir: str = str(settings.events_dir) if settings.events_dir else ""
        self.missions: list[MissionRef] = []
        self.selected_preset: str | None = None
        self.selected_run_id: str | None = None
        self.selected_mission_id: str | None = None

        self.all_rows: list[EventRow] = []
        self.rows_by_seq: dict[int, EventRow] = {}
        self.filtered_rows: list[EventRow] = []
        self.summary: EventsSummary = EventsSummary()
        self.funnel: FunnelTotals = FunnelTotals()
        self.symbols: list[str] = []
        self.dates_et: list[str] = []

        self.selected_event_types: list[str] = []
        self.selected_symbol: str | None = None
        self.selected_date_et: str | None = None
        self.search_query: str = ""
        self.trace_filter: TraceFilter | None = None

        self.is_loading: bool = False
        self.load_generation: int = 0
        self.scan_generation: int = 0

    def preset_options(self) -> list[str]:
        return sorted({m.preset for m in self.missions})

    def run_options(self) -> list[str]:
        if not self.selected_preset:
            return []
        return sorted({m.run_id for m in self.missions if m.preset == self.selected_preset})

    def mission_options(self) -> list[str]:
        if not self.selected_preset or not self.selected_run_id:
            return []
        return sorted(
            {
                m.mission_id
                for m in self.missions
                if m.preset == self.selected_preset and m.run_id == self.selected_run_id
            }
        )

    def current_mission(self) -> MissionRef | None:
        if not (self.selected_preset and self.selected_run_id and self.selected_mission_id):
            return None
        for m in self.missions:
            if (
                m.preset == self.selected_preset
                and m.run_id == self.selected_run_id
                and m.mission_id == self.selected_mission_id
            ):
                return m
        return None

    def clear_mission_data(self) -> None:
        self.all_rows = []
        self.rows_by_seq = {}
        self.filtered_rows = []
        self.summary = EventsSummary()
        self.funnel = FunnelTotals()
        self.symbols = []
        self.dates_et = []
        self.selected_event_types = []
        self.selected_symbol = None
        self.selected_date_et = None
        self.search_query = ""
        self.trace_filter = None

    def apply_filters(self) -> list[EventRow]:
        self.filtered_rows = filter_event_rows(
            self.all_rows,
            event_types=self.selected_event_types or None,
            symbol=self.selected_symbol,
            date_et=self.selected_date_et,
            search_query=self.search_query,
            trace=self.trace_filter,
        )
        return self.filtered_rows


def _rows_to_table_dicts(rows: Sequence[EventRow]) -> list[dict[str, Any]]:
    return [
        {
            "seq": r.seq,
            "timestamp_et": r.timestamp_et,
            "event_type": r.event_type,
            "category": r.category,
            "symbol": r.symbol or "—",
            "summary": r.summary,
            "ids_label": r.ids_label,
        }
        for r in rows
    ]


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
            _refresh_table_and_chips()
            ui.notify(f"Tracing {trace.field}: {trace.value}", type="info")

        detail_dialog = EventDetailDialog(on_trace=_apply_trace)

        # Forward-declared UI widget references assigned inside layout block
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
                                event_type_select.value = current
                                event_type_select.update()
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

        def _render_trace_chip() -> None:
            trace_row.clear()
            trace = state.trace_filter
            if trace is None:
                trace_row.set_visibility(False)
                return
            trace_row.set_visibility(True)
            with trace_row:
                ui.label("Active trace:").classes("text-caption text-grey-5")
                with ui.chip(
                    f"{trace.field}: {trace.value}",
                    icon="filter_alt",
                    removable=True,
                    color="primary",
                ).props("dense outline") as chip:
                    chip.on("remove", lambda _: _clear_trace())

        def _clear_trace() -> None:
            state.trace_filter = None
            _refresh_table_and_chips()

        def _clear_all_filters() -> None:
            state.selected_event_types = []
            state.selected_symbol = None
            state.selected_date_et = None
            state.search_query = ""
            state.trace_filter = None
            event_type_select.value = []
            event_type_select.update()
            symbol_select.value = None
            symbol_select.update()
            date_select.value = None
            date_select.update()
            search_input.value = ""
            search_input.update()
            _refresh_table_and_chips()

        def _refresh_table_and_chips() -> None:
            filtered = state.apply_filters()
            events_table.rows = _rows_to_table_dicts(filtered)
            events_table.update()
            _render_event_type_chips()
            _render_trace_chip()

            has_mission = state.current_mission() is not None
            if not has_mission:
                empty_banner.set_visibility(True)
                if not state.events_dir.strip():
                    empty_banner_label.set_text(
                        "Enter an Events Dir path above (or pass --events-dir) and press Reload."
                    )
                elif not state.missions:
                    empty_banner_label.set_text(
                        f"No event runs found under {state.events_dir}."
                    )
                else:
                    empty_banner_label.set_text(
                        "Select a Preset, Run, and Mission to inspect events."
                    )
                clear_empty_btn.set_visibility(False)
            elif not state.all_rows:
                empty_banner.set_visibility(True)
                empty_banner_label.set_text("This mission contains 0 events.")
                clear_empty_btn.set_visibility(False)
            elif not filtered:
                empty_banner.set_visibility(True)
                empty_banner_label.set_text("No events match current filters.")
                clear_empty_btn.set_visibility(True)
            else:
                empty_banner.set_visibility(False)
                clear_empty_btn.set_visibility(False)

            if state.all_rows:
                filter_status.set_text(
                    f"Showing {len(filtered):,} of {len(state.all_rows):,} events"
                )
            else:
                filter_status.set_text("")

        def _sync_filter_options() -> None:
            ev_opts = _grouped_event_type_options(state.summary.event_type_counts)
            event_type_select.options = ev_opts
            event_type_select.value = state.selected_event_types
            event_type_select.update()

            symbol_select.options = state.symbols
            symbol_select.value = state.selected_symbol
            symbol_select.update()

            date_select.options = state.dates_et
            date_select.value = state.selected_date_et
            date_select.update()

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
                state.selected_event_types = []
                state.selected_symbol = None
                state.selected_date_et = None
                state.search_query = ""
                state.trace_filter = None
                search_input.value = ""
                search_input.update()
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

        def _on_table_row_click(e: Any) -> None:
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
            if state.current_mission() is not None and dir_input.value.strip() == state.events_dir:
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
                with ui.card().classes("viewer-card p-3 flex-1 min-w-[360px]"):
                    ui.label("Opportunity Funnel").classes(
                        "text-caption font-semibold text-grey-3 uppercase tracking-wide mb-1"
                    )
                    funnel_plot = ui.plotly(
                        build_event_funnel_figure(state.funnel)
                    ).classes("w-full")

                with ui.card().classes(
                    "viewer-card p-3 flex-1 min-w-[320px] max-h-[320px] overflow-y-auto"
                ):
                    ui.label("Event Types (Click to Toggle Filter)").classes(
                        "text-caption font-semibold text-grey-3 uppercase tracking-wide mb-1"
                    )
                    chips_container = ui.column().classes("w-full gap-1")

            # In-Memory Filter Bar
            with ui.card().classes("viewer-card w-full p-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    event_type_select = (
                        ui.select(
                            options={},
                            label="Event Types",
                            multiple=True,
                            value=[],
                            on_change=lambda e: (
                                setattr(
                                    state,
                                    "selected_event_types",
                                    list(e.value) if e.value else [],
                                ),
                                _refresh_table_and_chips(),
                            ),
                        )
                        .props(
                            "dense outlined stack-label options-dense use-chips clearable"
                        )
                        .classes("w-72")
                    )

                    symbol_select = (
                        ui.select(
                            options=[],
                            label="Symbol",
                            value=None,
                            on_change=lambda e: (
                                setattr(state, "selected_symbol", e.value),
                                _refresh_table_and_chips(),
                            ),
                        )
                        .props("dense outlined stack-label options-dense clearable")
                        .classes("w-36")
                    )

                    date_select = (
                        ui.select(
                            options=[],
                            label="Date (ET)",
                            value=None,
                            on_change=lambda e: (
                                setattr(state, "selected_date_et", e.value),
                                _refresh_table_and_chips(),
                            ),
                        )
                        .props("dense outlined stack-label options-dense clearable")
                        .classes("w-36")
                    )

                    search_input = (
                        ui.input(
                            placeholder="Search symbol, ID, or payload...",
                            value="",
                            on_change=lambda e: (
                                setattr(state, "search_query", e.value or ""),
                                _refresh_table_and_chips(),
                            ),
                        )
                        .props("dense outlined clearable")
                        .classes("flex-1 min-w-[200px]")
                    )

                    ui.button(
                        "Clear", icon="clear_all", on_click=_clear_all_filters
                    ).props("dense outline no-caps")

                    filter_status = ui.label("").classes("text-caption text-grey-4")

                trace_row = ui.row().classes("w-full items-center gap-2 mt-2")
                trace_row.set_visibility(False)

            # Empty / Status Banner
            with ui.row().classes(
                "viewer-card w-full px-3 py-2 items-center justify-between"
            ) as empty_banner:
                empty_banner_label = ui.label("").classes("text-caption text-grey-4")
                clear_empty_btn = ui.button(
                    "Clear filters", on_click=_clear_all_filters
                ).props("dense outline no-caps size=sm color=primary")
                clear_empty_btn.set_visibility(False)

            # Events Table (default 50 rows/page, clickable rows)
            with ui.card().classes("viewer-card w-full p-2"):
                events_table = (
                    ui.table(
                        columns=TABLE_COLUMNS,
                        rows=[],
                        row_key="seq",
                        pagination={
                            "rowsPerPage": 50,
                            "sortBy": "seq",
                            "descending": False,
                        },
                    )
                    .props(
                        f'dense flat dark virtual-scroll '
                        f':rows-per-page-options="{ROWS_PER_PAGE_OPTIONS}"'
                    )
                    .classes("w-full cursor-pointer")
                )
                events_table.add_slot(
                    "body-cell-event_type",
                    """
                    <q-td :props="props">
                      <q-badge
                        :color="props.row.category === 'funnel' ? 'teal-7' : (props.row.category === 'order' ? 'blue-7' : (props.row.category === 'position' ? 'amber-8' : 'grey-7'))"
                        outline
                        class="font-mono"
                      >
                        {{ props.value }}
                      </q-badge>
                    </q-td>
                    """,
                )
                events_table.on("rowClick", _on_table_row_click)

        # Initial render (always unselected)
        _refresh_cascade_selectors()
        _redraw_mission_views()
        if state.events_dir:
            ui.timer(0.1, _scan_events_dir, once=True)
