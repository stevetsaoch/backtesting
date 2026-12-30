from __future__ import annotations

from typing import TYPE_CHECKING

from market_data.summary.bar_aggregator import (
    JOB_BAR_1DAY_ET,
    JOB_BAR_1HOUR_ET,
    Bar1DayETJob,
    Bar1HourETJob,
    CalendarMonthSegments,
    ETBarSummaryBundle,
    aggregate_symbol_bars,
    build_calendar_month_segments,
)
from market_data.summary.protocol import (
    BAR_SUMMARY_ARROW_SCHEMA,
    MonthSummaryContext,
    MultiOutputSummaryJob,
    SummaryJob,
    SummaryJobOutput,
    write_parquet_atomic,
)
from market_data.summary.screener import (
    aggregate_screener_date_range,
    aggregate_screener_universe,
    apply_screener_filters,
    clear_summary_caches,
    discover_extra_numeric_columns,
    discover_summary_months,
    export_screener_rows_csv,
    export_screener_spec_json,
    inspect_all_summary_months,
    inspect_summary_month,
    list_symbols_for_months,
    read_month_with_sidecar,
    run_screener,
    select_month_range,
    sidecar_path,
)
from market_data.summary.screener_models import (
    SUMMARY_SESSIONS,
    SUMMARY_TIMEFRAMES,
    FilterOperator,
    FilterRule,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummarySession,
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
from market_data.summary.screeners import (
    CustomMetricPlugin,
    CustomScreenerPlugin,
    ScreenerContext,
    ScreenerMetricFormatKind,
    discover_screener_plugins,
    get_custom_metric,
    get_screener,
    list_custom_metrics,
    list_screeners,
    register_custom_metric,
    register_custom_screener,
    register_metric,
    register_screener,
)

if TYPE_CHECKING:
    from market_data.summary.repository import SummaryIndexRepository


def __getattr__(name: str) -> object:
    if name == "SummaryIndexRepository":
        from market_data.summary.repository import SummaryIndexRepository

        return SummaryIndexRepository
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BAR_SUMMARY_ARROW_SCHEMA",
    "BASE_SUMMARY_COLUMNS",
    "Bar1DayETJob",
    "Bar1HourETJob",
    "CalendarMonthSegments",
    "CustomMetricPlugin",
    "CustomScreenerPlugin",
    "ETBarSummaryBundle",
    "FILTER_OPERATORS",
    "FilterOperator",
    "FilterRule",
    "JOB_BAR_1DAY_ET",
    "JOB_BAR_1HOUR_ET",
    "MONTH_FILE_RE",
    "MonthSummaryContext",
    "MultiOutputSummaryJob",
    "SCREENER_CORE_COLUMNS",
    "SCREENER_METRIC_MAP",
    "SCREENER_METRIC_REGISTRY",
    "SUMMARY_SESSIONS",
    "SUMMARY_TIMEFRAMES",
    "ScreenerContext",
    "ScreenerFilterSpec",
    "ScreenerFunnelStage",
    "ScreenerMetricDef",
    "ScreenerMetricFormatKind",
    "ScreenerResult",
    "ScreenerSymbolRow",
    "SummaryIndexRepository",
    "SummaryJob",
    "SummaryJobOutput",
    "SummaryMonthDetail",
    "SummaryMonthMeta",
    "SummarySession",
    "SummaryTimeframe",
    "aggregate_screener_date_range",
    "aggregate_screener_universe",
    "aggregate_symbol_bars",
    "apply_screener_filters",
    "build_calendar_month_segments",
    "clear_summary_caches",
    "discover_extra_numeric_columns",
    "discover_screener_plugins",
    "discover_summary_months",
    "export_screener_rows_csv",
    "export_screener_spec_json",
    "format_bound",
    "get_custom_metric",
    "get_screener",
    "inspect_all_summary_months",
    "inspect_summary_month",
    "list_custom_metrics",
    "list_screeners",
    "list_symbols_for_months",
    "read_month_with_sidecar",
    "register_custom_metric",
    "register_custom_screener",
    "register_metric",
    "register_screener",
    "run_screener",
    "select_month_range",
    "sidecar_path",
    "write_parquet_atomic",
]
