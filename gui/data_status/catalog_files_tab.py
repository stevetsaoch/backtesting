"""Transformed Catalog Files tab for the /data page."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from gui.data_status.state import (
    CATALOG_FILE_COLUMNS,
    DataStatusState,
    ROWS_PER_PAGE_OPTIONS,
    catalog_files_to_table_dicts,
)


@dataclass(frozen=True)
class CatalogFilesTabController:
    refresh: Callable[[], None]
    sync_options: Callable[[], None]


def build_catalog_files_tab(
    state: DataStatusState,
) -> CatalogFilesTabController:
    """Render the Transformed Catalog Files tab (nautilus_bar_index)."""
    status_select: ui.select
    mismatch_switch: ui.switch
    year_select: ui.select
    month_select: ui.select
    filter_status: ui.label

    # Issue inspection modal
    issue_dialog = ui.dialog()
    issue_container = ui.column().classes("w-full gap-2")
    with issue_dialog:
        with ui.card().classes("viewer-card w-[680px] max-w-[92vw] p-4 gap-3"):
            issue_container = ui.column().classes("w-full gap-2")

    def _open_issue_modal(row_dict: dict[str, Any]) -> None:
        issue_container.clear()
        with issue_container:
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                ui.label(
                    f"{row_dict.get('symbol')} · {row_dict.get('ym_label')} ({row_dict.get('status')})"
                ).classes("section-title text-subtitle1 font-semibold")
                ui.button(icon="close", on_click=issue_dialog.close).props(
                    'flat round dense aria-label="Close catalog detail dialog"'
                ).classes("hit-expand")
            ui.separator().classes("hairline-divider")
            with ui.column().classes("inset-well w-full p-3 gap-1 text-caption font-mono"):
                ui.label(f"Bar Type: {row_dict.get('bar_type') or '—'}")
                ui.label(f"Source File: {row_dict.get('source_file_path') or '—'}").classes("break-all")
                ui.label(f"Catalog File: {row_dict.get('catalog_file_path') or '—'}").classes("break-all")
                ui.label(
                    f"Raw Bars: {row_dict.get('raw_bar_count')} | "
                    f"Catalog Bars: {row_dict.get('catalog_bar_count')} | "
                    f"Δ: {row_dict.get('bar_count_delta')}"
                )
            full_issue = str(row_dict.get("full_issue") or "")
            if full_issue:
                ui.label("Mismatch / Error Detail").classes(
                    "text-caption font-semibold uppercase tracking-wide mt-1"
                ).style("color: var(--accent-rose);")
                with ui.column().classes("inset-well w-full p-3"):
                    ui.label(full_issue).classes("font-mono text-caption break-all").style(
                        "color: var(--text-primary);"
                    )
            else:
                ui.label("No mismatch or error recorded for this file.").classes(
                    "text-caption"
                ).style("color: var(--text-secondary);")
        issue_dialog.open()

    with ui.card().classes("viewer-card w-full p-2.5"):
        with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
            status_select = (
                ui.select(
                    options=[
                        "transformed",
                        "audited_match",
                        "replaced",
                        "failed",
                        "skipped_empty",
                        "missing_raw",
                    ],
                    label="Status",
                    multiple=True,
                    value=[],
                    on_change=lambda e: (
                        setattr(
                            state,
                            "catalog_status_filter",
                            list(e.value) if e.value else [],
                        ),
                        refresh(),
                    ),
                )
                .props("dense outlined stack-label options-dense use-chips clearable")
                .classes("w-72")
            )
            year_select = (
                ui.select(
                    options=[],
                    label="Year",
                    value=None,
                    on_change=lambda e: (
                        setattr(state, "catalog_year_filter", e.value),
                        refresh(),
                    ),
                )
                .props("dense outlined stack-label options-dense clearable")
                .classes("w-28")
            )
            month_select = (
                ui.select(
                    options=list(range(1, 13)),
                    label="Month",
                    value=None,
                    on_change=lambda e: (
                        setattr(state, "catalog_month_filter", e.value),
                        refresh(),
                    ),
                )
                .props("dense outlined stack-label options-dense clearable")
                .classes("w-24")
            )
            with ui.element("div").classes("toolbar-toggle-box"):
                mismatch_switch = ui.switch(
                    "Mismatch Only",
                    value=state.catalog_mismatch_only,
                    on_change=lambda e: (
                        setattr(state, "catalog_mismatch_only", bool(e.value)),
                        refresh(),
                    ),
                ).props("dense color=amber")

            def _clear() -> None:
                state.catalog_status_filter = []
                state.catalog_mismatch_only = False
                state.catalog_year_filter = None
                state.catalog_month_filter = None
                status_select.value = []
                mismatch_switch.value = False
                year_select.value = None
                month_select.value = None
                status_select.update()
                mismatch_switch.update()
                year_select.update()
                month_select.update()
                refresh()

            ui.button("Clear", icon="clear_all", on_click=_clear).props(
                "dense outline no-caps"
            ).classes("btn-icon-left")

            filter_status = ui.label("").classes(
                "text-caption font-mono ml-auto"
            ).style("color: var(--text-muted);")

    with ui.card().classes("viewer-card w-full p-2.5"):
        table = (
            ui.table(
                columns=CATALOG_FILE_COLUMNS,
                rows=[],
                row_key="row_key",
                pagination={
                    "rowsPerPage": 50,
                    "sortBy": "ym_label",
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
            "body-cell-status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'transformed' || props.value === 'audited_match' ? 'teal-5' : (props.value === 'replaced' ? 'purple-4' : (props.value === 'failed' || props.value === 'missing_raw' ? 'red-5' : 'grey-6'))"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-sync_status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'up_to_date' ? 'teal-5' : (props.value === 'stale' ? 'amber-6' : (props.value === 'failed' || props.value === 'missing_raw' ? 'red-5' : 'grey-6'))"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-bar_count_delta",
            """
            <q-td :props="props" class="font-mono text-right">
              <span :class="props.value !== '—' && props.value !== 0 ? 'text-red-4 font-bold' : 'text-grey-4'">
                {{ props.value }}
              </span>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-timestamps_label",
            """
            <q-td :props="props">
              <q-badge
                v-if="props.value !== '—'"
                :color="props.value === 'match' ? 'teal-5' : 'red-5'"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
              <span v-else class="text-grey-6">—</span>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-disk_status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'present' ? 'teal-5' : (props.value === 'missing' ? 'red-5' : 'blue-grey-6')"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )

        def _on_row_click(e: Any) -> None:
            args = e.args if hasattr(e, "args") else None
            if not isinstance(args, (list, tuple)) or len(args) < 2:
                return
            row_dict = args[1]
            if isinstance(row_dict, dict):
                _open_issue_modal(row_dict)

        table.on("rowClick", _on_row_click)

    def sync_options() -> None:
        years = state.snapshot.available_years if state.snapshot is not None else []
        year_select.options = years
        if state.catalog_year_filter not in years:
            state.catalog_year_filter = None
        year_select.value = state.catalog_year_filter
        year_select.update()

    def refresh() -> None:
        filtered = state.filtered_catalog_files()
        total = len(state.snapshot.catalog_files) if state.snapshot is not None else 0
        table.rows = catalog_files_to_table_dicts(filtered, state.catalog_disk_status)
        table.update()
        if total > 0:
            filter_status.set_text(
                f"Showing {len(filtered):,} of {total:,} catalog records"
            )
        else:
            filter_status.set_text("")

    return CatalogFilesTabController(refresh=refresh, sync_options=sync_options)
