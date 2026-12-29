"""NiceGUI /summary dashboard page: Coverage Matrix, Universe Screener & Symbol Inspector."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

import numpy as np
import pandas as pd
from loguru import logger
from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.plotly_chart import PlotlyChart
from gui.components.summary_charts import (
    SUBPANE_LABELS,
    build_coverage_heatmap_figure,
    build_screener_funnel_figure,
    build_screener_scatter_figure,
    build_symbol_summary_figure,
)
from gui.models import (
    AxisMode,
    FilterOperator,
    FilterRule,
    ScreenerFilterSpec,
    ScreenerResult,
    ScreenerSymbolRow,
    SUMMARY_SESSIONS,
    SUMMARY_SESSION_LABELS,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummarySession,
    SummaryTimeframe,
)
from gui.settings import GuiSettings
from gui.summary_indicators import IndicatorRequest, parse_periods
from gui.summary_loader import (
    SCREENER_METRIC_REGISTRY,
    SymbolSummaryLoadResult,
    aggregate_screener_universe,
    apply_screener_filters,
    discover_summary_months,
    export_screener_rows_csv,
    export_screener_spec_json,
    inspect_all_summary_months,
    inspect_summary_month,
    list_symbols_for_months,
    load_symbol_summary,
    select_month_range,
)

COVERAGE_TABLE_COLUMNS: list[dict[str, Any]] = [
    {"name": "month_key", "label": "Month", "field": "month_key", "align": "left", "sortable": True},
    {"name": "row_count", "label": "Rows", "field": "row_count", "align": "right", "sortable": True},
    {"name": "size_label", "label": "Size", "field": "size_label", "align": "right", "sortable": True},
    {"name": "unique_symbols", "label": "Symbols", "field": "unique_symbols", "align": "right", "sortable": True},
    {"name": "rth", "label": "RTH", "field": "rth", "align": "right", "sortable": True},
    {"name": "pre", "label": "Pre", "field": "pre", "align": "right", "sortable": True},
    {"name": "post", "label": "Post", "field": "post", "align": "right", "sortable": True},
    {"name": "overnight", "label": "Overnight", "field": "overnight", "align": "right", "sortable": True},
    {"name": "date_range", "label": "Date Range", "field": "date_range", "align": "left", "sortable": False},
]

SCREENER_TABLE_COLUMNS: list[dict[str, Any]] = [
    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left", "sortable": True},
    {"name": "status", "label": "Status", "field": "status", "align": "left", "sortable": True},
    {"name": "last_close", "label": "Last Close", "field": "last_close", "align": "right", "sortable": True},
    {
        "name": "avg_daily_dollar_volume",
        "label": "Avg Daily $ Vol",
        "field": "avg_daily_dollar_volume",
        "align": "right",
        "sortable": True,
    },
    {"name": "avg_volume", "label": "Avg Vol", "field": "avg_volume", "align": "right", "sortable": True},
    {"name": "active_days", "label": "Days", "field": "active_days", "align": "right", "sortable": True},
    {"name": "active_bars", "label": "Bars", "field": "active_bars", "align": "right", "sortable": True},
    {"name": "avg_trade_count", "label": "Avg Trades", "field": "avg_trade_count", "align": "right", "sortable": True},
    {"name": "avg_bar_count", "label": "Avg 1m", "field": "avg_bar_count", "align": "right", "sortable": True},
    {"name": "return_pct", "label": "Return %", "field": "return_pct", "align": "right", "sortable": True},
    {"name": "avg_range_pct", "label": "Avg Range %", "field": "avg_range_pct", "align": "right", "sortable": True},
]

RAW_ROW_COLUMNS: list[dict[str, Any]] = [
    {"name": "date", "label": "Date", "field": "date", "align": "left", "sortable": True},
    {"name": "started_at_et", "label": "Start (ET)", "field": "started_at_et", "align": "left", "sortable": True},
    {"name": "session", "label": "Session", "field": "session", "align": "left", "sortable": True},
    {"name": "open", "label": "Open", "field": "open", "align": "right", "sortable": True},
    {"name": "high", "label": "High", "field": "high", "align": "right", "sortable": True},
    {"name": "low", "label": "Low", "field": "low", "align": "right", "sortable": True},
    {"name": "close", "label": "Close", "field": "close", "align": "right", "sortable": True},
    {"name": "vwap", "label": "VWAP", "field": "vwap", "align": "right", "sortable": True},
    {"name": "volume", "label": "Volume", "field": "volume", "align": "right", "sortable": True},
    {"name": "dollar_volume", "label": "$ Volume", "field": "dollar_volume", "align": "right", "sortable": True},
    {"name": "trade_count", "label": "Trades", "field": "trade_count", "align": "right", "sortable": True},
    {"name": "bar_count", "label": "1m Bars", "field": "bar_count", "align": "right", "sortable": True},
]


def _parse_optional_float(raw: str | float | int | None) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    try:
        val = float(text)
        return val if np.isfinite(val) else None
    except ValueError:
        return None


def _parse_optional_int(raw: str | float | int | None) -> int | None:
    val = _parse_optional_float(raw)
    return int(val) if val is not None else None


def _fmt_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


def _fmt_currency(value: float) -> str:
    if abs(value) >= 1_000_000_000:
        return f"${value / 1_000_000_000:,.2f}B"
    if abs(value) >= 1_000_000:
        return f"${value / 1_000_000:,.2f}M"
    if abs(value) >= 1_000:
        return f"${value / 1_000:,.1f}K"
    return f"${value:,.0f}"


class SummaryPageState:
    """Centralized state for the /summary page."""

    def __init__(self, settings: GuiSettings) -> None:
        self.summary_dir: Path = settings.summary_dir
        self.timeframe: SummaryTimeframe = "1Day"
        self.months_all: list[SummaryMonthMeta] = []
        self.month_details: dict[tuple[SummaryTimeframe, str], SummaryMonthDetail] = {}
        self.start_month: str | None = None
        self.end_month: str | None = None
        self.active_tab: Literal["coverage", "screener", "inspector"] = "coverage"

        # Coverage state
        self.heatmap_metric: Literal["rows", "size_mb", "symbols"] = "rows"
        self.selected_coverage_month: str | None = None
        self.scan_generation: int = 0

        # Screener state
        self.screener_sessions: set[SummarySession] = {"rth"}
        self.screener_raw_rows: list[ScreenerSymbolRow] = []
        self.screener_extra_metrics: list[str] = []
        self.screener_result: ScreenerResult | None = None
        self.screener_passed_only: bool = True
        self.screener_search: str = ""
        self.screener_generation: int = 0

        # Screener filter inputs (stored as raw strings for forgiving typing)
        self.min_close: str = ""
        self.max_close: str = ""
        self.min_avg_dollar_volume: str = ""
        self.max_avg_dollar_volume: str = ""
        self.min_avg_volume: str = ""
        self.min_active_days: str = ""
        self.min_active_bars: str = ""
        self.min_avg_trade_count: str = ""
        self.min_avg_bar_count: str = ""
        self.min_return_pct: str = ""
        self.max_return_pct: str = ""
        self.min_avg_range_pct: str = ""
        self.max_avg_range_pct: str = ""
        self.extra_rules: list[FilterRule] = []

        # Symbol Inspector state
        self.inspector_symbols: list[str] = []
        self.inspector_symbol_query: str = ""
        self.inspector_symbol: str | None = None
        self.inspector_sessions: set[SummarySession] = {"rth"}
        self.combine_daily: bool = True
        self.axis_mode: AxisMode = "compact"
        self.show_vwap: bool = True
        self.sma_periods_text: str = "20, 50"
        self.ema_periods_text: str = ""
        self.subpane_metric: str = "volume"
        self.inspector_result: SymbolSummaryLoadResult | None = None
        self.inspector_generation: int = 0

    def months_for_current_tf(self) -> list[SummaryMonthMeta]:
        return [m for m in self.months_all if m.timeframe == self.timeframe]

    def ordered_sessions(self, session_set: set[SummarySession]) -> list[SummarySession]:
        return [s for s in SUMMARY_SESSIONS if s in session_set]

    def build_screener_spec(self) -> ScreenerFilterSpec:
        return ScreenerFilterSpec(
            schema_version=1,
            timeframe=self.timeframe,
            start_month=self.start_month,
            end_month=self.end_month,
            sessions=self.ordered_sessions(self.screener_sessions) or ["rth"],
            min_close=_parse_optional_float(self.min_close),
            max_close=_parse_optional_float(self.max_close),
            min_avg_dollar_volume=_parse_optional_float(self.min_avg_dollar_volume),
            max_avg_dollar_volume=_parse_optional_float(self.max_avg_dollar_volume),
            min_avg_volume=_parse_optional_float(self.min_avg_volume),
            min_active_days=_parse_optional_int(self.min_active_days),
            min_active_bars=_parse_optional_int(self.min_active_bars),
            min_avg_trade_count=_parse_optional_float(self.min_avg_trade_count),
            min_avg_bar_count=_parse_optional_float(self.min_avg_bar_count),
            min_return_pct=_parse_optional_float(self.min_return_pct),
            max_return_pct=_parse_optional_float(self.max_return_pct),
            min_avg_range_pct=_parse_optional_float(self.min_avg_range_pct),
            max_avg_range_pct=_parse_optional_float(self.max_avg_range_pct),
            extra_rules=list(self.extra_rules),
        )

    def build_indicator_requests(self) -> list[IndicatorRequest]:
        reqs: list[IndicatorRequest] = []
        if self.show_vwap:
            reqs.append(IndicatorRequest(name="vwap"))
        sma_periods = parse_periods(self.sma_periods_text)
        if sma_periods:
            reqs.append(IndicatorRequest(name="sma", params={"periods": sma_periods}))
        ema_periods = parse_periods(self.ema_periods_text)
        if ema_periods:
            reqs.append(IndicatorRequest(name="ema", params={"periods": ema_periods}))
        return reqs


def register_summary_page(settings: GuiSettings) -> None:
    """Register the NiceGUI ``/summary`` page."""

    @ui.page("/summary")
    def summary_page() -> None:
        state = SummaryPageState(settings)
        apply_viewer_theme()
        render_top_nav("/summary", "Market Data Summary & Universe Sandbox")

        # Forward-declared UI handles
        tabs: ui.tabs
        start_month_select: ui.select
        end_month_select: ui.select
        status_label: ui.label

        # Coverage handles
        coverage_kpi_row: ui.row
        coverage_chart: PlotlyChart
        coverage_detail_card: ui.row
        coverage_table: ui.table

        # Screener handles
        screener_kpi_row: ui.row
        screener_funnel_chart: PlotlyChart
        screener_scatter_chart: PlotlyChart
        screener_table: ui.table
        extra_rules_container: ui.row
        extra_rule_field_select: ui.select

        # Symbol Inspector handles
        inspector_symbol_select: ui.select
        inspector_subpane_select: ui.select
        inspector_combine_switch: ui.switch
        inspector_kpi_row: ui.row
        inspector_chart: PlotlyChart
        inspector_table: ui.table
        deep_link_btn: ui.button

        # -------------------- Shared Helpers --------------------
        def sync_month_selectors() -> None:
            tf_metas = state.months_for_current_tf()
            keys = [m.month_key for m in tf_metas]
            start_month_select.options = keys
            end_month_select.options = keys
            if not keys:
                state.start_month = None
                state.end_month = None
            else:
                if state.start_month not in keys:
                    state.start_month = keys[-1]
                if state.end_month not in keys:
                    state.end_month = keys[-1]
                if (
                    state.start_month is not None
                    and state.end_month is not None
                    and state.start_month > state.end_month
                ):
                    state.end_month = state.start_month
            start_month_select.value = state.start_month
            end_month_select.value = state.end_month
            start_month_select.update()
            end_month_select.update()

        def refresh_coverage_views() -> None:
            tf_metas = state.months_for_current_tf()
            total_rows = sum(m.row_count for m in tf_metas)
            total_bytes = sum(m.file_size_bytes for m in tf_metas)
            inspected_count = sum(
                1 for m in tf_metas if (m.timeframe, m.month_key) in state.month_details
            )
            years = sorted({m.year for m in tf_metas})
            year_span = (
                f"{years[0]} → {years[-1]}" if len(years) > 1 else (str(years[0]) if years else "—")
            )

            coverage_kpi_row.clear()
            with coverage_kpi_row:
                kpis = [
                    ("Timeframe", state.timeframe, "text-teal-4"),
                    ("Months Built", f"{len(tf_metas):,}", "text-grey-2"),
                    ("Year Span", year_span, "text-grey-2"),
                    ("Total Rows", f"{total_rows:,}", "text-grey-2"),
                    ("Disk Footprint", _fmt_size(total_bytes), "text-grey-2"),
                    ("Deep-Inspected", f"{inspected_count}/{len(tf_metas)}", "text-grey-4"),
                ]
                for label, val, cls in kpis:
                    with ui.row().classes("items-baseline gap-1"):
                        ui.label(f"{label}:").classes("text-caption text-grey-5")
                        ui.label(val).classes(f"text-caption font-mono {cls}")

            coverage_chart.update(
                build_coverage_heatmap_figure(
                    state.months_all,
                    state.month_details,
                    state.timeframe,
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
                        "size_label": _fmt_size(m.file_size_bytes),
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
            refresh_coverage_detail_banner()

        def refresh_coverage_detail_banner() -> None:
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

                async def open_month_in_screener(month_key: str = mk) -> None:
                    state.start_month = month_key
                    state.end_month = month_key
                    sync_month_selectors()
                    state.active_tab = "screener"
                    tabs.set_value("screener")
                    await run_screener_scan()

                ui.button(
                    "Open in Screener",
                    icon="filter_alt",
                    on_click=open_month_in_screener,
                ).props("dense no-caps color=primary size=sm")

        # -------------------- Coverage Actions --------------------
        async def rescan_summary_dir() -> None:
            state.scan_generation += 1
            gen = state.scan_generation
            status_label.set_text(f"Scanning {state.summary_dir}...")
            t0 = time.perf_counter()
            try:
                metas = await run.io_bound(discover_summary_months, state.summary_dir, None)
                if gen != state.scan_generation:
                    return
                state.months_all = metas
                sync_month_selectors()
                refresh_coverage_views()
                await refresh_inspector_symbol_list()
                ms = (time.perf_counter() - t0) * 1000.0
                status_label.set_text(
                    f"Discovered {len(metas):,} summary files in {state.summary_dir} ({ms:.0f} ms)"
                )
            except Exception as exc:
                if gen != state.scan_generation:
                    return
                logger.exception("Summary directory scan failed for {}", state.summary_dir)
                status_label.set_text(f"Scan failed: {exc}")
                ui.notify(f"Summary scan failed: {exc}", type="negative")

        async def inspect_single_month(month_key: str) -> None:
            meta = next(
                (
                    m
                    for m in state.months_for_current_tf()
                    if m.month_key == month_key
                ),
                None,
            )
            if meta is None:
                return
            state.selected_coverage_month = month_key
            status_label.set_text(f"Inspecting {meta.timeframe} {month_key}...")
            try:
                detail = await run.io_bound(inspect_summary_month, meta)
                state.month_details[(meta.timeframe, meta.month_key)] = detail
                refresh_coverage_views()
                status_label.set_text(
                    f"Inspected {meta.timeframe} {month_key}: "
                    f"{detail.unique_symbols:,} symbols, {meta.row_count:,} rows"
                )
            except Exception as exc:
                logger.exception("Month inspect failed for {}", meta.file_path)
                status_label.set_text(f"Inspect failed: {exc}")
                ui.notify(f"Inspect failed: {exc}", type="negative")

        async def scan_all_months() -> None:
            tf_metas = state.months_for_current_tf()
            if not tf_metas:
                ui.notify("No summary files available to scan.", type="warning")
                return
            status_label.set_text(
                f"Deep-scanning {len(tf_metas)} {state.timeframe} files..."
            )
            t0 = time.perf_counter()
            try:
                details = await run.io_bound(inspect_all_summary_months, tf_metas)
                state.month_details.update(details)
                refresh_coverage_views()
                ms = (time.perf_counter() - t0) * 1000.0
                status_label.set_text(
                    f"Deep-scanned {len(details):,} {state.timeframe} files in {ms:.0f} ms"
                )
            except Exception as exc:
                logger.exception("Deep scan all failed")
                status_label.set_text(f"Deep scan failed: {exc}")
                ui.notify(f"Deep scan failed: {exc}", type="negative")

        # -------------------- Screener Actions --------------------
        def refresh_extra_rules_chips() -> None:
            extra_rules_container.clear()
            with extra_rules_container:
                if not state.extra_rules:
                    ui.label("No custom metric rules.").classes("text-caption text-grey-6")
                    return
                for idx, rule in enumerate(state.extra_rules):
                    def remove_rule(rule_idx: int = idx) -> None:
                        if 0 <= rule_idx < len(state.extra_rules):
                            state.extra_rules.pop(rule_idx)
                            refresh_extra_rules_chips()
                            reapply_screener_filters_in_memory()

                    with ui.row().classes(
                        "items-center gap-1 px-2 py-0.5 rounded bg-grey-9 text-caption"
                    ):
                        ui.label(
                            f"{rule.field} {rule.operator} {rule.threshold:g}"
                        ).classes("font-mono text-teal-3")
                        ui.button(icon="close", on_click=remove_rule).props(
                            "flat dense round size=xs color=grey-4"
                        )

        def refresh_extra_rule_field_options() -> None:
            base_fields = [m.key for m in SCREENER_METRIC_REGISTRY]
            all_fields = [*base_fields, *state.screener_extra_metrics]
            extra_rule_field_select.options = all_fields
            if extra_rule_field_select.value not in all_fields:
                extra_rule_field_select.value = all_fields[0] if all_fields else None
            extra_rule_field_select.update()

        def reapply_screener_filters_in_memory() -> None:
            spec = state.build_screener_spec()
            if not state.screener_raw_rows:
                state.screener_result = ScreenerResult(
                    spec=spec,
                    total_symbols=0,
                    passed_symbols=0,
                    rows=[],
                    funnel=[],
                    available_extra_metrics=list(state.screener_extra_metrics),
                )
            else:
                state.screener_result = apply_screener_filters(
                    state.screener_raw_rows,
                    spec,
                    available_extra_metrics=state.screener_extra_metrics,
                )
            render_screener_outputs()

        def render_screener_outputs() -> None:
            res = state.screener_result
            screener_kpi_row.clear()
            with screener_kpi_row:
                if res is None or res.total_symbols == 0:
                    ui.label(
                        "Click 'Run Screener' to aggregate the selected month range."
                    ).classes("text-caption text-grey-5")
                else:
                    pass_rate = (res.passed_symbols / res.total_symbols) * 100.0
                    passed_rows = [r for r in res.rows if r.passed]
                    med_dv = (
                        float(np.median([r.avg_daily_dollar_volume for r in passed_rows]))
                        if passed_rows
                        else 0.0
                    )
                    med_px = (
                        float(np.median([r.last_close for r in passed_rows]))
                        if passed_rows
                        else 0.0
                    )
                    items = [
                        ("Universe", f"{res.total_symbols:,}", "text-grey-2"),
                        ("Passed", f"{res.passed_symbols:,}", "text-teal-4"),
                        ("Pass Rate", f"{pass_rate:.1f}%", "text-teal-4"),
                        ("Median $ Vol (Pass)", _fmt_currency(med_dv), "text-grey-2"),
                        ("Median Close (Pass)", f"${med_px:,.2f}", "text-grey-2"),
                        (
                            "Window",
                            f"{res.spec.start_month or '—'} → {res.spec.end_month or '—'} "
                            f"({res.spec.timeframe})",
                            "text-grey-4",
                        ),
                    ]
                    for label, val, cls in items:
                        with ui.row().classes("items-baseline gap-1"):
                            ui.label(f"{label}:").classes("text-caption text-grey-5")
                            ui.label(val).classes(f"text-caption font-mono {cls}")

            if res is None:
                screener_funnel_chart.update(build_screener_funnel_figure([]))
                screener_scatter_chart.update(build_screener_scatter_figure([]))
                screener_table.rows = []
                screener_table.update()
                return

            screener_funnel_chart.update(build_screener_funnel_figure(res.funnel))
            screener_scatter_chart.update(build_screener_scatter_figure(res.rows))

            query = state.screener_search.strip().upper()
            display_rows: list[dict[str, Any]] = []
            for r in res.rows:
                if state.screener_passed_only and not r.passed:
                    continue
                if query and query not in r.symbol:
                    continue
                display_rows.append(
                    {
                        "symbol": r.symbol,
                        "status": "PASS" if r.passed else "FAIL",
                        "last_close": round(r.last_close, 2),
                        "avg_daily_dollar_volume": round(r.avg_daily_dollar_volume, 0),
                        "avg_volume": round(r.avg_volume, 0),
                        "active_days": r.active_days,
                        "active_bars": r.active_bars,
                        "avg_trade_count": round(r.avg_trade_count, 1),
                        "avg_bar_count": round(r.avg_bar_count, 1),
                        "return_pct": round(r.return_pct, 2),
                        "avg_range_pct": round(r.avg_range_pct, 2),
                    }
                )
            screener_table.rows = display_rows
            screener_table.update()

        async def run_screener_scan() -> None:
            sessions = state.ordered_sessions(state.screener_sessions)
            if not sessions:
                ui.notify("Select at least one session for screening.", type="warning")
                return
            state.screener_generation += 1
            gen = state.screener_generation
            status_label.set_text(
                f"Screening {state.timeframe} ({state.start_month} → {state.end_month})..."
            )
            t0 = time.perf_counter()
            try:
                raw_rows, extra_metrics = await run.io_bound(
                    aggregate_screener_universe,
                    state.summary_dir,
                    state.timeframe,
                    state.start_month,
                    state.end_month,
                    sessions,
                )
                if gen != state.screener_generation:
                    return
                state.screener_raw_rows = raw_rows
                state.screener_extra_metrics = extra_metrics
                refresh_extra_rule_field_options()
                reapply_screener_filters_in_memory()
                ms = (time.perf_counter() - t0) * 1000.0
                passed = state.screener_result.passed_symbols if state.screener_result else 0
                status_label.set_text(
                    f"Screened {len(raw_rows):,} symbols → {passed:,} passed in {ms:.0f} ms"
                )
            except Exception as exc:
                if gen != state.screener_generation:
                    return
                logger.exception("Screener aggregation failed")
                status_label.set_text(f"Screener failed: {exc}")
                ui.notify(f"Screener failed: {exc}", type="negative")

        def open_export_json_dialog() -> None:
            spec = state.build_screener_spec()
            payload = export_screener_spec_json(spec)
            filename = (
                f"screener_filter_{spec.timeframe}_{spec.start_month or 'all'}"
                f"_{spec.end_month or 'all'}.json"
            )
            with ui.dialog() as dlg, ui.card().classes("viewer-card w-[560px] max-w-full p-4"):
                ui.label("Universe Pre-Filter JSON Spec").classes(
                    "text-subtitle2 font-bold text-teal-4"
                )
                ui.label(
                    "Compatible with future universe.py coarse pre-filter configs."
                ).classes("text-caption text-grey-5 mb-2")
                ui.code(payload, language="json").classes("w-full max-h-96 overflow-auto")
                with ui.row().classes("w-full justify-end gap-2 mt-3"):
                    ui.button(
                        "Download JSON",
                        icon="download",
                        on_click=lambda: ui.download(payload.encode("utf-8"), filename),
                    ).props("dense no-caps color=primary")
                    ui.button("Close", on_click=dlg.close).props("dense no-caps flat")
            dlg.open()

        def download_screener_csv() -> None:
            res = state.screener_result
            if res is None or not res.rows:
                ui.notify("Run the screener first before exporting CSV.", type="warning")
                return
            csv_text = export_screener_rows_csv(
                res.rows, passed_only=state.screener_passed_only
            )
            suffix = "passed" if state.screener_passed_only else "all"
            filename = (
                f"screener_{res.spec.timeframe}_{res.spec.start_month or 'all'}"
                f"_{res.spec.end_month or 'all'}_{suffix}.csv"
            )
            ui.download(csv_text.encode("utf-8"), filename)

        # -------------------- Symbol Inspector Actions --------------------
        def apply_inspector_symbol_filter(query: str) -> None:
            state.inspector_symbol_query = query
            q = query.strip().upper()
            matches = (
                [s for s in state.inspector_symbols if q in s]
                if q
                else list(state.inspector_symbols)
            )
            # Keep dropdown snappy if 10,000 symbols exist
            truncated = matches[:500]
            if state.inspector_symbol and state.inspector_symbol not in truncated:
                if state.inspector_symbol in matches:
                    truncated = [state.inspector_symbol, *truncated[:499]]
            inspector_symbol_select.options = truncated
            if state.inspector_symbol not in matches:
                state.inspector_symbol = truncated[0] if truncated else None
            inspector_symbol_select.value = state.inspector_symbol
            inspector_symbol_select.update()

        async def refresh_inspector_symbol_list() -> None:
            tf_metas = select_month_range(
                state.months_for_current_tf(), state.start_month, state.end_month
            )
            if not tf_metas:
                state.inspector_symbols = []
                apply_inspector_symbol_filter(state.inspector_symbol_query)
                return
            try:
                syms = await run.io_bound(list_symbols_for_months, tf_metas)
                state.inspector_symbols = syms
                apply_inspector_symbol_filter(state.inspector_symbol_query)
            except Exception as exc:
                logger.warning("Failed refreshing inspector symbol list: {}", exc)

        def refresh_inspector_views() -> None:
            res = state.inspector_result
            inspector_kpi_row.clear()
            if res is None or res.display_df.empty:
                with inspector_kpi_row:
                    ui.label("No summary bars loaded for selected symbol.").classes(
                        "text-caption text-grey-5"
                    )
                inspector_chart.update(
                    build_symbol_summary_figure(
                        pd.DataFrame(),
                        timeframe=state.timeframe,
                        combined_daily=state.combine_daily,
                    )
                )
                inspector_table.rows = []
                inspector_table.update()
                deep_link_btn.disable()
                return

            df = res.display_df
            # Update sub-pane selector with any discovered extra numeric columns
            sub_opts: dict[str, str] = dict(SUBPANE_LABELS)
            for col in res.extra_columns:
                sub_opts[col] = col
            inspector_subpane_select.options = sub_opts
            if state.subpane_metric not in sub_opts:
                state.subpane_metric = "volume"
            inspector_subpane_select.value = state.subpane_metric
            inspector_subpane_select.update()

            o = float(df["open"].iloc[0])
            h = float(df["high"].to_numpy(dtype=float).max())
            l = float(df["low"].to_numpy(dtype=float).min())
            c = float(df["close"].iloc[-1])
            v = float(df["volume"].to_numpy(dtype=float).sum())
            dv = float(df["dollar_volume"].to_numpy(dtype=float).sum())
            chg = c - o
            chg_pct = (chg / o * 100.0) if o else 0.0
            chg_cls = "text-teal-4" if chg >= 0 else "text-red-4"

            with inspector_kpi_row:
                items = [
                    ("Symbol", res.symbol, "text-teal-4 font-bold"),
                    ("Bars", f"{len(df):,}", "text-grey-2"),
                    ("Open", f"{o:.2f}", "text-grey-2"),
                    ("High", f"{h:.2f}", "text-teal-4"),
                    ("Low", f"{l:.2f}", "text-red-4"),
                    ("Close", f"{c:.2f}", chg_cls),
                    ("Δ", f"{chg:+.2f} ({chg_pct:+.2f}%)", chg_cls),
                    ("Volume", f"{v:,.0f}", "text-grey-2"),
                    ("$ Volume", _fmt_currency(dv), "text-grey-2"),
                ]
                if res.warmup_months:
                    items.append(
                        (
                            "Warm-up",
                            f"{res.warmup_months[0]}..{res.warmup_months[-1]} "
                            f"({len(res.warmup_months)}m)",
                            "text-amber-4",
                        )
                    )
                for label, val, cls in items:
                    with ui.row().classes("items-baseline gap-1"):
                        ui.label(f"{label}:").classes("text-caption text-grey-5")
                        ui.label(val).classes(f"text-caption font-mono {cls}")

            mode_tag = "Combined Daily" if res.combined_daily else "Per-Session"
            title = (
                f"{res.symbol}  •  {res.timeframe}  •  "
                f"{res.loaded_months[0] if res.loaded_months else ''}→"
                f"{res.loaded_months[-1] if res.loaded_months else ''}  ({mode_tag})"
            )
            inspector_chart.update(
                build_symbol_summary_figure(
                    df,
                    timeframe=res.timeframe,
                    combined_daily=res.combined_daily,
                    overlays=res.overlays,
                    sub_indicators=res.sub_indicators,
                    subpane_metric=state.subpane_metric,
                    title=title,
                    axis_mode=state.axis_mode,
                )
            )

            raw_rows: list[dict[str, Any]] = []
            for row_idx, (_, row) in enumerate(df.tail(500).iloc[::-1].iterrows()):
                vw = row["vwap"]
                raw_rows.append(
                    {
                        "_row_id": row_idx,
                        "date": str(row["date"]),
                        "started_at_et": pd.Timestamp(row["started_at_et"]).strftime(
                            "%Y-%m-%d %H:%M"
                        ),
                        "session": str(row["session"]),
                        "open": round(float(row["open"]), 4),
                        "high": round(float(row["high"]), 4),
                        "low": round(float(row["low"]), 4),
                        "close": round(float(row["close"]), 4),
                        "vwap": round(float(vw), 4) if pd.notna(vw) else "—",
                        "volume": int(round(float(row["volume"]))),
                        "dollar_volume": round(float(row["dollar_volume"]), 2),
                        "trade_count": int(row["trade_count"]),
                        "bar_count": int(row["bar_count"]),
                    }
                )
            inspector_table.rows = raw_rows
            inspector_table.update()
            deep_link_btn.enable()

        async def load_inspector_symbol() -> None:
            sym = (state.inspector_symbol or "").strip().upper()
            if not sym:
                ui.notify("Select a symbol to inspect.", type="warning")
                return
            sessions = state.ordered_sessions(state.inspector_sessions)
            if not sessions:
                ui.notify("Select at least one session.", type="warning")
                return
            state.inspector_generation += 1
            gen = state.inspector_generation
            reqs = state.build_indicator_requests()
            status_label.set_text(f"Loading {sym} ({state.timeframe})...")
            t0 = time.perf_counter()
            try:
                result = await run.io_bound(
                    load_symbol_summary,
                    state.summary_dir,
                    sym,
                    state.timeframe,
                    state.start_month,
                    state.end_month,
                    sessions,
                    combine_daily=state.combine_daily,
                    indicator_requests=reqs,
                )
                if gen != state.inspector_generation:
                    return
                state.inspector_result = result
                refresh_inspector_views()
                ms = (time.perf_counter() - t0) * 1000.0
                warmup_note = (
                    f" (+{len(result.warmup_months)} warm-up mo)"
                    if result.warmup_months
                    else ""
                )
                status_label.set_text(
                    f"Loaded {len(result.display_df):,} {state.timeframe} bars for {sym}"
                    f"{warmup_note} in {ms:.0f} ms"
                )
            except Exception as exc:
                if gen != state.inspector_generation:
                    return
                logger.exception("Symbol inspector load failed for {}", sym)
                status_label.set_text(f"Symbol load failed: {exc}")
                ui.notify(f"Symbol load failed: {exc}", type="negative")

        async def jump_to_symbol_inspector(symbol: str) -> None:
            clean = symbol.strip().upper()
            if not clean:
                return
            state.inspector_symbol = clean
            if clean not in state.inspector_symbols:
                state.inspector_symbols = sorted({*state.inspector_symbols, clean})
            apply_inspector_symbol_filter("")
            state.active_tab = "inspector"
            tabs.set_value("inspector")
            await load_inspector_symbol()

        def open_in_min_viewer() -> None:
            res = state.inspector_result
            if res is None or res.display_df.empty:
                return
            dates = res.display_df["date"]
            start_d = str(dates.iloc[0])
            end_d = str(dates.iloc[-1])
            qs = urlencode({"symbol": res.symbol, "start": start_d, "end": end_d})
            ui.navigate.to(f"/?{qs}", new_tab=True)

        async def on_timeframe_change(new_tf: SummaryTimeframe) -> None:
            state.timeframe = new_tf
            state.selected_coverage_month = None
            sync_month_selectors()
            inspector_combine_switch.set_visibility(new_tf == "1Day")
            refresh_coverage_views()
            await refresh_inspector_symbol_list()
            if state.active_tab == "screener" and state.start_month:
                await run_screener_scan()
            elif state.active_tab == "inspector" and state.inspector_symbol:
                await load_inspector_symbol()

        async def on_month_range_change() -> None:
            if (
                state.start_month
                and state.end_month
                and state.start_month > state.end_month
            ):
                state.end_month = state.start_month
                end_month_select.value = state.end_month
                end_month_select.update()
            await refresh_inspector_symbol_list()

        async def on_start_month_change(e: Any) -> None:
            state.start_month = e.value
            await on_month_range_change()

        async def on_end_month_change(e: Any) -> None:
            state.end_month = e.value
            await on_month_range_change()

        # -------------------- Layout --------------------
        with ui.column().classes("w-full gap-2 p-3"):
            # Shared Top Controls Bar (uniform 36px height)
            with ui.card().classes("viewer-card w-full p-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    ui.label("Summary Explorer").classes(
                        "text-subtitle1 font-bold text-teal-4 mr-2"
                    )

                    # Summary Dir popover
                    with ui.button(icon="folder_open", text="Summary Dir").props(
                        "dense outline no-caps"
                    ):
                        with ui.menu().classes("p-3 viewer-card") as dir_menu:
                            ui.label("Summary Parquet Root Directory").classes(
                                "text-caption text-grey-4"
                            )
                            dir_input = ui.input(value=str(state.summary_dir)).props(
                                "dense outlined"
                            ).classes("w-96")

                            async def apply_summary_dir() -> None:
                                state.summary_dir = Path(dir_input.value.strip())
                                state.month_details.clear()
                                state.screener_raw_rows = []
                                state.screener_result = None
                                state.inspector_result = None
                                dir_menu.close()
                                await rescan_summary_dir()

                            with ui.row().classes("justify-end gap-2 mt-2"):
                                ui.button("Rescan", on_click=apply_summary_dir).props(
                                    "dense color=primary"
                                )

                    ui.toggle(
                        {"1Day": "1Day", "1Hour": "1Hour"},
                        value=state.timeframe,
                        on_change=lambda e: on_timeframe_change(e.value),
                    ).props("dense no-caps toggle-color=primary")

                    start_month_select = ui.select(
                        options=[],
                        label="Start Month",
                        on_change=on_start_month_change,
                    ).props("dense outlined stack-label options-dense").classes("w-36")

                    end_month_select = ui.select(
                        options=[],
                        label="End Month",
                        on_change=on_end_month_change,
                    ).props("dense outlined stack-label options-dense").classes("w-36")

                    ui.button(
                        "Rescan", icon="refresh", on_click=rescan_summary_dir
                    ).props("dense no-caps color=primary")

            # Tabs Navigation
            with ui.tabs(
                on_change=lambda e: setattr(state, "active_tab", e.value),
            ).classes("w-full viewer-card px-2") as tabs:
                tab_coverage = ui.tab("coverage", label="Coverage & Health", icon="grid_view")
                ui.tab("screener", label="Universe Screener", icon="filter_alt")
                ui.tab("inspector", label="Symbol Inspector", icon="candlestick_chart")

            with ui.tab_panels(tabs, value=tab_coverage).classes(
                "w-full bg-transparent p-0"
            ):
                # ==================== TAB 1: COVERAGE ====================
                with ui.tab_panel("coverage").classes("p-0 w-full flex flex-col gap-2"):
                    coverage_kpi_row = ui.row().classes(
                        "viewer-card w-full px-3 py-1.5 items-center gap-4 wrap"
                    )

                    with ui.card().classes("viewer-card w-full p-2"):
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
                                        refresh_coverage_views(),
                                    ),
                                ).props("dense no-caps size=sm toggle-color=primary")
                                ui.button(
                                    "Scan All Symbols & Sessions",
                                    icon="manage_search",
                                    on_click=scan_all_months,
                                ).props("dense outline no-caps size=sm color=secondary")

                        coverage_chart = PlotlyChart(
                            build_coverage_heatmap_figure([], {}, "1Day")
                        )

                    coverage_detail_card = ui.row().classes(
                        "viewer-card w-full px-3 py-2 items-center gap-4 wrap"
                    )

                    with ui.card().classes("viewer-card w-full p-2"):
                        coverage_table = ui.table(
                            columns=COVERAGE_TABLE_COLUMNS,
                            rows=[],
                            row_key="month_key",
                            pagination={"rowsPerPage": 12, "sortBy": "month_key", "descending": True},
                        ).classes("w-full").props("dense flat bordered dark")

                        async def on_coverage_row_click(e: Any) -> None:
                            row = e.args[1] if isinstance(e.args, list) and len(e.args) > 1 else None
                            if isinstance(row, dict) and "month_key" in row:
                                await inspect_single_month(str(row["month_key"]))

                        coverage_table.on("rowClick", on_coverage_row_click)

                # ==================== TAB 2: SCREENER ====================
                with ui.tab_panel("screener").classes("p-0 w-full flex flex-col gap-2"):
                    # Screener controls & filter form
                    with ui.card().classes("viewer-card w-full p-3"):
                        with ui.row().classes("w-full items-center justify-between gap-2 wrap mb-2"):
                            with ui.row().classes("items-center gap-3 wrap"):
                                ui.label("Sessions:").classes("text-caption text-grey-4 font-bold")
                                for sess in SUMMARY_SESSIONS:
                                    def make_sess_cb(s: SummarySession = sess) -> Any:
                                        def _cb(e: Any) -> None:
                                            if e.value:
                                                state.screener_sessions.add(s)
                                            else:
                                                state.screener_sessions.discard(s)
                                        return _cb

                                    ui.checkbox(
                                        SUMMARY_SESSION_LABELS[sess],
                                        value=sess in state.screener_sessions,
                                        on_change=make_sess_cb(sess),
                                    ).props("dense")

                            with ui.row().classes("items-center gap-2"):
                                ui.button(
                                    "Run Screener",
                                    icon="play_arrow",
                                    on_click=run_screener_scan,
                                ).props("dense no-caps color=primary")
                                ui.button(
                                    "Export JSON",
                                    icon="data_object",
                                    on_click=open_export_json_dialog,
                                ).props("dense outline no-caps color=secondary")
                                ui.button(
                                    "Export CSV",
                                    icon="download",
                                    on_click=download_screener_csv,
                                ).props("dense outline no-caps color=secondary")

                        # Instant in-memory filter grid
                        def _filter_input(
                            label: str, attr: str, placeholder: str = ""
                        ) -> ui.input:
                            return (
                                ui.input(
                                    label=label,
                                    placeholder=placeholder,
                                    value=getattr(state, attr),
                                    on_change=lambda e, a=attr: (
                                        setattr(state, a, e.value or ""),
                                        reapply_screener_filters_in_memory(),
                                    ),
                                )
                                .props("dense outlined stack-label clearable")
                                .classes("w-36")
                            )

                        with ui.row().classes("w-full items-center gap-2 wrap"):
                            _filter_input("Min Close ($)", "min_close", "e.g. 5")
                            _filter_input("Max Close ($)", "max_close", "e.g. 500")
                            _filter_input(
                                "Min Avg Daily $ Vol", "min_avg_dollar_volume", "e.g. 5000000"
                            )
                            _filter_input(
                                "Max Avg Daily $ Vol", "max_avg_dollar_volume", ""
                            )
                            _filter_input("Min Avg Vol", "min_avg_volume", "e.g. 100000")
                            _filter_input("Min Active Days", "min_active_days", "e.g. 15")
                            _filter_input("Min Active Bars", "min_active_bars", "")
                            _filter_input("Min Avg Trades", "min_avg_trade_count", "")
                            _filter_input("Min Avg 1m Bars", "min_avg_bar_count", "")
                            _filter_input("Min Return %", "min_return_pct", "e.g. -20")
                            _filter_input("Max Return %", "max_return_pct", "e.g. 100")
                            _filter_input("Min Avg Range %", "min_avg_range_pct", "e.g. 2")
                            _filter_input("Max Avg Range %", "max_avg_range_pct", "")

                        # Extensible custom FilterRule bar (works for base + future indicator metrics)
                        with ui.row().classes("w-full items-center gap-2 wrap mt-2 pt-2 border-t border-grey-9"):
                            ui.label("Extra Rule:").classes("text-caption text-grey-4")
                            extra_rule_field_select = ui.select(
                                options=[m.key for m in SCREENER_METRIC_REGISTRY],
                                value=SCREENER_METRIC_REGISTRY[0].key,
                                label="Metric",
                            ).props("dense outlined stack-label options-dense").classes("w-44")
                            extra_rule_op_select = ui.select(
                                options=[">=", ">", "<=", "<", "==", "!="],
                                value=">=",
                                label="Op",
                            ).props("dense outlined stack-label options-dense").classes("w-20")
                            extra_rule_val_input = ui.input(
                                label="Threshold", placeholder="0.0"
                            ).props("dense outlined stack-label").classes("w-28")

                            def add_extra_rule() -> None:
                                field = extra_rule_field_select.value
                                op: FilterOperator = extra_rule_op_select.value or ">="
                                val = _parse_optional_float(extra_rule_val_input.value)
                                if not field or val is None:
                                    ui.notify("Enter a metric and numeric threshold.", type="warning")
                                    return
                                state.extra_rules.append(
                                    FilterRule(field=str(field), operator=op, threshold=val)
                                )
                                extra_rule_val_input.value = ""
                                refresh_extra_rules_chips()
                                reapply_screener_filters_in_memory()

                            ui.button("Add Rule", icon="add", on_click=add_extra_rule).props(
                                "dense outline no-caps size=sm color=primary"
                            )
                            extra_rules_container = ui.row().classes("items-center gap-1 wrap")
                            refresh_extra_rules_chips()

                    screener_kpi_row = ui.row().classes(
                        "viewer-card w-full px-3 py-1.5 items-center gap-4 wrap"
                    )

                    # Visuals: Filter Funnel + Pass/Fail Scatter side-by-side
                    with ui.row().classes("w-full gap-2 no-wrap"):
                        with ui.card().classes("viewer-card w-1/2 p-2"):
                            ui.label("Filter Funnel (Remaining Symbols per Rule)").classes(
                                "text-caption font-bold text-grey-3 mb-1"
                            )
                            screener_funnel_chart = PlotlyChart(
                                build_screener_funnel_figure([])
                            )
                        with ui.card().classes("viewer-card w-1/2 p-2"):
                            ui.label("Liquidity vs. Price (Log Scale — Pass / Fail)").classes(
                                "text-caption font-bold text-grey-3 mb-1"
                            )
                            screener_scatter_chart = PlotlyChart(
                                build_screener_scatter_figure([])
                            )

                    # Ranked Symbol Table
                    with ui.card().classes("viewer-card w-full p-2"):
                        with ui.row().classes("w-full items-center justify-between gap-2 mb-2"):
                            ui.label(
                                "Ranked Symbols (click any row to open in Symbol Inspector)"
                            ).classes("text-caption font-bold text-grey-3")
                            with ui.row().classes("items-center gap-3"):
                                ui.input(
                                    placeholder="Filter symbol...",
                                    value=state.screener_search,
                                    on_change=lambda e: (
                                        setattr(state, "screener_search", e.value or ""),
                                        render_screener_outputs(),
                                    ),
                                ).props("dense outlined clearable").classes("w-36")
                                ui.checkbox(
                                    "Passed only",
                                    value=state.screener_passed_only,
                                    on_change=lambda e: (
                                        setattr(state, "screener_passed_only", bool(e.value)),
                                        render_screener_outputs(),
                                    ),
                                ).props("dense")

                        screener_table = ui.table(
                            columns=SCREENER_TABLE_COLUMNS,
                            rows=[],
                            row_key="symbol",
                            pagination={
                                "rowsPerPage": 25,
                                "sortBy": "avg_daily_dollar_volume",
                                "descending": True,
                            },
                        ).classes("w-full").props("dense flat bordered dark")

                        async def on_screener_row_click(e: Any) -> None:
                            row = e.args[1] if isinstance(e.args, list) and len(e.args) > 1 else None
                            if isinstance(row, dict) and "symbol" in row:
                                await jump_to_symbol_inspector(str(row["symbol"]))

                        screener_table.on("rowClick", on_screener_row_click)

                # ==================== TAB 3: SYMBOL INSPECTOR ====================
                with ui.tab_panel("inspector").classes("p-0 w-full flex flex-col gap-2"):
                    with ui.card().classes("viewer-card w-full p-2"):
                        with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                            ui.input(
                                placeholder="Search symbol...",
                                value=state.inspector_symbol_query,
                                on_change=lambda e: apply_inspector_symbol_filter(e.value or ""),
                            ).props("dense outlined clearable").classes("w-36")

                            inspector_symbol_select = ui.select(
                                options=[],
                                label="Symbol",
                                on_change=lambda e: setattr(state, "inspector_symbol", e.value),
                            ).props("dense outlined stack-label options-dense").classes("w-36")

                            inspector_subpane_select = ui.select(
                                options=SUBPANE_LABELS,
                                value=state.subpane_metric,
                                label="Sub-Pane",
                                on_change=lambda e: (
                                    setattr(state, "subpane_metric", e.value or "volume"),
                                    refresh_inspector_views(),
                                ),
                            ).props("dense outlined stack-label options-dense").classes("w-36")

                            ui.input(
                                label="SMA periods",
                                value=state.sma_periods_text,
                                placeholder="20, 50",
                                on_change=lambda e: setattr(
                                    state, "sma_periods_text", e.value or ""
                                ),
                            ).props("dense outlined stack-label clearable").classes("w-32")

                            ui.input(
                                label="EMA periods",
                                value=state.ema_periods_text,
                                placeholder="9, 21",
                                on_change=lambda e: setattr(
                                    state, "ema_periods_text", e.value or ""
                                ),
                            ).props("dense outlined stack-label clearable").classes("w-32")

                            with ui.element("div").classes("toolbar-toggle-box"):
                                ui.checkbox(
                                    "VWAP",
                                    value=state.show_vwap,
                                    on_change=lambda e: setattr(
                                        state, "show_vwap", bool(e.value)
                                    ),
                                ).props("dense")

                            inspector_combine_switch = ui.switch(
                                "Combined Daily",
                                value=state.combine_daily,
                                on_change=lambda e: setattr(
                                    state, "combine_daily", bool(e.value)
                                ),
                            ).props("dense")

                            ui.toggle(
                                {"compact": "Compact", "calendar": "Calendar"},
                                value=state.axis_mode,
                                on_change=lambda e: (
                                    setattr(state, "axis_mode", e.value),
                                    refresh_inspector_views(),
                                ),
                            ).props("dense no-caps toggle-color=secondary")

                            ui.button(
                                "Load", icon="refresh", on_click=load_inspector_symbol
                            ).props("dense no-caps color=primary")

                            deep_link_btn = ui.button(
                                "Open in 1-Min Viewer",
                                icon="open_in_new",
                                on_click=open_in_min_viewer,
                            ).props("dense outline no-caps color=secondary")
                            deep_link_btn.disable()

                        with ui.row().classes("w-full items-center gap-3 wrap mt-2"):
                            ui.label("Sessions:").classes("text-caption text-grey-4 font-bold")
                            for sess in SUMMARY_SESSIONS:
                                def make_insp_sess_cb(s: SummarySession = sess) -> Any:
                                    def _cb(e: Any) -> None:
                                        if e.value:
                                            state.inspector_sessions.add(s)
                                        else:
                                            state.inspector_sessions.discard(s)
                                    return _cb

                                ui.checkbox(
                                    SUMMARY_SESSION_LABELS[sess],
                                    value=sess in state.inspector_sessions,
                                    on_change=make_insp_sess_cb(sess),
                                ).props("dense")

                    inspector_kpi_row = ui.row().classes(
                        "viewer-card w-full px-3 py-1.5 items-center gap-4 wrap"
                    )

                    with ui.card().classes("viewer-card w-full p-1"):
                        inspector_chart = PlotlyChart(
                            build_symbol_summary_figure(
                                pd.DataFrame(),
                                timeframe="1Day",
                                combined_daily=True,
                            )
                        )

                    with ui.card().classes("viewer-card w-full p-2"):
                        ui.label("Summary Rows (most recent 500 bars)").classes(
                            "text-caption font-bold text-grey-3 mb-1"
                        )
                        inspector_table = ui.table(
                            columns=RAW_ROW_COLUMNS,
                            rows=[],
                            row_key="_row_id",
                            pagination={"rowsPerPage": 25},
                        ).classes("w-full").props("dense flat bordered dark")

            # Bottom Status Bar
            status_label = ui.label(f"Summary Dir: {state.summary_dir}").classes(
                "text-caption text-grey-5"
            )

        # Initial lightweight footer scan
        ui.timer(0.1, rescan_summary_dir, once=True)
