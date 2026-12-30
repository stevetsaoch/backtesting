"""Shared state, table schemas, and formatting helpers for the /summary page."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np

from gui.models import (
    AxisMode,
    FilterRule,
    ScreenerFilterSpec,
    ScreenerResult,
    ScreenerSymbolRow,
    SUMMARY_SESSIONS,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummarySession,
    SummaryTimeframe,
)
from gui.settings import GuiSettings
from gui.summary.registry import SymbolSummaryLoadResult
from gui.summary_indicators import IndicatorRequest, parse_periods
from market_data.summary.screeners.registry import list_custom_metrics
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    MarketTimezoneInfo,
    normalize_market_timezone,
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
    {"name": "started_at_local", "label": "Start (Local)", "field": "started_at_local", "align": "left", "sortable": True},
    {"name": "session", "label": "Session", "field": "session", "align": "left", "sortable": True},
    {"name": "open", "label": "Open", "field": "open", "align": "right", "sortable": True},
    {"name": "high", "label": "High", "field": "high", "align": "right", "sortable": True},
    {"name": "low", "label": "Low", "field": "low", "align": "right", "sortable": True},
    {"name": "close", "label": "Close", "field": "close", "align": "right", "sortable": True},
    {"name": "vwap", "label": "VWAP", "field": "vwap", "align": "right", "sortable": True},
    {"name": "volume", "label": "Volume", "field": "volume", "align": "right", "sortable": True},
    {"name": "dollar_volume", "label": "$ Volume", "field": "dollar_volume", "align": "right", "sortable": True},
    {"name": "trade_count", "label": "Trades", "field": "trade_count", "align": "right", "sortable": True},
    {"name": "bar_count", "label": "Raw Bars", "field": "bar_count", "align": "right", "sortable": True},
]


def parse_optional_float(raw: str | float | int | None) -> float | None:
    """Parse a forgiving numeric text input into a finite float or None."""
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


def parse_optional_int(raw: str | float | int | None) -> int | None:
    """Parse a forgiving numeric text input into an int or None."""
    val = parse_optional_float(raw)
    return int(val) if val is not None else None


def parse_screener_params_json(raw: str) -> dict[str, Any]:
    """Parse a JSON object string into custom screener params."""
    text = raw.strip()
    if not text:
        return {}
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Screener params must be a JSON object (e.g. {\"top_n\": 50}).")
    return dict(parsed)


def build_screener_table_columns(
    extra_metrics: Sequence[str],
) -> list[dict[str, Any]]:
    """Return base screener columns plus dynamic columns for sidecar/custom metrics."""
    columns = list(SCREENER_TABLE_COLUMNS)
    plugin_labels = {m.key: m.label for m in list_custom_metrics()}
    existing_names = {str(col["name"]) for col in columns}
    for key in extra_metrics:
        if key in existing_names:
            continue
        label = plugin_labels.get(key, key.replace("_", " ").title())
        columns.append(
            {
                "name": key,
                "label": label,
                "field": key,
                "align": "right",
                "sortable": True,
            }
        )
    return columns


def _format_optional_num(value: float | int | None) -> str:
    if value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    return f"{value:g}"


def fmt_size(size_bytes: int) -> str:
    """Format byte size as human-readable B/KB/MB string."""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


def fmt_currency(value: float) -> str:
    """Format dollar volume into compact $ / K / M / B notation."""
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
        self.timezone: str = DEFAULT_MARKET_TIMEZONE
        self.discovered_timezones: list[MarketTimezoneInfo] = []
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
        self.screener_name: str | None = None
        self.screener_params_text: str = ""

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
        return [
            m
            for m in self.months_all
            if m.timezone == self.timezone and m.timeframe == self.timeframe
        ]

    def available_timeframes_on_disk(self) -> set[SummaryTimeframe]:
        return {m.timeframe for m in self.months_all if m.timezone == self.timezone}

    def ordered_sessions(self, session_set: set[SummarySession]) -> list[SummarySession]:
        return [s for s in SUMMARY_SESSIONS if s in session_set]

    def build_screener_spec(self) -> ScreenerFilterSpec:
        params: dict[str, Any] = {}
        if self.screener_params_text.strip():
            params = parse_screener_params_json(self.screener_params_text)
        return ScreenerFilterSpec(
            schema_version=1,
            timezone=self.timezone,
            timeframe=self.timeframe,
            start_month=self.start_month,
            end_month=self.end_month,
            sessions=self.ordered_sessions(self.screener_sessions) or ["rth"],
            min_close=parse_optional_float(self.min_close),
            max_close=parse_optional_float(self.max_close),
            min_avg_dollar_volume=parse_optional_float(self.min_avg_dollar_volume),
            max_avg_dollar_volume=parse_optional_float(self.max_avg_dollar_volume),
            min_avg_volume=parse_optional_float(self.min_avg_volume),
            min_active_days=parse_optional_int(self.min_active_days),
            min_active_bars=parse_optional_int(self.min_active_bars),
            min_avg_trade_count=parse_optional_float(self.min_avg_trade_count),
            min_avg_bar_count=parse_optional_float(self.min_avg_bar_count),
            min_return_pct=parse_optional_float(self.min_return_pct),
            max_return_pct=parse_optional_float(self.max_return_pct),
            min_avg_range_pct=parse_optional_float(self.min_avg_range_pct),
            max_avg_range_pct=parse_optional_float(self.max_avg_range_pct),
            extra_rules=list(self.extra_rules),
            screener_name=self.screener_name,
            screener_params=params,
        )

    def apply_screener_spec(self, spec: ScreenerFilterSpec) -> bool:
        """Populate screener inputs from a validated ``ScreenerFilterSpec``.

        Returns ``True`` when timeframe, month bounds, or sessions changed
        (indicating that a fresh Parquet scan is needed to match the spec).
        """
        new_sessions: set[SummarySession] = set(spec.sessions) or {"rth"}
        norm_tz = normalize_market_timezone(spec.timezone)
        needs_rescan = (
            norm_tz != self.timezone
            or spec.timeframe != self.timeframe
            or new_sessions != self.screener_sessions
            or (spec.start_month is not None and spec.start_month != self.start_month)
            or (spec.end_month is not None and spec.end_month != self.end_month)
        )

        self.timezone = norm_tz
        self.timeframe = spec.timeframe
        if spec.start_month is not None:
            self.start_month = spec.start_month
        if spec.end_month is not None:
            self.end_month = spec.end_month
        self.screener_sessions = new_sessions

        self.min_close = _format_optional_num(spec.min_close)
        self.max_close = _format_optional_num(spec.max_close)
        self.min_avg_dollar_volume = _format_optional_num(spec.min_avg_dollar_volume)
        self.max_avg_dollar_volume = _format_optional_num(spec.max_avg_dollar_volume)
        self.min_avg_volume = _format_optional_num(spec.min_avg_volume)
        self.min_active_days = _format_optional_num(spec.min_active_days)
        self.min_active_bars = _format_optional_num(spec.min_active_bars)
        self.min_avg_trade_count = _format_optional_num(spec.min_avg_trade_count)
        self.min_avg_bar_count = _format_optional_num(spec.min_avg_bar_count)
        self.min_return_pct = _format_optional_num(spec.min_return_pct)
        self.max_return_pct = _format_optional_num(spec.max_return_pct)
        self.min_avg_range_pct = _format_optional_num(spec.min_avg_range_pct)
        self.max_avg_range_pct = _format_optional_num(spec.max_avg_range_pct)
        self.extra_rules = list(spec.extra_rules)
        self.screener_name = spec.screener_name
        self.screener_params_text = (
            json.dumps(spec.screener_params, indent=2)
            if spec.screener_params
            else ""
        )
        return needs_rescan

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
