"""Reusable NiceGUI Parquet content viewer panel and modal dialog."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from loguru import logger
from nicegui import run, ui

from gui.components.ui_helpers import render_empty_state, render_status_badge
from gui.parquet_viewer.loader import (
    format_file_size,
    read_parquet_metadata,
    read_parquet_page,
    resolve_allowed_path,
    split_parquet_paths,
)
from gui.parquet_viewer.models import (
    DEFAULT_PAGE_SIZE,
    PAGE_SIZE_OPTIONS,
    PARQUET_KIND_LABELS,
    ParquetFileMetadata,
    ParquetPageResult,
    ParquetPair,
    ParquetPairSide,
    ParquetRoot,
    ParquetViewMode,
)
from gui.parquet_viewer.state import ParquetViewerState
from gui.settings import GuiSettings

_SCHEMA_COLUMNS: list[dict[str, Any]] = [
    {"name": "name", "label": "Column", "field": "name", "align": "left"},
    {"name": "type_str", "label": "Arrow Type", "field": "type_str", "align": "left"},
    {"name": "nullable", "label": "Nullable", "field": "nullable", "align": "left"},
    {"name": "decoding", "label": "Decoded As", "field": "decoding", "align": "left"},
]


def _load_bundle_sync(
    raw_path: str,
    roots: list[ParquetRoot],
    *,
    mode: ParquetViewMode,
    page_index: int,
    page_size: int,
    filter_text: str,
    filter_column: str | None,
) -> tuple[ParquetFileMetadata, ParquetPageResult]:
    resolved, matched_root = resolve_allowed_path(raw_path, roots, expect_file=True)
    metadata = read_parquet_metadata(resolved, root=matched_root)
    page = read_parquet_page(
        resolved,
        mode=mode,
        page_index=page_index,
        page_size=page_size,
        filter_text=filter_text,
        filter_column=filter_column,
    )
    return metadata, page


def _load_page_sync(
    resolved_path: str,
    *,
    mode: ParquetViewMode,
    page_index: int,
    page_size: int,
    filter_text: str,
    filter_column: str | None,
) -> ParquetPageResult:
    return read_parquet_page(
        Path(resolved_path),
        mode=mode,
        page_index=page_index,
        page_size=page_size,
        filter_text=filter_text,
        filter_column=filter_column,
    )


def _schema_rows(metadata: ParquetFileMetadata) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for col in metadata.columns:
        if col.is_fixed128:
            sign = "signed" if col.signed_fixed128 else "unsigned"
            decoding = f"fixed128 ({sign} / 1e16)"
        elif col.is_ns_timestamp:
            decoding = "UTC + ET columns"
        else:
            decoding = "passthrough"
        out.append(
            {
                "name": col.name,
                "type_str": col.type_str,
                "nullable": "yes" if col.nullable else "no",
                "decoding": decoding,
            }
        )
    return out


class ParquetViewerPanel:
    """Reusable Parquet file viewer panel (embedded in /parquet or a modal)."""

    def __init__(
        self,
        settings: GuiSettings,
        *,
        show_open_in_page_link: bool = False,
        on_close: Callable[[], object] | None = None,
        table_max_height: str = "56vh",
    ) -> None:
        self.state = ParquetViewerState(settings)
        self._show_open_in_page_link = show_open_in_page_link
        self._on_close = on_close
        self._table_max_height = table_max_height

        self._root_container: ui.column
        self._pair_bar: ui.row
        self._meta_bar: ui.row
        self._schema_expansion: ui.expansion
        self._schema_table: ui.table
        self._mode_toggle: ui.toggle
        self._page_size_select: ui.select
        self._filter_col_select: ui.select
        self._filter_input: ui.input
        self._first_btn: ui.button
        self._prev_btn: ui.button
        self._next_btn: ui.button
        self._last_btn: ui.button
        self._range_label: ui.label
        self._spinner: ui.spinner
        self._table_box: ui.column
        self._table: ui.table
        self._status_label: ui.label

        self._build()

    def _build(self) -> None:
        with ui.column().classes("w-full gap-2.5") as root:
            self._root_container = root

            # Optional Raw / Catalog pair switcher + multi-file selector
            self._pair_bar = ui.row().classes(
                "w-full items-center gap-2 wrap inset-well px-2.5 py-1.5"
            )
            self._pair_bar.set_visibility(False)

            # Metadata & actions strip
            self._meta_bar = ui.row().classes(
                "w-full items-center justify-between gap-2 wrap"
            )

            # Controls toolbar (uniform 36px height)
            with ui.card().classes("viewer-card w-full p-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    self._mode_toggle = ui.toggle(
                        {"decoded": "Decoded", "raw": "Raw"},
                        value=self.state.mode,
                        on_change=lambda e: ui.timer(
                            0.01,
                            lambda v=e.value: self._on_mode_change(str(v or "decoded")),
                            once=True,
                        ),
                    ).props("dense no-caps toggle-color=primary")

                    self._page_size_select = (
                        ui.select(
                            options=[int(n) for n in PAGE_SIZE_OPTIONS],
                            value=self.state.page_size,
                            label="Rows",
                            on_change=lambda e: ui.timer(
                                0.01,
                                lambda v=e.value: self._on_page_size_change(
                                    int(v or DEFAULT_PAGE_SIZE)
                                ),
                                once=True,
                            ),
                        )
                        .props("dense outlined stack-label options-dense")
                        .classes("w-24")
                    )

                    self._filter_col_select = (
                        ui.select(
                            options={"": "All columns"},
                            value="",
                            label="Column",
                            on_change=lambda e: setattr(
                                self.state,
                                "filter_column",
                                str(e.value) if e.value else None,
                            ),
                        )
                        .props("dense outlined stack-label options-dense")
                        .classes("w-40")
                    )

                    self._filter_input = (
                        ui.input(
                            placeholder="Filter text… (Enter)",
                            value="",
                        )
                        .props("dense outlined clearable")
                        .classes("flex-1 min-w-[160px]")
                    )
                    self._filter_input.on(
                        "keydown.enter",
                        lambda _: ui.timer(0.01, self._apply_filter, once=True),
                    )
                    self._filter_input.on(
                        "clear",
                        lambda _: ui.timer(0.01, self._clear_filter, once=True),
                    )

                    ui.button(
                        "Filter",
                        icon="filter_alt",
                        on_click=self._apply_filter,
                    ).props("dense outline no-caps color=secondary").classes(
                        "btn-icon-left"
                    )

                    self._spinner = ui.spinner(size="sm", color="primary")
                    self._spinner.set_visibility(False)

                with ui.row().classes(
                    "w-full items-center justify-between gap-2 pt-2 wrap"
                ):
                    self._range_label = ui.label("No file selected").classes(
                        "text-caption font-mono tabular-nums"
                    ).style("color: var(--text-secondary);")

                    with ui.row().classes("items-center gap-1"):
                        self._first_btn = ui.button(
                            icon="first_page",
                            on_click=lambda: self._go_to_page(0),
                        ).props('dense flat round size=sm aria-label="First page"')
                        self._prev_btn = ui.button(
                            icon="chevron_left",
                            on_click=lambda: self._go_to_page(self.state.page_index - 1),
                        ).props('dense flat round size=sm aria-label="Previous page"')
                        self._next_btn = ui.button(
                            icon="chevron_right",
                            on_click=lambda: self._go_to_page(self.state.page_index + 1),
                        ).props('dense flat round size=sm aria-label="Next page"')
                        self._last_btn = ui.button(
                            icon="last_page",
                            on_click=self._go_to_last_page,
                        ).props('dense flat round size=sm aria-label="Last page"')

            # Expandable schema section
            self._schema_expansion = ui.expansion(
                "Arrow Schema",
                icon="schema",
                value=False,
            ).classes("viewer-card w-full text-caption")
            with self._schema_expansion:
                self._schema_table = (
                    ui.table(
                        columns=_SCHEMA_COLUMNS,
                        rows=[],
                        row_key="name",
                        pagination={"rowsPerPage": 50},
                    )
                    .props("dense flat dark hide-bottom")
                    .classes("data-table w-full font-mono text-caption")
                )

            # Data table container
            self._table_box = ui.column().classes("w-full gap-2")
            with self._table_box:
                self._table = self._create_data_table([], [])

            self._status_label = ui.label("").classes(
                "text-caption font-mono break-all"
            ).style("color: var(--text-muted);")

        self._render_meta_bar()
        self._update_pagination_buttons()

    def _create_data_table(
        self,
        column_names: list[str],
        rows: list[dict[str, str]],
    ) -> ui.table:
        columns: list[dict[str, Any]] = [
            {
                "name": "_row_idx",
                "label": "#",
                "field": "_row_idx",
                "align": "right",
                "classes": "font-mono text-grey-5",
            }
        ]
        for col in column_names:
            columns.append(
                {
                    "name": col,
                    "label": col,
                    "field": col,
                    "align": "left",
                    "classes": "font-mono whitespace-nowrap",
                    "headerClasses": "font-mono whitespace-nowrap",
                }
            )
        return (
            ui.table(
                columns=columns,
                rows=rows,
                row_key="_row_idx",
                pagination={"rowsPerPage": 0},
            )
            .props("dense flat dark virtual-scroll hide-bottom")
            .classes("data-table w-full")
            .style(f"max-height: {self._table_max_height};")
        )

    def _set_loading(self, loading: bool) -> None:
        self.state.is_loading = loading
        self._spinner.set_visibility(loading)
        if loading:
            self._first_btn.disable()
            self._prev_btn.disable()
            self._next_btn.disable()
            self._last_btn.disable()
        else:
            self._update_pagination_buttons()

    def _update_pagination_buttons(self) -> None:
        page = self.state.page_result
        if page is None or page.error is not None or page.filtered_total == 0:
            self._first_btn.disable()
            self._prev_btn.disable()
            self._next_btn.disable()
            self._last_btn.disable()
            return
        self._first_btn.set_enabled(page.page_index > 0)
        self._prev_btn.set_enabled(page.page_index > 0)
        self._next_btn.set_enabled(page.page_index + 1 < page.total_pages)
        self._last_btn.set_enabled(page.page_index + 1 < page.total_pages)

    def _render_pair_bar(self) -> None:
        self._pair_bar.clear()
        pair = self.state.pair
        if pair is None or (not pair.has_both and len(self.state.paths_for_side(self.state.active_side)) <= 1):
            self._pair_bar.set_visibility(False)
            return

        self._pair_bar.set_visibility(True)
        with self._pair_bar:
            if pair.has_both:
                ui.label("Source:").classes("text-caption").style(
                    "color: var(--text-muted);"
                )
                ui.toggle(
                    {"raw": "Raw", "catalog": "Catalog"},
                    value=self.state.active_side,
                    on_change=lambda e: ui.timer(
                        0.01,
                        lambda v=e.value: self._switch_pair_side(
                            "catalog" if v == "catalog" else "raw"
                        ),
                        once=True,
                    ),
                ).props("dense no-caps toggle-color=secondary")

            side_paths = self.state.paths_for_side(self.state.active_side)
            if len(side_paths) > 1:
                opts = {p: Path(p).name for p in side_paths}
                selected = (
                    self.state.current_path
                    if self.state.current_path in opts
                    else side_paths[0]
                )
                ui.select(
                    options=opts,
                    value=selected,
                    label=f"Part ({len(side_paths)})",
                    on_change=lambda e: ui.timer(
                        0.01,
                        lambda v=e.value: self.load_path(str(v)) if v else None,
                        once=True,
                    ),
                ).props("dense outlined stack-label options-dense").classes(
                    "min-w-[260px] flex-1"
                )

    def _render_meta_bar(self) -> None:
        self._meta_bar.clear()
        meta = self.state.metadata
        with self._meta_bar:
            with ui.row().classes("items-center gap-2 wrap flex-1 min-w-0"):
                if meta is not None:
                    ui.label(meta.filename).classes(
                        "section-title text-subtitle1 font-mono font-semibold break-all"
                    ).style("color: var(--text-primary);")
                    if meta.root_label:
                        render_status_badge(meta.root_label, tone="cyan")
                    render_status_badge(
                        PARQUET_KIND_LABELS[meta.kind],
                        tone="teal" if meta.kind == "nautilus_bars" else "neutral",
                    )
                    ui.label(format_file_size(meta.size_bytes)).classes(
                        "text-caption font-mono tabular-nums"
                    ).style("color: var(--text-secondary);")
                    ui.label(f"{meta.num_rows:,} rows").classes(
                        "text-caption font-mono tabular-nums"
                    ).style("color: var(--text-secondary);")
                    ui.label(f"{meta.num_row_groups:,} row groups").classes(
                        "text-caption font-mono tabular-nums"
                    ).style("color: var(--text-muted);")
                elif self.state.pair is not None and self.state.pair.title:
                    ui.label(self.state.pair.title).classes(
                        "section-title text-subtitle1 font-semibold"
                    ).style("color: var(--text-primary);")
                else:
                    ui.label("Parquet Inspector").classes(
                        "section-title text-subtitle1 font-semibold"
                    ).style("color: var(--text-primary);")

            with ui.row().classes("items-center gap-2"):
                if self._show_open_in_page_link and self.state.current_path:
                    qs = urlencode({"path": self.state.current_path})
                    ui.button(
                        "Open in /parquet",
                        icon="open_in_new",
                        on_click=lambda q=qs: ui.navigate.to(f"/parquet?{q}", new_tab=True),
                    ).props("dense outline no-caps color=primary").classes("btn-icon-left")
                if self._on_close is not None:
                    ui.button(icon="close", on_click=self._on_close).props(
                        'flat round dense aria-label="Close parquet viewer"'
                    ).classes("hit-expand")

    def _sync_filter_columns(self, column_names: list[str]) -> None:
        opts: dict[str, str] = {"": "All columns"}
        for c in column_names:
            opts[c] = c
        self._filter_col_select.options = opts
        if self.state.filter_column and self.state.filter_column not in column_names:
            self.state.filter_column = None
        self._filter_col_select.value = self.state.filter_column or ""
        self._filter_col_select.update()

    def _render_table_state(self) -> None:
        self._table_box.clear()
        page = self.state.page_result
        err = self.state.error_message or (page.error if page is not None else None)
        with self._table_box:
            if err:
                render_empty_state(
                    "error_outline",
                    "Unable to Open Parquet File",
                    err,
                    tone="rose",
                )
                return
            if page is None:
                render_empty_state(
                    "table_view",
                    "No Parquet File Selected",
                    "Select a file from the browser or enter an allow-listed Parquet path.",
                    tone="slate",
                )
                return
            if page.total_rows == 0:
                render_empty_state(
                    "inbox",
                    "Empty Parquet File",
                    "This file contains 0 rows.",
                    tone="amber",
                )
                return
            if page.filter_active and page.filtered_total == 0:
                render_empty_state(
                    "search_off",
                    "No Matching Rows",
                    f"No rows matched filter '{page.filter_text}'.",
                    action_label="Clear Filter",
                    on_action=self._clear_filter,
                    tone="slate",
                )
                return
            self._table = self._create_data_table(page.column_names, page.rows)

    def _render_range_label(self) -> None:
        page = self.state.page_result
        if page is None or page.error is not None:
            self._range_label.set_text("No rows loaded")
            return
        if page.total_rows == 0:
            self._range_label.set_text("0 rows")
            return
        if page.filtered_total == 0:
            self._range_label.set_text(
                f"0 matches of {page.total_rows:,} rows"
            )
            return
        start_1 = page.start_row + 1
        end_1 = page.end_row
        if page.filter_active:
            trunc_note = " (scan capped)" if page.filter_truncated else ""
            self._range_label.set_text(
                f"Matches {start_1:,}–{end_1:,} of {page.filtered_total:,}{trunc_note} "
                f"· Page {page.page_index + 1}/{page.total_pages}"
            )
        else:
            self._range_label.set_text(
                f"Rows {start_1:,}–{end_1:,} of {page.total_rows:,} "
                f"· Page {page.page_index + 1}/{page.total_pages}"
            )

    def _render_schema(self) -> None:
        meta = self.state.metadata
        if meta is None:
            self._schema_expansion.props('label="Arrow Schema"')
            self._schema_table.rows = []
            self._schema_table.update()
            return
        self._schema_expansion.props(
            f'label="Arrow Schema ({len(meta.columns)} columns)"'
        )
        self._schema_table.rows = _schema_rows(meta)
        self._schema_table.update()

    async def load_path(
        self,
        raw_path: str,
        *,
        reset_page: bool = True,
        pair: ParquetPair | None = None,
        side: ParquetPairSide | None = None,
    ) -> None:
        """Validate and load a Parquet file (metadata + current page) off the event loop."""
        if pair is not None:
            self.state.pair = pair
        if side is not None:
            self.state.active_side = side

        self.state.current_path = raw_path.strip()
        if reset_page:
            self.state.page_index = 0
        self.state.error_message = None
        self.state.load_generation += 1
        gen = self.state.load_generation

        self._render_pair_bar()
        self._set_loading(True)
        self._status_label.set_text(f"Loading {raw_path}…")
        try:
            roots = self.state.refresh_roots()
            meta, page = await run.io_bound(
                _load_bundle_sync,
                raw_path,
                roots,
                mode=self.state.mode,
                page_index=self.state.page_index,
                page_size=self.state.page_size,
                filter_text=self.state.filter_text,
                filter_column=self.state.filter_column,
            )
            if gen != self.state.load_generation:
                return
            self.state.current_path = meta.path
            self.state.metadata = meta
            self.state.page_result = page
            self.state.page_index = page.page_index
            self.state.error_message = page.error
            self._render_meta_bar()
            self._render_pair_bar()
            self._render_schema()
            self._sync_filter_columns(page.column_names)
            self._render_table_state()
            self._render_range_label()
            self._status_label.set_text(meta.path)
        except (PermissionError, FileNotFoundError, ValueError, OSError) as exc:
            if gen != self.state.load_generation:
                return
            logger.warning("Cannot open parquet file {}: {}", raw_path, exc)
            self.state.metadata = None
            self.state.page_result = None
            self.state.error_message = str(exc)
            self._render_meta_bar()
            self._render_schema()
            self._render_table_state()
            self._render_range_label()
            self._status_label.set_text(str(exc))
            ui.notify(str(exc), type="negative")
        except Exception as exc:
            if gen != self.state.load_generation:
                return
            logger.exception("Unexpected error loading parquet file {}", raw_path)
            self.state.metadata = None
            self.state.page_result = None
            self.state.error_message = f"Unexpected error: {exc}"
            self._render_meta_bar()
            self._render_schema()
            self._render_table_state()
            self._render_range_label()
            self._status_label.set_text(self.state.error_message)
        finally:
            if gen == self.state.load_generation:
                self._set_loading(False)

    async def load_pair(self, pair: ParquetPair) -> None:
        """Open a paired Raw/Catalog inspection session."""
        self.state.pair = pair
        side: ParquetPairSide = pair.initial_side
        paths = pair.raw_paths if side == "raw" else pair.catalog_paths
        if not paths:
            side = "catalog" if side == "raw" else "raw"
            paths = pair.raw_paths if side == "raw" else pair.catalog_paths
        self.state.active_side = side
        if not paths:
            self.state.current_path = None
            self.state.metadata = None
            self.state.page_result = None
            self.state.error_message = "No file paths available for this entry."
            self._render_pair_bar()
            self._render_meta_bar()
            self._render_schema()
            self._render_table_state()
            self._render_range_label()
            return
        await self.load_path(paths[0], reset_page=True, pair=pair, side=side)

    async def _reload_current_page(self) -> None:
        meta = self.state.metadata
        if meta is None:
            return
        self.state.load_generation += 1
        gen = self.state.load_generation
        self._set_loading(True)
        try:
            page = await run.io_bound(
                _load_page_sync,
                meta.path,
                mode=self.state.mode,
                page_index=self.state.page_index,
                page_size=self.state.page_size,
                filter_text=self.state.filter_text,
                filter_column=self.state.filter_column,
            )
            if gen != self.state.load_generation:
                return
            self.state.page_result = page
            self.state.page_index = page.page_index
            self.state.error_message = page.error
            self._sync_filter_columns(page.column_names)
            self._render_table_state()
            self._render_range_label()
        except Exception as exc:
            if gen != self.state.load_generation:
                return
            logger.exception("Failed reloading parquet page for {}", meta.path)
            self.state.error_message = str(exc)
            self._render_table_state()
            self._render_range_label()
        finally:
            if gen == self.state.load_generation:
                self._set_loading(False)

    async def _switch_pair_side(self, side: ParquetPairSide) -> None:
        if self.state.pair is None or side == self.state.active_side:
            return
        paths = self.state.paths_for_side(side)
        if not paths:
            return
        self.state.filter_column = None
        await self.load_path(paths[0], reset_page=True, side=side)

    async def _on_mode_change(self, new_mode: str) -> None:
        mode: ParquetViewMode = "raw" if new_mode == "raw" else "decoded"
        if mode == self.state.mode:
            return
        self.state.mode = mode
        self.state.filter_column = None
        await self._reload_current_page()

    async def _on_page_size_change(self, new_size: int) -> None:
        if new_size == self.state.page_size:
            return
        self.state.page_size = new_size
        self.state.page_index = 0
        await self._reload_current_page()

    async def _apply_filter(self) -> None:
        self.state.filter_text = (self._filter_input.value or "").strip()
        self.state.page_index = 0
        await self._reload_current_page()

    async def _clear_filter(self) -> None:
        self._filter_input.value = ""
        self._filter_input.update()
        self.state.filter_text = ""
        self.state.filter_column = None
        self._filter_col_select.value = ""
        self._filter_col_select.update()
        self.state.page_index = 0
        await self._reload_current_page()

    def _go_to_page(self, target_page: int) -> None:
        page = self.state.page_result
        if page is None:
            return
        clamped = max(0, min(target_page, max(0, page.total_pages - 1)))
        if clamped == self.state.page_index:
            return
        self.state.page_index = clamped
        ui.timer(0.01, self._reload_current_page, once=True)

    def _go_to_last_page(self) -> None:
        page = self.state.page_result
        if page is None:
            return
        self._go_to_page(page.total_pages - 1)


class ParquetViewerDialog:
    """Reusable modal dialog hosting a ParquetViewerPanel with optional pair switcher."""

    def __init__(self, settings: GuiSettings) -> None:
        self._dialog = ui.dialog()
        with self._dialog:
            with ui.card().classes(
                "viewer-card w-[1180px] max-w-[96vw] max-h-[92vh] overflow-y-auto p-4 gap-3"
            ):
                self._panel = ParquetViewerPanel(
                    settings,
                    show_open_in_page_link=True,
                    on_close=self._dialog.close,
                    table_max_height="52vh",
                )

    def open_file(self, raw_path: str, *, title: str = "") -> None:
        """Open the modal for a single Parquet file path (may be ;-delimited)."""
        paths = split_parquet_paths(raw_path)
        pair = ParquetPair(title=title, raw_paths=paths, initial_side="raw")
        self._dialog.open()
        with self._dialog:
            ui.timer(0.01, lambda p=pair: self._panel.load_pair(p), once=True)

    def open_pair(
        self,
        *,
        title: str = "",
        raw_path: str | None = None,
        catalog_path: str | None = None,
        initial_side: ParquetPairSide = "raw",
    ) -> None:
        """Open the modal with optional Raw/Catalog quick switcher."""
        pair = ParquetPair(
            title=title,
            raw_paths=split_parquet_paths(raw_path),
            catalog_paths=split_parquet_paths(catalog_path),
            initial_side=initial_side,
        )
        self._dialog.open()
        with self._dialog:
            ui.timer(0.01, lambda p=pair: self._panel.load_pair(p), once=True)
