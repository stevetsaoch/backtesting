"""Constants, metric registry, and result DTOs for /summary.

Domain metric registry and constants live in ``market_data.summary.screener_registry``;
this module re-exports them alongside GUI-specific loader DTOs.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from gui.models import (
    IndicatorSeries,
    SummaryTimeframe,
)
from market_data.summary.screener_registry import (
    BASE_SUMMARY_COLUMNS,
    FILTER_OPERATORS,
    MONTH_FILE_RE,
    SCREENER_CORE_COLUMNS,
    SCREENER_METRIC_MAP,
    SCREENER_METRIC_REGISTRY,
    ScreenerMetricDef,
    format_bound,
)
from market_data.summary.timezones import DEFAULT_MARKET_TIMEZONE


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
    timezone: str = DEFAULT_MARKET_TIMEZONE


__all__ = [
    "BASE_SUMMARY_COLUMNS",
    "FILTER_OPERATORS",
    "MONTH_FILE_RE",
    "SCREENER_CORE_COLUMNS",
    "SCREENER_METRIC_MAP",
    "SCREENER_METRIC_REGISTRY",
    "ScreenerMetricDef",
    "SymbolSummaryLoadResult",
    "format_bound",
]
