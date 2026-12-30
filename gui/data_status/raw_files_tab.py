"""Raw Data Files tab for the /data page."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from gui.data_status.state import (
    DataStatusState,
    RAW_FILE_COLUMNS,
    ROWS_PER_PAGE_OPTIONS,
    extract_table_row_payload,
    format_page_range,
    raw_files_to_table_dicts,
)


@dataclass(frozen=True)
class RawFilesTabController:
    refresh: Callable[[], None]
    sync_options: Callable[[], None]
    set_loading: Callable[[bool], None]


def build_raw_files_tab(
    state: DataStatusState,
    *,
    on_open_symbol: Callable[[str], None],
    on_query_change: Callable[[int], Awaitable[None]],
    on_inspect_file: Callable[[str, str], None] | None = None,
) -> RawFilesTabController:
    """Render the Raw Data Files tab with lazy server-side pagination."""
    audit_select: ui.select
    transform_select: ui.select
    year_select: ui.select
    month_select: ui.select
    filter_status: ui.label
    prev_btn: ui.button
    next_btn: ui.button
    tab_spinner: ui.spinner

    with ui.card().classes("viewer-card w-full p-2.5"):
        with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
            audit_select = (
                ui.select(
                    options={
                        "audited": "Audited",
                        "checked_only": "Checked Only",
                        "unknown": "Unknown",
                    },
                    label="Audit Status",
                    value=None,
                    on_change=lambda e: (
                        setattr(state, "raw_audit_filter", e.value),
                        on_query_change(0),
                    ),
                )
                .props("dense outlined stack-label options-dense clearable")
                .classes("w-36")
            )
            transform_select = (
                ui.select(
                    options={
                        "up_to_date": "Up to Date",
                        "stale": "Stale",
                        "not_transformed": "Not Transformed",
                        "failed": "Failed",
                        "missing_raw": "Missing Raw",
                        "skipped_empty": "Skipped Empty",
                        "pending_audit": "Pending Audit",
                    },
                    label="Transform Status",
                    value=None,
                    on_change=lambda e: (
                        setattr(state, "raw_transform_filter", e.value),
                        on_query_change(0),
                    ),
                )
                .props("dense outlined stack-label options-dense clearable")
                .classes("w-44")
            )
            year_select = (
                ui.select(
                    options=[],
                    label="Year",
                    value=None,
                    on_change=lambda e: (
                        setattr(state, "raw_year_filter", e.value),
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
                        setattr(state, "raw_month_filter", e.value),
                        on_query_change(0),
                    ),
                )
                .props("dense outlined stack-label options-dense clearable")
                .classes("w-24")
            )

            async def _clear() -> None:
                state.raw_audit_filter = None
                state.raw_transform_filter = None
                state.raw_year_filter = None
                state.raw_month_filter = None
                audit_select.value = None
                transform_select.value = None
                year_select.value = None
                month_select.value = None
                audit_select.update()
                transform_select.update()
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
                on_click=lambda: on_query_change(max(0, state.raw_offset - state.page_limit)),
            ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")
            next_btn = ui.button(
                "Next",
                icon="chevron_right",
                on_click=lambda: on_query_change(state.raw_offset + state.page_limit),
            ).props("dense outline no-caps size=sm").classes("btn-icon-left hit-expand")

    with ui.card().classes("viewer-card w-full p-2.5"):
        table = (
            ui.table(
                columns=RAW_FILE_COLUMNS,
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
            "body-cell-audit_status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'audited' ? 'teal-5' : (props.value === 'checked_only' ? 'amber-6' : 'grey-6')"
                outline
                class="font-mono"
              >
                {{ props.value === 'audited' ? 'audited' : (props.value === 'checked_only' ? 'checked' : 'unknown') }}
              </q-badge>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-transform_status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'up_to_date' ? 'teal-5' : (props.value === 'stale' ? 'amber-6' : (props.value === 'failed' || props.value === 'missing_raw' ? 'red-5' : (props.value === 'not_transformed' ? 'light-blue-5' : 'grey-6')))"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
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
        table.add_slot(
            "body-cell-file_path",
            """
            <q-td :props="props" class="font-mono text-caption text-grey-5" style="max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
              <span :title="props.value">{{ props.value }}</span>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-inspect",
            f"""
            <q-td :props="props" @click.stop>
              <q-btn
                v-if="props.row.file_path"
                flat dense round size="sm" icon="table_view" color="teal-3"
                aria-label="Inspect raw parquet file"
                @click.stop="$event.view.getElement({table.id}).$emit('inspect_raw', props.row)"
              />
              <span v-else class="text-grey-6">—</span>
            </q-td>
            """,
        )

        def _on_inspect_raw(e: Any) -> None:
            if on_inspect_file is None:
                return
            row_dict = extract_table_row_payload(e.args if hasattr(e, "args") else None)
            if row_dict is None:
                return
            file_path = str(row_dict.get("file_path") or "").strip()
            if not file_path:
                return
            title = f"{row_dict.get('symbol') or ''} · {row_dict.get('ym_label') or ''} (Raw)"
            on_inspect_file(file_path, title)

        table.on("inspect_raw", _on_inspect_raw)

        def _on_row_click(e: Any) -> None:
            args = e.args if hasattr(e, "args") else None
            if not isinstance(args, (list, tuple)) or len(args) < 2:
                return
            row_dict = args[1]
            if isinstance(row_dict, dict) and row_dict.get("symbol"):
                on_open_symbol(str(row_dict["symbol"]))

        table.on("rowClick", _on_row_click)

    def sync_options() -> None:
        years = state.snapshot.available_years if state.snapshot is not None else []
        year_select.options = years
        if state.raw_year_filter not in years:
            state.raw_year_filter = None
        year_select.value = state.raw_year_filter
        year_select.update()

    def set_loading(loading: bool) -> None:
        tab_spinner.set_visibility(loading)
        if loading:
            prev_btn.disable()
            next_btn.disable()
        else:
            prev_btn.set_enabled(state.raw_offset > 0)
            next_btn.set_enabled(
                state.raw_offset + len(state.raw_page_rows) < state.raw_total
            )

    def refresh() -> None:
        rows = state.raw_page_rows
        table.rows = raw_files_to_table_dicts(rows, state.raw_disk_status)
        table.update()
        if not state.raw_loaded:
            total = state.snapshot.summary.raw_total_files if state.snapshot else 0
            filter_status.set_text(
                f"{total:,} raw files (open tab to load page)" if total > 0 else "0 raw files"
            )
        else:
            filter_status.set_text(
                format_page_range(state.raw_offset, len(rows), state.raw_total, "raw files")
            )
        prev_btn.set_enabled(state.raw_offset > 0)
        next_btn.set_enabled(state.raw_offset + len(rows) < state.raw_total)

    return RawFilesTabController(
        refresh=refresh,
        sync_options=sync_options,
        set_loading=set_loading,
    )
