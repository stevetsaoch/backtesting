"""Per-symbol drill-down dialog showing Year x Month raw vs. catalog status matrix."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from loguru import logger
from nicegui import run, ui

from gui.components.ui_helpers import UiTone, render_status_badge
from gui.data_status.loader import (
    build_symbol_month_matrix,
    load_symbol_status_files,
    verify_symbol_disk_status,
)
from gui.data_status.state import DataStatusState, extract_table_row_payload
from gui.models import CatalogFileStatusRow, RawFileStatusRow

_MATRIX_COLUMNS: list[dict[str, Any]] = [
    {"name": "ym_label", "label": "Month", "field": "ym_label", "align": "left", "sortable": True},
    {"name": "raw_audit_status", "label": "Raw Audit", "field": "raw_audit_status", "align": "left", "sortable": True},
    {"name": "transform_status", "label": "Catalog Sync", "field": "transform_status", "align": "left", "sortable": True},
    {"name": "raw_disk_status", "label": "Raw Disk", "field": "raw_disk_status", "align": "left", "sortable": True},
    {"name": "catalog_disk_status", "label": "Catalog Disk", "field": "catalog_disk_status", "align": "left", "sortable": True},
    {"name": "issue", "label": "Issue", "field": "issue", "align": "left", "sortable": False},
    {"name": "inspect", "label": "Inspect", "field": "ym_label", "align": "center", "sortable": False},
]


def _asset_tone(status: str) -> UiTone:
    st = status.lower()
    if st == "active":
        return "teal"
    if st == "inactive":
        return "slate"
    return "neutral"


class SymbolDetailDialog:
    """Modal drill-down showing metadata, Year x Month status matrix, and on-demand disk check."""

    def __init__(
        self,
        state: DataStatusState,
        *,
        on_disk_updated: Callable[[], None],
        on_inspect_pair: Callable[[str, str | None, str | None, str], None] | None = None,
    ) -> None:
        self._state = state
        self._on_disk_updated = on_disk_updated
        self._on_inspect_pair = on_inspect_pair
        self._dialog = ui.dialog()
        self._container = ui.column().classes("w-full gap-2")
        with self._dialog:
            with ui.card().classes(
                "viewer-card w-[860px] max-w-[94vw] max-h-[88vh] overflow-y-auto p-4 gap-3"
            ):
                self._container = ui.column().classes("w-full gap-3")

    def open_for(self, symbol: str) -> None:
        snap = self._state.snapshot
        if snap is None:
            return
        asset = next(
            (a for a in self._state.assets_page_rows if a.symbol == symbol),
            next((a for a in snap.assets if a.symbol == symbol), None),
        )
        sym_raw: list[RawFileStatusRow] = []
        sym_cat: list[CatalogFileStatusRow] = []

        self._container.clear()
        with self._container:
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                with ui.row().classes("items-center gap-2 wrap"):
                    ui.label(symbol).classes(
                        "section-title text-h6 font-mono font-bold"
                    ).style("color: var(--text-primary);")
                    if asset is not None:
                        render_status_badge(
                            asset.asset_status,
                            tone=_asset_tone(asset.asset_status),
                        )
                        render_status_badge(asset.exchange, tone="cyan")
                        if asset.name:
                            ui.label(asset.name).classes("text-caption").style(
                                "color: var(--text-secondary);"
                            )
                ui.button(icon="close", on_click=self._dialog.close).props(
                    'flat round dense aria-label="Close symbol detail dialog"'
                ).classes("hit-expand")

            if asset is not None:
                with ui.row().classes("inset-well w-full px-3 py-2 gap-4 wrap text-caption font-mono"):
                    ui.label(f"Class: {asset.asset_class}")
                    ui.label(f"UUID: {asset.asset_id or '—'}")
                    ui.label(f"Last Checked: {asset.last_checked_at or '—'}")
                    ui.label(f"Last Audited: {asset.last_audited_at or '—'}")
                    ui.label(f"Has No Data: {asset.has_no_data}")
                    ui.label(f"Inactive Complete: {asset.is_inactive_complete}")

            with ui.row().classes("w-full items-center justify-between gap-2 wrap"):
                with ui.row().classes("items-center gap-2"):
                    verify_btn = ui.button(
                        "Verify Symbol Disk",
                        icon="fact_check",
                    ).props("dense outline no-caps color=secondary").classes("btn-icon-left")
                    verify_btn.disable()
                    verify_spinner = ui.spinner(size="sm", color="secondary")
                    verify_spinner.set_visibility(False)
                    verify_msg = ui.label("Loading symbol months…").classes(
                        "text-caption font-mono"
                    ).style("color: var(--text-muted);")

                with ui.row().classes("items-center gap-2"):
                    qs = urlencode({"symbol": symbol})
                    ui.button(
                        "Open in Viewer",
                        icon="candlestick_chart",
                        on_click=lambda q=qs: ui.navigate.to(f"/viewer?{q}", new_tab=True),
                    ).props("dense outline no-caps color=primary").classes("btn-icon-left")
                    ui.button(
                        "Open in Summary",
                        icon="grid_view",
                        on_click=lambda: ui.navigate.to("/summary", new_tab=True),
                    ).props("dense outline no-caps").classes("btn-icon-left")

            matrix_table = (
                ui.table(
                    columns=_MATRIX_COLUMNS,
                    rows=[],
                    row_key="ym_label",
                    pagination={"rowsPerPage": 24, "sortBy": "ym_label", "descending": True},
                )
                .props("dense flat dark virtual-scroll")
                .classes("data-table w-full")
            )
            matrix_table.add_slot(
                "body-cell-raw_audit_status",
                """
                <q-td :props="props">
                  <q-badge :color="props.value === 'audited' ? 'teal-5' : (props.value === 'checked_only' ? 'amber-6' : 'grey-6')" outline class="font-mono">
                    {{ props.value }}
                  </q-badge>
                </q-td>
                """,
            )
            matrix_table.add_slot(
                "body-cell-transform_status",
                """
                <q-td :props="props">
                  <q-badge :color="props.value === 'up_to_date' ? 'teal-5' : (props.value === 'stale' ? 'amber-6' : (props.value === 'failed' || props.value === 'missing_raw' ? 'red-5' : 'grey-6'))" outline class="font-mono">
                    {{ props.value }}
                  </q-badge>
                </q-td>
                """,
            )
            matrix_table.add_slot(
                "body-cell-raw_disk_status",
                """
                <q-td :props="props">
                  <q-badge :color="props.value === 'present' ? 'teal-5' : (props.value === 'missing' ? 'red-5' : 'blue-grey-6')" outline class="font-mono">
                    {{ props.value }}
                  </q-badge>
                </q-td>
                """,
            )
            matrix_table.add_slot(
                "body-cell-catalog_disk_status",
                """
                <q-td :props="props">
                  <q-badge :color="props.value === 'present' ? 'teal-5' : (props.value === 'missing' ? 'red-5' : 'blue-grey-6')" outline class="font-mono">
                    {{ props.value }}
                  </q-badge>
                </q-td>
                """,
            )
            matrix_table.add_slot(
                "body-cell-inspect",
                f"""
                <q-td :props="props" @click.stop>
                  <div class="row no-wrap justify-center q-gutter-xs">
                    <q-btn
                      v-if="props.row.raw_file_path"
                      flat dense round size="xs" icon="description" color="light-blue-3"
                      aria-label="Inspect raw parquet"
                      @click.stop="$event.view.getElement({matrix_table.id}).$emit('inspect_month_raw', props.row)"
                    >
                      <q-tooltip>Inspect Raw</q-tooltip>
                    </q-btn>
                    <q-btn
                      v-if="props.row.catalog_file_path"
                      flat dense round size="xs" icon="storage" color="teal-3"
                      aria-label="Inspect catalog parquet"
                      @click.stop="$event.view.getElement({matrix_table.id}).$emit('inspect_month_catalog', props.row)"
                    >
                      <q-tooltip>Inspect Catalog</q-tooltip>
                    </q-btn>
                    <span v-if="!props.row.raw_file_path && !props.row.catalog_file_path" class="text-grey-6">—</span>
                  </div>
                </q-td>
                """,
            )

            def _emit_inspect(raw_args: object, initial_side: str) -> None:
                row_dict = extract_table_row_payload(raw_args)
                if self._on_inspect_pair is None or row_dict is None:
                    return
                rp = str(row_dict.get("raw_file_path") or "").strip() or None
                cp = str(row_dict.get("catalog_file_path") or "").strip() or None
                if not rp and not cp:
                    return
                title = f"{symbol} · {row_dict.get('ym_label') or ''}"
                self._on_inspect_pair(title, rp, cp, initial_side)

            matrix_table.on(
                "inspect_month_raw",
                lambda e: _emit_inspect(e.args if hasattr(e, "args") else None, "raw"),
            )
            matrix_table.on(
                "inspect_month_catalog",
                lambda e: _emit_inspect(e.args if hasattr(e, "args") else None, "catalog"),
            )

            def _matrix_rows() -> list[dict[str, Any]]:
                cells = build_symbol_month_matrix(symbol, snap.timeframe, sym_raw, sym_cat)
                return [
                    {
                        "ym_label": cell.ym_label,
                        "raw_audit_status": cell.raw_audit_status,
                        "transform_status": cell.transform_status,
                        "raw_disk_status": self._state.raw_disk_status.get(
                            cell.raw_file_path or "", cell.raw_disk_status
                        ),
                        "catalog_disk_status": self._state.catalog_disk_status.get(
                            cell.catalog_file_path or "", cell.catalog_disk_status
                        ),
                        "raw_file_path": cell.raw_file_path or "",
                        "catalog_file_path": cell.catalog_file_path or "",
                        "issue": cell.error_message or cell.mismatch_reason or "—",
                    }
                    for cell in cells
                ]

            async def _load_symbol_rows() -> None:
                nonlocal sym_raw, sym_cat
                verify_spinner.set_visibility(True)
                try:
                    if snap.source == "postgres_live":
                        sym_raw, sym_cat = await run.io_bound(
                            load_symbol_status_files,
                            self._state.settings,
                            symbol=symbol,
                            timeframe=snap.timeframe,
                        )
                    else:
                        sym_raw = [r for r in snap.raw_files if r.symbol == symbol]
                        sym_cat = [c for c in snap.catalog_files if c.symbol == symbol]
                    matrix_table.rows = _matrix_rows()
                    matrix_table.update()
                    verify_msg.set_text(
                        f"Loaded {len(sym_raw)} raw / {len(sym_cat)} catalog months"
                    )
                    verify_btn.set_enabled(bool(sym_raw or sym_cat))
                except Exception as exc:
                    logger.exception("Failed loading symbol detail for {}", symbol)
                    verify_msg.set_text(f"Load failed: {exc}")
                    ui.notify(f"Failed to load {symbol}: {exc}", type="negative")
                finally:
                    verify_spinner.set_visibility(False)

            async def _run_symbol_disk_check() -> None:
                verify_btn.disable()
                verify_spinner.set_visibility(True)
                verify_msg.set_text("Checking files…")
                try:
                    raw_ym_map, cat_ym_map = await run.io_bound(
                        verify_symbol_disk_status, sym_raw, sym_cat
                    )
                    for r in sym_raw:
                        if r.file_path:
                            self._state.raw_disk_status[r.file_path] = raw_ym_map.get(
                                (r.year, r.month), "missing"
                            )
                    for c in sym_cat:
                        if c.catalog_file_path:
                            self._state.catalog_disk_status[
                                c.catalog_file_path
                            ] = cat_ym_map.get((c.year, c.month), "missing")
                    matrix_table.rows = _matrix_rows()
                    matrix_table.update()
                    missing_cnt = sum(
                        1 for v in raw_ym_map.values() if v == "missing"
                    ) + sum(1 for v in cat_ym_map.values() if v == "missing")
                    verify_msg.set_text(
                        f"Checked {len(raw_ym_map)} raw / {len(cat_ym_map)} catalog ({missing_cnt} missing)"
                    )
                    self._on_disk_updated()
                except Exception as exc:
                    logger.exception("Symbol disk verification failed for {}", symbol)
                    verify_msg.set_text(f"Verify failed: {exc}")
                    ui.notify(f"Disk verification failed: {exc}", type="negative")
                finally:
                    verify_btn.enable()
                    verify_spinner.set_visibility(False)

            verify_btn.on_click(_run_symbol_disk_check)

        self._dialog.open()
        ui.timer(0.01, _load_symbol_rows, once=True)
