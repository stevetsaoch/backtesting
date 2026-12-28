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
from gui.components.order_lifetime import build_order_lifetime_figure
from gui.event_loader import (
    build_connected_lifecycle_steps,
    discover_missions,
    filter_event_rows,
    filter_order_summaries,
    format_duration,
    load_mission_events,
)
from gui.models import (
    CATEGORY_LABELS,
    EVENT_CATEGORY_ORDER,
    EVENT_TYPE_CATEGORIES,
    EventRow,
    EventsSummary,
    FunnelTotals,
    MissionRef,
    OrderSummary,
    TraceFilter,
    TradePositionSpan,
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

ORDER_TABLE_COLUMNS: list[dict[str, Any]] = [
    {
        "name": "created_at_et",
        "label": "Created (ET)",
        "field": "created_at_et",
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
        "name": "order_role",
        "label": "Role",
        "field": "order_role",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "order_side",
        "label": "Side",
        "field": "order_side",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "order_type",
        "label": "Type",
        "field": "order_type",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "quantity",
        "label": "Qty",
        "field": "quantity",
        "align": "right",
        "sortable": True,
    },
    {
        "name": "price_display",
        "label": "Price / Fill",
        "field": "price_display",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "terminal_status",
        "label": "Status",
        "field": "terminal_status",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "position_display",
        "label": "Position",
        "field": "position_display",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "lifetime_label",
        "label": "Lifetime",
        "field": "lifetime_label",
        "align": "right",
        "sortable": True,
    },
    {
        "name": "trade_id",
        "label": "Trade ID",
        "field": "trade_id",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "client_order_id",
        "label": "Order ID",
        "field": "client_order_id",
        "align": "left",
        "sortable": True,
    },
]

LIFETIME_STEP_COLUMNS: list[dict[str, Any]] = [
    {"name": "seq", "label": "Seq", "field": "seq", "align": "right", "sortable": True},
    {
        "name": "status_label",
        "label": "Stage",
        "field": "status_label",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "timestamp_et",
        "label": "Time (ET)",
        "field": "timestamp_et",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "delta_label",
        "label": "+Δ Prev",
        "field": "delta_label",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "elapsed_label",
        "label": "+Elapsed",
        "field": "elapsed_label",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "summary",
        "label": "Details",
        "field": "summary",
        "align": "left",
        "sortable": False,
    },
]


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

        self.all_orders: list[OrderSummary] = []
        self.orders_by_id: dict[str, OrderSummary] = {}
        self.orders_by_trade: dict[str, list[OrderSummary]] = {}
        self.positions_by_trade: dict[str, list[TradePositionSpan]] = {}
        self.filtered_orders: list[OrderSummary] = []
        self.order_symbol: str | None = None
        self.order_role: str | None = None
        self.order_status: str | None = None
        self.order_side: str | None = None
        self.order_search: str = ""
        self.selected_order_id: str | None = None
        self.show_trade_group: bool = False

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
        self.all_orders = []
        self.orders_by_id = {}
        self.orders_by_trade = {}
        self.positions_by_trade = {}
        self.filtered_orders = []
        self.order_symbol = None
        self.order_role = None
        self.order_status = None
        self.order_side = None
        self.order_search = ""
        self.selected_order_id = None
        self.show_trade_group = False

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

    def apply_order_filters(self) -> list[OrderSummary]:
        self.filtered_orders = filter_order_summaries(
            self.all_orders,
            symbol=self.order_symbol,
            role=self.order_role,
            status=self.order_status,
            side=self.order_side,
            search_query=self.order_search,
        )
        return self.filtered_orders


def _orders_to_table_dicts(orders: Sequence[OrderSummary]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for o in orders:
        if o.avg_fill_px is not None:
            px_disp = f"fill {o.avg_fill_px}"
        elif o.trigger_price is not None:
            px_disp = f"trig {o.trigger_price}"
        elif o.order_price is not None:
            px_disp = o.order_price
        else:
            px_disp = "MKT"

        pos_disp = "—"
        pos_tone = "none"
        if o.position_status == "OPEN":
            pos_disp = f"OPEN ({o.position_role})"
            pos_tone = "open"
        elif o.position_status == "CLOSED":
            if o.position_pnl is not None:
                try:
                    pnl_val = float(o.position_pnl)
                    sign = "+" if pnl_val > 0 else ""
                    pos_disp = f"CLOSED {sign}{o.position_pnl}"
                    pos_tone = "win" if pnl_val >= 0 else "loss"
                except ValueError:
                    pos_disp = f"CLOSED {o.position_pnl}"
                    pos_tone = "open"
            else:
                pos_disp = f"CLOSED ({o.position_role})"
                pos_tone = "open"

        rows.append(
            {
                "client_order_id": o.client_order_id,
                "trade_id": o.trade_id or "—",
                "created_at_et": o.created_at_et,
                "symbol": o.symbol,
                "order_role": o.order_role,
                "order_side": o.order_side,
                "order_type": o.order_type,
                "quantity": o.quantity,
                "price_display": px_disp,
                "terminal_status": o.terminal_status,
                "position_display": pos_disp,
                "position_tone": pos_tone,
                "lifetime_label": o.lifetime_label,
                "lifetime_s": o.lifetime_s,
            }
        )
    return rows


def _order_steps_to_table_dicts(
    order: OrderSummary,
    position_spans: Sequence[TradePositionSpan] = (),
) -> list[dict[str, Any]]:
    steps = build_connected_lifecycle_steps(order, position_spans)
    return [
        {
            "seq": s.seq,
            "status_label": s.status_label,
            "event_type": s.event_type,
            "timestamp_et": s.timestamp_et,
            "delta_label": f"+{format_duration(s.delta_s)}",
            "elapsed_label": f"+{format_duration(s.elapsed_s)}",
            "summary": s.summary,
        }
        for s in steps
    ]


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
            view_tabs.set_value(events_tab)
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

            order_symbol_select.options = sorted({o.symbol for o in state.all_orders})
            order_symbol_select.value = state.order_symbol
            order_symbol_select.update()

            order_role_select.options = sorted({o.order_role for o in state.all_orders})
            order_role_select.value = state.order_role
            order_role_select.update()

            order_status_select.options = sorted(
                {o.terminal_status for o in state.all_orders}
            )
            order_status_select.value = state.order_status
            order_status_select.update()

            order_side_select.options = sorted(
                {o.order_side for o in state.all_orders if o.order_side != "—"}
            )
            order_side_select.value = state.order_side
            order_side_select.update()

        def _render_order_lifetime() -> None:
            order = (
                state.orders_by_id.get(state.selected_order_id)
                if state.selected_order_id
                else None
            )
            lifetime_header.clear()
            lifetime_position_card.clear()
            if order is None:
                lifetime_position_card.set_visibility(False)
                with lifetime_header:
                    ui.label("Order Lifetime").classes(
                        "text-caption font-semibold text-grey-3 uppercase tracking-wide"
                    )
                    ui.label("Click any order row above to inspect its lifecycle.").classes(
                        "text-caption text-grey-5"
                    )
                lifetime_plot.update_figure(build_order_lifetime_figure(None))
                lifetime_steps_table.rows = []
                lifetime_steps_table.update()
                return

            siblings = (
                state.orders_by_trade.get(order.trade_id, [order])
                if order.trade_id
                else [order]
            )
            pos_spans = (
                state.positions_by_trade.get(order.trade_id, [])
                if order.trade_id
                else []
            )
            linked_spans = [
                p
                for p in pos_spans
                if p.opening_order_id == order.client_order_id
                or p.closing_order_id == order.client_order_id
                or order.position_role == "protects"
            ]
            has_group = len(siblings) > 1 or bool(pos_spans)
            if not has_group and state.show_trade_group:
                state.show_trade_group = False

            with lifetime_header:
                with ui.row().classes("w-full items-center justify-between gap-2 wrap"):
                    with ui.row().classes("items-center gap-2 wrap"):
                        ui.label("Order Lifetime").classes(
                            "text-caption font-semibold text-grey-3 uppercase tracking-wide"
                        )
                        ui.badge(order.symbol, color="teal-8").props("outline")
                        ui.badge(order.order_role, color="blue-grey-7").props("outline")
                        ui.badge(
                            order.order_side,
                            color="green-7" if order.order_side == "BUY" else "red-7",
                        ).props("outline")
                        ui.badge(
                            order.terminal_status,
                            color=(
                                "teal-7"
                                if order.terminal_status == "FILLED"
                                else (
                                    "orange-8"
                                    if order.terminal_status == "CANCELED"
                                    else "red-7"
                                    if order.terminal_status in ("REJECTED", "EXPIRED")
                                    else "blue-7"
                                )
                            ),
                        ).props("outline")
                        ui.label(
                            f"{order.client_order_id} · {order.lifetime_label} · {order.event_count} events"
                        ).classes("text-caption font-mono text-grey-4")

                    with ui.row().classes("items-center gap-2 wrap"):
                        if has_group:
                            def _toggle_group(e: Any) -> None:
                                state.show_trade_group = bool(e.value)
                                _render_order_lifetime()

                            ui.switch(
                                "Full Trade Group",
                                value=state.show_trade_group,
                                on_change=_toggle_group,
                            ).props("dense color=primary")

                        def _trace_this_order(coid: str = order.client_order_id) -> None:
                            _apply_trace(TraceFilter(field="client_order_id", value=coid))

                        ui.button(
                            "Trace Order in Events",
                            icon="filter_alt",
                            on_click=_trace_this_order,
                        ).props("dense outline no-caps size=sm color=primary")

                        if order.trade_id:
                            def _trace_this_trade(tid: str = order.trade_id) -> None:
                                _apply_trace(TraceFilter(field="trade_id", value=tid))

                            ui.button(
                                "Trace Trade in Events",
                                icon="account_tree",
                                on_click=_trace_this_trade,
                            ).props("dense outline no-caps size=sm color=teal-5")

            # Linked Position summary card (visible whenever order connects to a position)
            if linked_spans:
                pos = linked_spans[0]
                lifetime_position_card.set_visibility(True)
                role_label = {
                    "opens": "Opened Position",
                    "closes": "Closed Position",
                    "protects": "Protected Position",
                }.get(order.position_role, "Linked Position")
                pnl_cls = "text-grey-3"
                pnl_disp = "OPEN"
                if pos.realized_pnl is not None:
                    try:
                        pnl_f = float(pos.realized_pnl)
                        pnl_cls = "text-teal-4" if pnl_f >= 0 else "text-red-4"
                        pnl_disp = f"{'+' if pnl_f > 0 else ''}{pos.realized_pnl}"
                    except ValueError:
                        pnl_disp = pos.realized_pnl
                dur_disp = (
                    format_duration(pos.duration_s)
                    if pos.duration_s is not None
                    else "open"
                )
                with lifetime_position_card:
                    with ui.row().classes("w-full items-center justify-between gap-2 wrap"):
                        with ui.row().classes("items-center gap-2 wrap"):
                            ui.badge(role_label, color="purple-7").props("outline")
                            ui.badge(
                                f"{pos.side} · {pos.status}",
                                color="teal-7" if pos.status == "CLOSED" else "amber-8",
                            ).props("outline")
                            ui.label(pos.position_id).classes(
                                "text-caption font-mono text-grey-3"
                            )
                            ui.label(
                                f"Qty {pos.quantity or '—'} · {pos.entry_px or '—'} → {pos.exit_px or '—'}"
                            ).classes("text-caption font-mono text-grey-2")
                            ui.label(f"PnL {pnl_disp}").classes(
                                f"text-caption font-mono font-bold {pnl_cls}"
                            )
                            ui.label(
                                f"MAE {pos.mae or '—'} · MFE {pos.mfe or '—'} · Stop {pos.initial_stop_px or '—'} · Held {dur_disp}"
                            ).classes("text-caption font-mono text-grey-4")

                        with ui.row().classes("items-center gap-2 wrap"):
                            if (
                                pos.opening_order_id != order.client_order_id
                                and pos.opening_order_id in state.orders_by_id
                            ):
                                def _jump_open(target_id: str = pos.opening_order_id) -> None:
                                    state.selected_order_id = target_id
                                    _render_order_lifetime()

                                ui.button(
                                    "View Opening Order",
                                    icon="login",
                                    on_click=_jump_open,
                                ).props("dense outline no-caps size=sm color=teal-5")

                            if (
                                pos.closing_order_id
                                and pos.closing_order_id != order.client_order_id
                                and pos.closing_order_id in state.orders_by_id
                            ):
                                def _jump_close(target_id: str = pos.closing_order_id) -> None:
                                    state.selected_order_id = target_id
                                    _render_order_lifetime()

                                ui.button(
                                    "View Closing Order",
                                    icon="logout",
                                    on_click=_jump_close,
                                ).props("dense outline no-caps size=sm color=orange-5")

                            def _trace_pos(pid: str = pos.position_id) -> None:
                                _apply_trace(TraceFilter(field="position_id", value=pid))

                            ui.button(
                                "Trace Position in Events",
                                icon="timeline",
                                on_click=_trace_pos,
                            ).props("dense outline no-caps size=sm color=purple-4")
            else:
                lifetime_position_card.set_visibility(False)

            lifetime_plot.update_figure(
                build_order_lifetime_figure(
                    order,
                    sibling_orders=siblings,
                    position_spans=pos_spans,
                    show_trade_group=state.show_trade_group,
                )
            )
            lifetime_steps_table.rows = _order_steps_to_table_dicts(order, pos_spans)
            lifetime_steps_table.update()

        def _clear_order_filters() -> None:
            state.order_symbol = None
            state.order_role = None
            state.order_status = None
            state.order_side = None
            state.order_search = ""
            order_symbol_select.value = None
            order_symbol_select.update()
            order_role_select.value = None
            order_role_select.update()
            order_status_select.value = None
            order_status_select.update()
            order_side_select.value = None
            order_side_select.update()
            order_search_input.value = ""
            order_search_input.update()
            _refresh_orders_view()

        def _refresh_orders_view() -> None:
            filtered = state.apply_order_filters()
            orders_table.rows = _orders_to_table_dicts(filtered)
            orders_table.update()

            if state.all_orders:
                order_filter_status.set_text(
                    f"Showing {len(filtered):,} of {len(state.all_orders):,} orders"
                )
            else:
                order_filter_status.set_text("")

            order_kpi_row.clear()
            with order_kpi_row:
                filled_cnt = sum(1 for o in filtered if o.terminal_status == "FILLED")
                canceled_cnt = sum(1 for o in filtered if o.terminal_status == "CANCELED")
                rejected_cnt = sum(
                    1 for o in filtered if o.terminal_status in ("REJECTED", "EXPIRED")
                )
                avg_life = (
                    format_duration(
                        sum(o.lifetime_s for o in filtered) / len(filtered)
                    )
                    if filtered
                    else "—"
                )
                for lbl, val, cls in (
                    ("Orders", f"{len(filtered):,}", "text-grey-2"),
                    ("Filled", f"{filled_cnt:,}", "text-teal-4"),
                    ("Canceled", f"{canceled_cnt:,}", "text-orange-4"),
                    ("Rejected / Expired", f"{rejected_cnt:,}", "text-red-4"),
                    ("Avg Lifetime", avg_life, "text-grey-3"),
                ):
                    with ui.row().classes(
                        "items-baseline gap-1 px-2 py-1 rounded"
                    ).style("background-color: #131722; border: 1px solid #262b38;"):
                        ui.label(f"{lbl}:").classes("text-caption text-grey-5")
                        ui.label(val).classes(f"text-caption font-mono font-bold {cls}")

            # Keep selection valid or auto-select first filtered order
            visible_ids = {o.client_order_id for o in filtered}
            if state.selected_order_id not in visible_ids:
                state.selected_order_id = filtered[0].client_order_id if filtered else None
            _render_order_lifetime()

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
            _refresh_orders_view()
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
                search_input.value = ""
                search_input.update()
                order_search_input.value = ""
                order_search_input.update()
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

        def _on_order_row_click(e: Any) -> None:
            args = e.args if hasattr(e, "args") else None
            if not isinstance(args, (list, tuple)) or len(args) < 2:
                return
            row_dict = args[1]
            if not isinstance(row_dict, dict):
                return
            coid = row_dict.get("client_order_id")
            if isinstance(coid, str) and coid in state.orders_by_id:
                state.selected_order_id = coid
                _render_order_lifetime()

        def _on_lifetime_step_click(e: Any) -> None:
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

                with ui.tab_panel(orders_tab).classes("w-full p-0 flex flex-col gap-2"):
                    # Order Filter Bar
                    with ui.card().classes("viewer-card w-full p-2"):
                        with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                            order_symbol_select = (
                                ui.select(
                                    options=[],
                                    label="Symbol",
                                    value=None,
                                    on_change=lambda e: (
                                        setattr(state, "order_symbol", e.value),
                                        _refresh_orders_view(),
                                    ),
                                )
                                .props("dense outlined stack-label options-dense clearable")
                                .classes("w-32")
                            )

                            order_role_select = (
                                ui.select(
                                    options=[],
                                    label="Role",
                                    value=None,
                                    on_change=lambda e: (
                                        setattr(state, "order_role", e.value),
                                        _refresh_orders_view(),
                                    ),
                                )
                                .props("dense outlined stack-label options-dense clearable")
                                .classes("w-36")
                            )

                            order_status_select = (
                                ui.select(
                                    options=[],
                                    label="Status",
                                    value=None,
                                    on_change=lambda e: (
                                        setattr(state, "order_status", e.value),
                                        _refresh_orders_view(),
                                    ),
                                )
                                .props("dense outlined stack-label options-dense clearable")
                                .classes("w-40")
                            )

                            order_side_select = (
                                ui.select(
                                    options=[],
                                    label="Side",
                                    value=None,
                                    on_change=lambda e: (
                                        setattr(state, "order_side", e.value),
                                        _refresh_orders_view(),
                                    ),
                                )
                                .props("dense outlined stack-label options-dense clearable")
                                .classes("w-28")
                            )

                            order_search_input = (
                                ui.input(
                                    placeholder="Search order ID, trade ID, symbol, reason...",
                                    value="",
                                    on_change=lambda e: (
                                        setattr(state, "order_search", e.value or ""),
                                        _refresh_orders_view(),
                                    ),
                                )
                                .props("dense outlined clearable")
                                .classes("flex-1 min-w-[200px]")
                            )

                            ui.button(
                                "Clear", icon="clear_all", on_click=_clear_order_filters
                            ).props("dense outline no-caps")

                            order_filter_status = ui.label("").classes(
                                "text-caption text-grey-4"
                            )

                        order_kpi_row = ui.row().classes("w-full items-center gap-2 mt-2 wrap")

                    # Orders Table
                    with ui.card().classes("viewer-card w-full p-2"):
                        orders_table = (
                            ui.table(
                                columns=ORDER_TABLE_COLUMNS,
                                rows=[],
                                row_key="client_order_id",
                                pagination={
                                    "rowsPerPage": 25,
                                    "sortBy": "created_at_et",
                                    "descending": False,
                                },
                            )
                            .props(
                                f'dense flat dark virtual-scroll '
                                f':rows-per-page-options="{ROWS_PER_PAGE_OPTIONS}"'
                            )
                            .classes("w-full cursor-pointer")
                        )
                        orders_table.add_slot(
                            "body-cell-order_side",
                            """
                            <q-td :props="props">
                              <q-badge
                                :color="props.value === 'BUY' ? 'green-7' : (props.value === 'SELL' ? 'red-7' : 'grey-7')"
                                outline
                                class="font-mono"
                              >
                                {{ props.value }}
                              </q-badge>
                            </q-td>
                            """,
                        )
                        orders_table.add_slot(
                            "body-cell-terminal_status",
                            """
                            <q-td :props="props">
                              <q-badge
                                :color="props.value === 'FILLED' ? 'teal-7' : (props.value === 'CANCELED' ? 'orange-8' : ((props.value === 'REJECTED' || props.value === 'EXPIRED') ? 'red-7' : 'blue-7'))"
                                outline
                                class="font-mono"
                              >
                                {{ props.value }}
                              </q-badge>
                            </q-td>
                            """,
                        )
                        orders_table.add_slot(
                            "body-cell-position_display",
                            """
                            <q-td :props="props">
                              <q-badge
                                v-if="props.row.position_tone !== 'none'"
                                :color="props.row.position_tone === 'win' ? 'teal-7' : (props.row.position_tone === 'loss' ? 'red-7' : 'purple-6')"
                                outline
                                class="font-mono"
                              >
                                {{ props.value }}
                              </q-badge>
                              <span v-else class="text-grey-6">—</span>
                            </q-td>
                            """,
                        )
                        orders_table.on("rowClick", _on_order_row_click)

                    # Inline Order Lifetime Visualizer
                    with ui.card().classes("viewer-card w-full p-3 gap-2"):
                        lifetime_header = ui.column().classes("w-full gap-1")
                        lifetime_position_card = (
                            ui.column()
                            .classes("w-full rounded px-3 py-2 gap-1")
                            .style("background-color: #131722; border: 1px solid #303647;")
                        )
                        lifetime_position_card.set_visibility(False)
                        lifetime_plot = ui.plotly(
                            build_order_lifetime_figure(None)
                        ).classes("w-full")
                        lifetime_steps_table = (
                            ui.table(
                                columns=LIFETIME_STEP_COLUMNS,
                                rows=[],
                                row_key="seq",
                                pagination={"rowsPerPage": 0},
                            )
                            .props("dense flat dark hide-bottom")
                            .classes("w-full cursor-pointer")
                        )
                        lifetime_steps_table.add_slot(
                            "body-cell-status_label",
                            """
                            <q-td :props="props">
                              <q-badge
                                :color="props.row.event_type === 'position_opened' ? 'purple-6' : (props.row.event_type === 'position_closed' ? 'teal-6' : (props.row.event_type === 'order_filled' ? 'teal-8' : 'blue-grey-6'))"
                                outline
                                class="font-mono"
                              >
                                {{ props.value }}
                              </q-badge>
                            </q-td>
                            """,
                        )
                        lifetime_steps_table.on("rowClick", _on_lifetime_step_click)

        # Initial render (always unselected)
        _refresh_cascade_selectors()
        _redraw_mission_views()
        if state.events_dir:
            ui.timer(0.1, _scan_events_dir, once=True)
