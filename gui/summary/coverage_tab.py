"""Coverage & Health tab builder and handlers for the /summary page."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger
from nicegui import run, ui

from gui.components.plotly_chart import PlotlyChart
from gui.components.summary_charts import build_coverage_heatmap_figure
from gui.components.ui_helpers import render_kpi_card
from gui.models import SUMMARY_SESSIONS
from gui.summary.discovery import inspect_all_summary_months, inspect_summary_month
from gui.summary.page_state import COVERAGE_TABLE_COLUMNS, SummaryPageState, fmt_size
from market_data.summary.timezones import timezone_display_label


@dataclass(frozen=True)
class CoverageTabController:
    """Refresh hook exposed by the Coverage & Health tab."""

    refresh_views: Callable[[], None]


def build_coverage_tab(
    state: SummaryPageState,
    *,
    set_status: Callable[[str], None],
    open_month_in_screener: Callable[[str], Awaitable[None]],
) -> CoverageTabController:
    """Render the Coverage & Health tab inside the active tab panel."""
    coverage_kpi_row: ui.row
    coverage_chart: PlotlyChart
    coverage_detail_card: ui.row
    coverage_table: ui.table
    scan_all_btn: ui.button
    scan_spinner: ui.spinner

    def refresh_detail_banner() -> None:
        coverage_detail_card.clear()
        with coverage_detail_card:
            mk = state.selected_coverage_month
            if not mk:
                ui.label(
                    "Click any month row below to inspect its symbol & 4-session breakdown, "
                    "or jump directly into Screener."
                ).classes("text-caption text-grey-5")
                return
            det = state.month_details.get((state.timeframe, mk))
            ui.label(f"Selected Month: {mk} ({state.timeframe})").classes(
                "text-caption font-bold text-teal-4"
            )
            if det is not None:
                ui.label(f"Symbols: {det.unique_symbols:,}").classes(
                    "text-caption font-mono text-grey-2"
                )
                for sess in SUMMARY_SESSIONS:
                    cnt = det.session_counts.get(sess, 0)
                    ui.label(f"{sess}: {cnt:,}").classes(
                        "text-caption font-mono text-grey-4"
                    )
                if det.extra_columns:
                    ui.label(
                        "Extra cols: " + ", ".join(det.extra_columns)
                    ).classes("text-caption text-amber-4")

            async def _open_selected(month_key: str = mk) -> None:
                await open_month_in_screener(month_key)

            ui.button(
                "Open in Screener",
                icon="filter_alt",
                on_click=_open_selected,
            ).props("dense no-caps color=primary size=sm").classes("btn-icon-left hit-expand")

    def refresh_views() -> None:
        tf_metas = state.months_for_current_tf()
        total_rows = sum(m.row_count for m in tf_metas)
        total_bytes = sum(m.file_size_bytes for m in tf_metas)
        inspected_count = sum(
            1 for m in tf_metas if (m.timeframe, m.month_key) in state.month_details
        )
        years = sorted({m.year for m in tf_metas})
        year_span = (
            f"{years[0]} → {years[-1]}"
            if len(years) > 1
            else (str(years[0]) if years else "—")
        )

        coverage_kpi_row.clear()
        with coverage_kpi_row:
            render_kpi_card("Timezone", timezone_display_label(state.timezone), tone="cyan")
            render_kpi_card("Timeframe", state.timeframe, tone="teal")
            render_kpi_card("Months Built", f"{len(tf_metas):,}", tone="neutral")
            render_kpi_card("Year Span", year_span, tone="neutral")
            render_kpi_card("Total Rows", f"{total_rows:,}", tone="neutral")
            render_kpi_card("Disk Footprint", fmt_size(total_bytes), tone="cyan")
            render_kpi_card(
                "Deep-Inspected",
                f"{inspected_count}/{len(tf_metas)}",
                tone="teal" if tf_metas and inspected_count == len(tf_metas) else "slate",
            )

        coverage_chart.update(
            build_coverage_heatmap_figure(
                state.months_all,
                state.month_details,
                state.timeframe,
                timezone=state.timezone,
                color_by=state.heatmap_metric,
            )
        )

        table_rows: list[dict[str, Any]] = []
        for m in reversed(tf_metas):
            det = state.month_details.get((m.timeframe, m.month_key))
            table_rows.append(
                {
                    "month_key": m.month_key,
                    "row_count": m.row_count,
                    "size_label": fmt_size(m.file_size_bytes),
                    "unique_symbols": det.unique_symbols if det is not None else "—",
                    "rth": det.session_counts.get("rth", 0) if det is not None else "—",
                    "pre": det.session_counts.get("pre", 0) if det is not None else "—",
                    "post": det.session_counts.get("post", 0) if det is not None else "—",
                    "overnight": (
                        det.session_counts.get("overnight", 0) if det is not None else "—"
                    ),
                    "date_range": (
                        f"{det.date_min} → {det.date_max}"
                        if det is not None and det.date_min and det.date_max
                        else "Click row to inspect"
                    ),
                }
            )
        coverage_table.rows = table_rows
        coverage_table.update()
        refresh_detail_banner()

    async def inspect_single_month(month_key: str) -> None:
        meta = next(
            (m for m in state.months_for_current_tf() if m.month_key == month_key),
            None,
        )
        if meta is None:
            return
        state.selected_coverage_month = month_key
        set_status(f"Inspecting {meta.timeframe} {month_key}...")
        try:
            detail = await run.io_bound(inspect_summary_month, meta)
            state.month_details[(meta.timeframe, meta.month_key)] = detail
            refresh_views()
            set_status(
                f"Inspected {meta.timeframe} {month_key}: "
                f"{detail.unique_symbols:,} symbols, {meta.row_count:,} rows"
            )
        except Exception as exc:
            logger.exception("Month inspect failed for {}", meta.file_path)
            set_status(f"Inspect failed: {exc}")
            ui.notify(f"Inspect failed: {exc}", type="negative")

    async def scan_all_months() -> None:
        tf_metas = state.months_for_current_tf()
        if not tf_metas:
            ui.notify("No summary files available to scan.", type="warning")
            return
        scan_all_btn.disable()
        scan_spinner.set_visibility(True)
        set_status(f"Deep-scanning {len(tf_metas)} {state.timeframe} files...")
        t0 = time.perf_counter()
        try:
            details = await run.io_bound(inspect_all_summary_months, tf_metas)
            state.month_details.update(details)
            refresh_views()
            ms = (time.perf_counter() - t0) * 1000.0
            set_status(
                f"Deep-scanned {len(details):,} {state.timeframe} files in {ms:.0f} ms"
            )
        except Exception as exc:
            logger.exception("Deep scan all failed")
            set_status(f"Deep scan failed: {exc}")
            ui.notify(f"Deep scan failed: {exc}", type="negative")
        finally:
            scan_all_btn.enable()
            scan_spinner.set_visibility(False)

    coverage_kpi_row = ui.row().classes("w-full gap-2.5 wrap")

    with ui.card().classes("viewer-card w-full p-2.5"):
        with ui.row().classes("w-full items-center justify-between mb-1"):
            ui.label("Year × Month Coverage Matrix").classes(
                "text-caption font-bold text-grey-3"
            )
            with ui.row().classes("items-center gap-2"):
                ui.toggle(
                    {
                        "rows": "Rows",
                        "size_mb": "Size (MB)",
                        "symbols": "Symbols",
                    },
                    value=state.heatmap_metric,
                    on_change=lambda e: (
                        setattr(state, "heatmap_metric", e.value),
                        refresh_views(),
                    ),
                ).props("dense no-caps size=sm toggle-color=primary")
                scan_all_btn = ui.button(
                    "Scan All Symbols & Sessions",
                    icon="manage_search",
                    on_click=scan_all_months,
                ).props("dense outline no-caps size=sm color=secondary").classes(
                    "btn-icon-left hit-expand"
                )
                scan_spinner = ui.spinner(size="sm", color="secondary")
                scan_spinner.set_visibility(False)

        coverage_chart = PlotlyChart(build_coverage_heatmap_figure([], {}, "1Day"))

    coverage_detail_card = ui.row().classes(
        "inset-well w-full px-3 py-2 items-center gap-4 wrap"
    )

    with ui.card().classes("viewer-card w-full p-2.5"):
        coverage_table = ui.table(
            columns=COVERAGE_TABLE_COLUMNS,
            rows=[],
            row_key="month_key",
            pagination={"rowsPerPage": 12, "sortBy": "month_key", "descending": True},
        ).classes("data-table w-full cursor-pointer").props("dense flat dark virtual-scroll")

        async def on_coverage_row_click(e: Any) -> None:
            row = e.args[1] if isinstance(e.args, list) and len(e.args) > 1 else None
            if isinstance(row, dict) and "month_key" in row:
                await inspect_single_month(str(row["month_key"]))

        coverage_table.on("rowClick", on_coverage_row_click)

    return CoverageTabController(refresh_views=refresh_views)
