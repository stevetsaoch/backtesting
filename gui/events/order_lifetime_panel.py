"""Inline Order Lifetime visualizer card for the /events Orders tab."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import ui

from gui.components.order_lifetime import build_order_lifetime_figure
from gui.events.formatting import format_duration
from gui.events.state import EventsState
from gui.events.tables import LIFETIME_STEP_COLUMNS, order_steps_to_table_dicts
from gui.models import OrderSummary, TraceFilter, TradePositionSpan


class OrderLifetimePanel:
    """Encapsulates the inline Order Lifetime header, linked position card, plot, and steps table."""

    def __init__(
        self,
        state: EventsState,
        *,
        on_trace: Callable[[TraceFilter], None],
        on_step_click: Callable[[Any], None],
    ) -> None:
        self._state = state
        self._on_trace = on_trace

        with ui.card().classes("viewer-card w-full p-3 gap-2"):
            self.header = ui.column().classes("w-full gap-1")
            self.position_card = ui.column().classes(
                "inset-well w-full px-3 py-2 gap-1"
            )
            self.position_card.set_visibility(False)
            self.plot = ui.plotly(build_order_lifetime_figure(None)).classes("w-full")
            self.steps_table = (
                ui.table(
                    columns=LIFETIME_STEP_COLUMNS,
                    rows=[],
                    row_key="seq",
                    pagination={"rowsPerPage": 0},
                )
                .props("dense flat dark hide-bottom")
                .classes("data-table w-full cursor-pointer")
            )
            self.steps_table.add_slot(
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
            self.steps_table.on("rowClick", on_step_click)

    def _render_header(self, order: OrderSummary, *, has_group: bool) -> None:
        with self.header:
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
                            self._state.show_trade_group = bool(e.value)
                            self.render()

                        ui.switch(
                            "Full Trade Group",
                            value=self._state.show_trade_group,
                            on_change=_toggle_group,
                        ).props("dense color=primary")

                    def _trace_this_order(coid: str = order.client_order_id) -> None:
                        self._on_trace(TraceFilter(field="client_order_id", value=coid))

                    ui.button(
                        "Trace Order in Events",
                        icon="filter_alt",
                        on_click=_trace_this_order,
                    ).props("dense outline no-caps size=sm color=primary").classes(
                        "btn-icon-left hit-expand"
                    )

                    if order.trade_id:
                        def _trace_this_trade(tid: str = order.trade_id) -> None:
                            self._on_trace(TraceFilter(field="trade_id", value=tid))

                        ui.button(
                            "Trace Trade in Events",
                            icon="account_tree",
                            on_click=_trace_this_trade,
                        ).props("dense outline no-caps size=sm color=teal-5").classes(
                            "btn-icon-left hit-expand"
                        )

    def _render_position_card(
        self,
        order: OrderSummary,
        linked_spans: list[TradePositionSpan],
    ) -> None:
        if not linked_spans:
            self.position_card.set_visibility(False)
            return

        pos = linked_spans[0]
        self.position_card.set_visibility(True)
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
        with self.position_card:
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
                        and pos.opening_order_id in self._state.orders_by_id
                    ):
                        def _jump_open(target_id: str = pos.opening_order_id) -> None:
                            self._state.selected_order_id = target_id
                            self.render()

                        ui.button(
                            "View Opening Order",
                            icon="login",
                            on_click=_jump_open,
                        ).props("dense outline no-caps size=sm color=teal-5").classes(
                            "btn-icon-left hit-expand"
                        )

                    if (
                        pos.closing_order_id
                        and pos.closing_order_id != order.client_order_id
                        and pos.closing_order_id in self._state.orders_by_id
                    ):
                        def _jump_close(target_id: str = pos.closing_order_id) -> None:
                            self._state.selected_order_id = target_id
                            self.render()

                        ui.button(
                            "View Closing Order",
                            icon="logout",
                            on_click=_jump_close,
                        ).props("dense outline no-caps size=sm color=orange-5").classes(
                            "btn-icon-left hit-expand"
                        )

                    def _trace_pos(pid: str = pos.position_id) -> None:
                        self._on_trace(TraceFilter(field="position_id", value=pid))

                    ui.button(
                        "Trace Position in Events",
                        icon="timeline",
                        on_click=_trace_pos,
                    ).props("dense outline no-caps size=sm color=purple-4").classes(
                        "btn-icon-left hit-expand"
                    )

    def render(self) -> None:
        """Render the currently selected order lifetime and connected position details."""
        order = (
            self._state.orders_by_id.get(self._state.selected_order_id)
            if self._state.selected_order_id
            else None
        )
        self.header.clear()
        self.position_card.clear()
        if order is None:
            self.position_card.set_visibility(False)
            with self.header:
                ui.label("Order Lifetime").classes(
                    "text-caption font-semibold text-grey-3 uppercase tracking-wide"
                )
                ui.label("Click any order row above to inspect its lifecycle.").classes(
                    "text-caption text-grey-5"
                )
            self.plot.update_figure(build_order_lifetime_figure(None))
            self.steps_table.rows = []
            self.steps_table.update()
            return

        siblings = (
            self._state.orders_by_trade.get(order.trade_id, [order])
            if order.trade_id
            else [order]
        )
        pos_spans = (
            self._state.positions_by_trade.get(order.trade_id, [])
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
        if not has_group and self._state.show_trade_group:
            self._state.show_trade_group = False

        self._render_header(order, has_group=has_group)
        self._render_position_card(order, linked_spans)
        self.plot.update_figure(
            build_order_lifetime_figure(
                order,
                sibling_orders=siblings,
                position_spans=pos_spans,
                show_trade_group=self._state.show_trade_group,
            )
        )
        self.steps_table.rows = order_steps_to_table_dicts(order, pos_spans)
        self.steps_table.update()
