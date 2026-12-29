"""Assets Overview tab for the /data page."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from gui.data_status.state import (
    ASSET_TABLE_COLUMNS,
    DataStatusState,
    ROWS_PER_PAGE_OPTIONS,
    assets_to_table_dicts,
)


@dataclass(frozen=True)
class AssetsTabController:
    refresh: Callable[[], None]


def build_assets_tab(
    state: DataStatusState,
    *,
    on_open_symbol: Callable[[str], None],
) -> AssetsTabController:
    """Render the Assets Overview tab."""
    filter_status: ui.label

    with ui.card().classes("viewer-card w-full p-3 gap-2"):
        with ui.row().classes("w-full items-center justify-between gap-2 wrap"):
            ui.label(
                "Assets Overview — click any row to open the symbol matrix & disk check"
            ).classes("text-caption font-medium").style("color: var(--text-secondary);")
            filter_status = ui.label("").classes("text-caption font-mono").style(
                "color: var(--text-muted);"
            )

        table = (
            ui.table(
                columns=ASSET_TABLE_COLUMNS,
                rows=[],
                row_key="symbol",
                pagination={
                    "rowsPerPage": 50,
                    "sortBy": "symbol",
                    "descending": False,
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

    def refresh() -> None:
        filtered = state.filtered_assets()
        total = len(state.snapshot.assets) if state.snapshot is not None else 0
        table.rows = assets_to_table_dicts(filtered)
        table.update()
        if total > 0:
            filter_status.set_text(f"Showing {len(filtered):,} of {total:,} assets")
        else:
            filter_status.set_text("")

    return AssetsTabController(refresh=refresh)
