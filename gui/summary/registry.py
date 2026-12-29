"""Constants, metric registry, and result DTOs for /summary."""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from gui.models import (
    FilterOperator,
    IndicatorSeries,
    SummaryTimeframe,
)

MONTH_FILE_RE = re.compile(r"^(\d{4})-(\d{2})\.parquet$")

BASE_SUMMARY_COLUMNS: frozenset[str] = frozenset(
    {
        "symbol",
        "date",
        "started_at_et",
        "ended_at_et",
        "started_at_utc",
        "ended_at_utc",
        "session",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "vwap",
        "dollar_volume",
        "trade_count",
        "bar_count",
    }
)

SCREENER_CORE_COLUMNS: tuple[str, ...] = (
    "symbol",
    "date",
    "started_at_et",
    "session",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "dollar_volume",
    "trade_count",
    "bar_count",
)

FILTER_OPERATORS: dict[FilterOperator, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


@dataclass(frozen=True)
class ScreenerMetricDef:
    """Declarative registry entry for a screener metric & its filter bounds."""

    key: str
    label: str
    unit: str
    format_kind: Literal["price", "currency", "integer", "percent", "float"]
    min_spec_field: str | None = None
    max_spec_field: str | None = None
    higher_is_better: bool = True


SCREENER_METRIC_REGISTRY: tuple[ScreenerMetricDef, ...] = (
    ScreenerMetricDef(
        key="last_close",
        label="Last Close",
        unit="$",
        format_kind="price",
        min_spec_field="min_close",
        max_spec_field="max_close",
    ),
    ScreenerMetricDef(
        key="avg_daily_dollar_volume",
        label="Avg Daily $ Vol",
        unit="$",
        format_kind="currency",
        min_spec_field="min_avg_dollar_volume",
        max_spec_field="max_avg_dollar_volume",
    ),
    ScreenerMetricDef(
        key="avg_volume",
        label="Avg Bar Vol",
        unit="",
        format_kind="integer",
        min_spec_field="min_avg_volume",
    ),
    ScreenerMetricDef(
        key="active_days",
        label="Active Days",
        unit="d",
        format_kind="integer",
        min_spec_field="min_active_days",
    ),
    ScreenerMetricDef(
        key="active_bars",
        label="Active Bars",
        unit="",
        format_kind="integer",
        min_spec_field="min_active_bars",
    ),
    ScreenerMetricDef(
        key="avg_trade_count",
        label="Avg Trades",
        unit="",
        format_kind="integer",
        min_spec_field="min_avg_trade_count",
    ),
    ScreenerMetricDef(
        key="avg_bar_count",
        label="Avg 1m Bars",
        unit="",
        format_kind="float",
        min_spec_field="min_avg_bar_count",
    ),
    ScreenerMetricDef(
        key="return_pct",
        label="Period Return %",
        unit="%",
        format_kind="percent",
        min_spec_field="min_return_pct",
        max_spec_field="max_return_pct",
    ),
    ScreenerMetricDef(
        key="avg_range_pct",
        label="Avg Range %",
        unit="%",
        format_kind="percent",
        min_spec_field="min_avg_range_pct",
        max_spec_field="max_avg_range_pct",
    ),
)

SCREENER_METRIC_MAP: dict[str, ScreenerMetricDef] = {
    m.key: m for m in SCREENER_METRIC_REGISTRY
}


@dataclass(frozen=True)
class SymbolSummaryLoadResult:
    """Loaded symbol bar DataFrame, indicators, and warm-up metadata."""

    symbol: str
    timeframe: SummaryTimeframe
    display_df: pd.DataFrame
    overlays: list[IndicatorSeries]
    sub_indicators: list[IndicatorSeries]
    extra_columns: tuple[str, ...]
    loaded_months: tuple[str, ...]
    warmup_months: tuple[str, ...]
    combined_daily: bool


def format_bound(metric: ScreenerMetricDef, bound: float) -> str:
    """Format a metric filter bound for display in the screener funnel."""
    if metric.format_kind == "currency":
        if abs(bound) >= 1_000_000:
            return f"${bound / 1_000_000:,.2f}M"
        if abs(bound) >= 1_000:
            return f"${bound / 1_000:,.1f}K"
        return f"${bound:,.0f}"
    if metric.format_kind == "price":
        return f"${bound:,.2f}"
    if metric.format_kind == "percent":
        return f"{bound:,.2f}%"
    if metric.format_kind == "integer":
        return f"{bound:,.0f}"
    return f"{bound:,.2f}"
