"""Transformed Catalog Files tab for the /data page."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from gui.data_status.state import (
    CATALOG_FILE_COLUMNS,
    DataStatusState,
    ROWS_PER_PAGE_OPTIONS,
    catalog_files_to_table_dicts,
    format_page_range,
)


@dataclass(frozen=True)
class CatalogFilesTabController:
    refresh: Callable[[], None]
    sync_options: Callable[[], None]
    set_loading: Callable[[bool], None]


def build_catalog_files_tab(
    state: DataStatusState,
    *,
    on_query_change: Callable[[int], Awaitable[None]],
    on_inspect_pair: Callable[[str, str | None, str | None, str], None] | None = None,
) -> CatalogFilesTabController:
    """Render the Transformed Catalog Files tab with server-side pagination."""
    status_select: ui.select
    mismatch_switch: ui.switch
    year_select: ui.select
    month_select: ui.select
    filter_status: ui.label
    prev_btn: ui.button
    next_btn: ui.button
    tab_spinner: ui.spinner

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
            historical_mismatch = str(row_dict.get("historical_mismatch") or "")
            if full_issue:
                ui.label("Mismatch / Error Detail").classes(
                    "text-caption font-semibold uppercase tracking-wide mt-1"
                ).style("color: var(--accent-rose);")
                with ui.column().classes("inset-well w-full p-3"):
                    ui.label(full_issue).classes("font-mono text-caption break-all").style(
                        "color: var(--text-primary);"
                    )
            if historical_mismatch:
                ui.label("Resolved on replace (previous mismatch)").classes(
                    "text-caption font-semibold uppercase tracking-wide mt-1"
                ).style("color: var(--text-secondary);")
                with ui.column().classes("inset-well w-full p-3"):
                    ui.label(historical_mismatch).classes(
                        "font-mono text-caption break-all"
                    ).style("color: var(--text-secondary);")
            if not full_issue and not historical_mismatch:
                ui.label("No mismatch or error recorded for this file.").classes(
                    "text-caption"
                ).style("color: var(--text-secondary);")

            raw_p = str(row_dict.get("source_file_path") or "").strip() or None
            cat_p = str(row_dict.get("catalog_file_path") or "").strip() or None
            inspect_cb = on_inspect_pair
            if inspect_cb is not None and (raw_p or cat_p):
                title = f"{row_dict.get('symbol') or ''} · {row_dict.get('ym_label') or ''}"
                ui.separator().classes("hairline-divider mt-1")
                with ui.row().classes("w-full items-center gap-2 wrap"):
                    raw_btn = ui.button(
                        "Inspect Raw",
                        icon="description",
                        on_click=lambda _e, cb=inspect_cb, t=title, rp=raw_p, cp=cat_p: cb(
                            t, rp, cp, "raw"
                        ),
                    ).props("dense outline no-caps color=secondary").classes("btn-icon-left")
                    if not raw_p:
                        raw_btn.disable()
                    cat_btn = ui.button(
                        "Inspect Catalog",
                        icon="storage",
                        on_click=lambda _e, cb=inspect_cb, t=title, rp=raw_p, cp=cat_p: cb(
                            t, rp, cp, "catalog"
                        ),
                    ).props("dense outline no-caps color=primary").classes("btn-icon-left")
                    if not cat_p:
                        cat_btn.disable()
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
                        on_query_change(0),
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
                        on_query_change(0),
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
                        on_query_change(0),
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
                        on_query_change(0),
                    ),
                ).props("dense color=amber")

            async def _clear() -> None:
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
                await on_query_change(0)

            ui.button("Clear", icon="clear_all", on_click=_clear).props(
                "dense outline no-caps"
            ).classes("btn-icon-left")

            tab_spinner = ui.spinner(size="sm", color="primary")
            tab_spinner.set_visibility(False)

            filter_status = ui.label("").classes(
                "text-caption font-mono tabular-nums ml-auto"
            ).style("color: var(--text-muted);")
            prev_btn = ui.button(
                "Prev",
                icon="chevron_left",
                on_click=lambda: on_query_change(
                    max(0, state.catalog_offset - state.page_limit)
                ),
            ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")
            next_btn = ui.button(
                "Next",
                icon="chevron_right",
                on_click=lambda: on_query_change(state.catalog_offset + state.page_limit),
            ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")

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

    def set_loading(loading: bool) -> None:
        tab_spinner.set_visibility(loading)
        if loading:
            prev_btn.disable()
            next_btn.disable()
        else:
            prev_btn.set_enabled(state.catalog_offset > 0)
            next_btn.set_enabled(
                state.catalog_offset + len(state.catalog_page_rows) < state.catalog_total
            )

    def refresh() -> None:
        rows = state.catalog_page_rows
        table.rows = catalog_files_to_table_dicts(rows, state.catalog_disk_status)
        table.update()
        filter_status.set_text(
            format_page_range(
                state.catalog_offset, len(rows), state.catalog_total, "catalog records"
            )
        )
        prev_btn.set_enabled(state.catalog_offset > 0)
        next_btn.set_enabled(state.catalog_offset + len(rows) < state.catalog_total)

    return CatalogFilesTabController(
        refresh=refresh,
        sync_options=sync_options,
        set_loading=set_loading,
    )
