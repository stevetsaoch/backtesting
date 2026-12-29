"""Assets Overview tab for the /data page."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from gui.data_status.state import (
    ASSET_TABLE_COLUMNS,
    DataStatusState,
    ROWS_PER_PAGE_OPTIONS,
    assets_to_table_dicts,
    format_page_range,
)


@dataclass(frozen=True)
class AssetsTabController:
    refresh: Callable[[], None]
    set_loading: Callable[[bool], None]


def build_assets_tab(
    state: DataStatusState,
    *,
    on_open_symbol: Callable[[str], None],
    on_page_change: Callable[[int], Awaitable[None]],
) -> AssetsTabController:
    """Render the Assets Overview tab with server-side pagination."""
    filter_status: ui.label
    prev_btn: ui.button
    next_btn: ui.button
    tab_spinner: ui.spinner

    with ui.card().classes("viewer-card w-full p-3 gap-2"):
        with ui.row().classes("w-full items-center justify-between gap-2 wrap"):
            ui.label(
                "Assets Overview — click any row to open the symbol matrix & disk check"
            ).classes("text-caption font-medium").style("color: var(--text-secondary);")
            with ui.row().classes("items-center gap-2"):
                tab_spinner = ui.spinner(size="sm", color="primary")
                tab_spinner.set_visibility(False)
                filter_status = ui.label("").classes("text-caption font-mono tabular-nums").style(
                    "color: var(--text-muted);"
                )
                prev_btn = ui.button(
                    "Prev",
                    icon="chevron_left",
                    on_click=lambda: on_page_change(max(0, state.assets_offset - state.page_limit)),
                ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")
                next_btn = ui.button(
                    "Next",
                    icon="chevron_right",
                    on_click=lambda: on_page_change(state.assets_offset + state.page_limit),
                ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")

        table = (
            ui.table(
                columns=ASSET_TABLE_COLUMNS,
                rows=[],
                row_key="symbol",
                pagination={
                    "rowsPerPage": 50,
                    "sortBy": "raw_audited_months",
                    "descending": True,
                },
            )
            .props(
                f"dense flat dark virtual-scroll "
                f':rows-per-page-options="{ROWS_PER_PAGE_OPTIONS}"'
            )
            .classes("data-table w-full cursor-pointer")
        )
        table.add_slot(
            "body-cell-asset_status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'active' ? 'teal-5' : (props.value === 'inactive' ? 'blue-grey-5' : 'grey-6')"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-audit_flag",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'audited' ? 'teal-5' : (props.value === 'inactive_complete' ? 'light-blue-5' : (props.value === 'no_data' ? 'amber-6' : 'grey-6'))"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-raw_progress",
            """
            <q-td :props="props" class="font-mono text-right">
              {{ props.row.raw_progress }}
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-catalog_progress",
            """
            <q-td :props="props" class="font-mono text-right">
              <span :class="props.row.catalog_failed_months > 0 ? 'text-red-4' : (props.row.catalog_stale_months > 0 ? 'text-amber-4' : 'text-grey-3')">
                {{ props.row.catalog_progress }}
              </span>
            </q-td>
            """,
        )

        def _on_row_click(e: Any) -> None:
            args = e.args if hasattr(e, "args") else None
            if not isinstance(args, (list, tuple)) or len(args) < 2:
                return
            row_dict = args[1]
            if isinstance(row_dict, dict) and row_dict.get("symbol"):
                on_open_symbol(str(row_dict["symbol"]))

        table.on("rowClick", _on_row_click)

    def set_loading(loading: bool) -> None:
        tab_spinner.set_visibility(loading)
        if loading:
            prev_btn.disable()
            next_btn.disable()
        else:
            prev_btn.set_enabled(state.assets_offset > 0)
            next_btn.set_enabled(
                state.assets_offset + len(state.assets_page_rows) < state.assets_total
            )

    def refresh() -> None:
        rows = state.assets_page_rows
        table.rows = assets_to_table_dicts(rows)
        table.update()
        filter_status.set_text(
            format_page_range(state.assets_offset, len(rows), state.assets_total, "assets")
        )
        prev_btn.set_enabled(state.assets_offset > 0)
        next_btn.set_enabled(state.assets_offset + len(rows) < state.assets_total)

    return AssetsTabController(refresh=refresh, set_loading=set_loading)
