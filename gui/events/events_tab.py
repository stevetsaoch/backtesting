"""Events Stream tab panel for the /events dashboard."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import ui

from gui.events.state import EventsState
from gui.events.tables import (
    ROWS_PER_PAGE_OPTIONS,
    TABLE_COLUMNS,
    grouped_event_type_options,
    rows_to_table_dicts,
)


class EventsTabPanel:
    """Encapsulates the Events tab filter bar, trace chip, empty banner, and events table."""

    def __init__(
        self,
        state: EventsState,
        *,
        on_refresh: Callable[[], None],
        on_row_click: Callable[[Any], None],
    ) -> None:
        self._state = state
        self._on_refresh = on_refresh

        # In-Memory Filter Bar
        with ui.card().classes("viewer-card w-full p-2"):
            with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                self.event_type_select = (
                    ui.select(
                        options={},
                        label="Event Types",
                        multiple=True,
                        value=[],
                        on_change=lambda e: (
                            setattr(
                                self._state,
                                "selected_event_types",
                                list(e.value) if e.value else [],
                            ),
                            self._on_refresh(),
                        ),
                    )
                    .props(
                        "dense outlined stack-label options-dense use-chips clearable"
                    )
                    .classes("w-72")
                )

                self.symbol_select = (
                    ui.select(
                        options=[],
                        label="Symbol",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "selected_symbol", e.value),
                            self._on_refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-36")
                )

                self.date_select = (
                    ui.select(
                        options=[],
                        label="Date (ET)",
                        value=None,
                        on_change=lambda e: (
                            setattr(self._state, "selected_date_et", e.value),
                            self._on_refresh(),
                        ),
                    )
                    .props("dense outlined stack-label options-dense clearable")
                    .classes("w-36")
                )

                self.search_input = (
                    ui.input(
                        placeholder="Search symbol, ID, or payload...",
                        value="",
                        on_change=lambda e: (
                            setattr(self._state, "search_query", e.value or ""),
                            self._on_refresh(),
                        ),
                    )
                    .props("dense outlined clearable")
                    .classes("flex-1 min-w-[200px]")
                )

                ui.button(
                    "Clear", icon="clear_all", on_click=self.clear_all_filters
                ).props("dense outline no-caps")

                self.filter_status = ui.label("").classes("text-caption text-grey-4")

            self.trace_row = ui.row().classes("w-full items-center gap-2 mt-2")
            self.trace_row.set_visibility(False)

        # Empty / Status Banner
        with ui.row().classes(
            "viewer-card w-full px-3 py-2 items-center justify-between"
        ) as self.empty_banner:
            self.empty_banner_label = ui.label("").classes("text-caption text-grey-4")
            self.clear_empty_btn = ui.button(
                "Clear filters", on_click=self.clear_all_filters
            ).props("dense outline no-caps size=sm color=primary")
            self.clear_empty_btn.set_visibility(False)

        # Events Table (default 50 rows/page, clickable rows)
        with ui.card().classes("viewer-card w-full p-2"):
            self.table = (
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
                .classes("data-table w-full cursor-pointer")
            )
            self.table.add_slot(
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
            self.table.on("rowClick", on_row_click)

    def render_trace_chip(self) -> None:
        """Show or hide the active trace filter chip."""
        self.trace_row.clear()
        trace = self._state.trace_filter
        if trace is None:
            self.trace_row.set_visibility(False)
            return
        self.trace_row.set_visibility(True)
        with self.trace_row:
            ui.label("Active trace:").classes("text-caption text-grey-5")
            with ui.chip(
                f"{trace.field}: {trace.value}",
                icon="filter_alt",
                removable=True,
                color="primary",
            ).props("dense outline") as chip:
                chip.on("remove", lambda _: self.clear_trace())

    def clear_trace(self) -> None:
        """Remove active trace filter and refresh the events view."""
        self._state.trace_filter = None
        self._on_refresh()

    def clear_all_filters(self) -> None:
        """Reset all event filters and trigger refresh."""
        self._state.selected_event_types = []
        self._state.selected_symbol = None
        self._state.selected_date_et = None
        self._state.search_query = ""
        self._state.trace_filter = None
        self.event_type_select.value = []
        self.event_type_select.update()
        self.symbol_select.value = None
        self.symbol_select.update()
        self.date_select.value = None
        self.date_select.update()
        self.search_input.value = ""
        self.search_input.update()
        self._on_refresh()

    def sync_filter_options(self) -> None:
        """Synchronize event filter select options from currently loaded mission data."""
        ev_opts = grouped_event_type_options(self._state.summary.event_type_counts)
        self.event_type_select.options = ev_opts
        self.event_type_select.value = self._state.selected_event_types
        self.event_type_select.update()

        self.symbol_select.options = self._state.symbols
        self.symbol_select.value = self._state.selected_symbol
        self.symbol_select.update()

        self.date_select.options = self._state.dates_et
        self.date_select.value = self._state.selected_date_et
        self.date_select.update()

    def update_rows_and_banner(self) -> None:
        """Apply in-memory event filters and update table rows, trace chip, and empty banner."""
        filtered = self._state.apply_filters()
        self.table.rows = rows_to_table_dicts(filtered)
        self.table.update()
        self.render_trace_chip()

        has_mission = self._state.current_mission() is not None
        if not has_mission:
            self.empty_banner.set_visibility(True)
            if not self._state.events_dir.strip():
                self.empty_banner_label.set_text(
                    "Enter an Events Dir path above (or pass --events-dir) and press Reload."
                )
            elif not self._state.missions:
                self.empty_banner_label.set_text(
                    f"No event runs found under {self._state.events_dir}."
                )
            else:
                self.empty_banner_label.set_text(
                    "Select a Preset, Run, and Mission to inspect events."
                )
            self.clear_empty_btn.set_visibility(False)
        elif not self._state.all_rows:
            self.empty_banner.set_visibility(True)
            self.empty_banner_label.set_text("This mission contains 0 events.")
            self.clear_empty_btn.set_visibility(False)
        elif not filtered:
            self.empty_banner.set_visibility(True)
            self.empty_banner_label.set_text("No events match current filters.")
            self.clear_empty_btn.set_visibility(True)
        else:
            self.empty_banner.set_visibility(False)
            self.clear_empty_btn.set_visibility(False)

        if self._state.all_rows:
            self.filter_status.set_text(
                f"Showing {len(filtered):,} of {len(self._state.all_rows):,} events"
            )
        else:
            self.filter_status.set_text("")
