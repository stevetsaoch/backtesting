"""Orders & Order Lifetime tab panel for the /events dashboard."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import ui

from gui.events.formatting import format_duration
from gui.events.order_lifetime_panel import OrderLifetimePanel
from gui.events.state import EventsState
from gui.events.tables import (
    ORDER_TABLE_COLUMNS,
    ROWS_PER_PAGE_OPTIONS,
    orders_to_table_dicts,
)
from gui.models import TraceFilter


class OrdersTabPanel:
    """Encapsulates the Orders tab filters, KPI strip, orders table, and lifetime panel."""

    def __init__(
        self,
        state: EventsState,
        *,
        on_trace: Callable[[TraceFilter], None],
        on_step_click: Callable[[Any], None],
    ) -> None:
        self._state = state

        # Order Filter Bar
        with ui.card().classes("viewer-card w-full p-2"):
            with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                self.symbol_select = (
                    ui.select(
                        options=[],
                        label="Symbol",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "order_symbol", e.value),
                            self.refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-32")
                )

                self.role_select = (
                    ui.select(
                        options=[],
                        label="Role",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "order_role", e.value),
                            self.refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-36")
                )

                self.status_select = (
                    ui.select(
                        options=[],
                        label="Status",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "order_status", e.value),
                            self.refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-40")
                )

                self.side_select = (
                    ui.select(
                        options=[],
                        label="Side",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "order_side", e.value),
                            self.refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-28")
                )

                self.search_input = (
                    ui.input(
                        placeholder="Search order ID, trade ID, symbol, reason...",
                        value="",
                        on_change=lambda e: (
                            setattr(self._state, "order_search", e.value or ""),
                            self.refresh(),
                        ),
                    )
                    .props("dense outlined clearable")
                    .classes("flex-1 min-w-[200px]")
                )

                ui.button(
                    "Clear", icon="clear_all", on_click=self.clear_filters
                ).props("dense outline no-caps")

                self.filter_status = ui.label("").classes("text-caption text-grey-4")

            self.kpi_row = ui.row().classes("w-full items-center gap-2 mt-2 wrap")

        # Orders Table
        with ui.card().classes("viewer-card w-full p-2"):
            self.table = (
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
                .classes("data-table w-full cursor-pointer")
            )
            self.table.add_slot(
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
            self.table.add_slot(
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
            self.table.add_slot(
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
            self.table.on("rowClick", self._on_order_row_click)

        # Inline Order Lifetime Visualizer
        self.lifetime = OrderLifetimePanel(
            state,
            on_trace=on_trace,
            on_step_click=on_step_click,
        )

    def _on_order_row_click(self, e: Any) -> None:
        args = e.args if hasattr(e, "args") else None
        if not isinstance(args, (list, tuple)) or len(args) < 2:
            return
        row_dict = args[1]
        if not isinstance(row_dict, dict):
            return
        coid = row_dict.get("client_order_id")
        if isinstance(coid, str) and coid in self._state.orders_by_id:
            self._state.selected_order_id = coid
            self.lifetime.render()

    def sync_filter_options(self) -> None:
        """Synchronize order filter select options from currently loaded orders."""
        orders = self._state.all_orders
        self.symbol_select.options = sorted({o.symbol for o in orders})
        self.symbol_select.value = self._state.order_symbol
        self.symbol_select.update()

        self.role_select.options = sorted({o.order_role for o in orders})
        self.role_select.value = self._state.order_role
        self.role_select.update()

        self.status_select.options = sorted({o.terminal_status for o in orders})
        self.status_select.value = self._state.order_status
        self.status_select.update()

        self.side_select.options = sorted(
            {o.order_side for o in orders if o.order_side != "—"}
        )
        self.side_select.value = self._state.order_side
        self.side_select.update()

    def clear_filters(self) -> None:
        """Clear all order filter inputs and refresh the table and lifetime panel."""
        self._state.order_symbol = None
        self._state.order_role = None
        self._state.order_status = None
        self._state.order_side = None
        self._state.order_search = ""
        self.symbol_select.value = None
        self.symbol_select.update()
        self.role_select.value = None
        self.role_select.update()
        self.status_select.value = None
        self.status_select.update()
        self.side_select.value = None
        self.side_select.update()
        self.search_input.value = ""
        self.search_input.update()
        self.refresh()

    def refresh(self) -> None:
        """Re-apply in-memory order filters and redraw table, KPIs, and lifetime panel."""
        filtered = self._state.apply_order_filters()
        self.table.rows = orders_to_table_dicts(filtered)
        self.table.update()

        if self._state.all_orders:
            self.filter_status.set_text(
                f"Showing {len(filtered):,} of {len(self._state.all_orders):,} orders"
            )
        else:
            self.filter_status.set_text("")

        self.kpi_row.clear()
        with self.kpi_row:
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
                    "inset-well items-baseline gap-1 px-2.5 py-1"
                ):
                    ui.label(f"{lbl}:").classes("text-caption").style(
                        "color: var(--text-muted);"
                    )
                    ui.label(val).classes(
                        f"text-caption font-mono tabular-nums font-bold {cls}"
                    )

        # Keep selection valid or auto-select first filtered order
        visible_ids = {o.client_order_id for o in filtered}
        if self._state.selected_order_id not in visible_ids:
            self._state.selected_order_id = (
                filtered[0].client_order_id if filtered else None
            )
        self.lifetime.render()
