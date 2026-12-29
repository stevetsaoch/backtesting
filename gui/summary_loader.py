"""Parquet-only discovery, streaming screener, and symbol loader for /summary.

Thin facade re-exporting cohesive submodules under ``gui.summary``.
Strictly read-only and independent of Postgres (per ``gui/AGENTS.md``).
"""

from __future__ import annotations

from gui.summary.discovery import (
    _MONTH_DETAIL_CACHE,
    _MONTH_SYMBOLS_CACHE,
    clear_summary_caches,
    discover_extra_numeric_columns as _discover_extra_numeric_columns,
    discover_summary_months,
    inspect_all_summary_months,
    inspect_summary_month,
    is_numeric_arrow_type as _is_numeric_arrow_type,
    list_symbols_for_months,
    read_month_with_sidecar as _read_month_with_sidecar,
    select_month_range,
    sidecar_path as _sidecar_path,
)
from gui.summary.registry import (
    BASE_SUMMARY_COLUMNS,
    FILTER_OPERATORS as _FILTER_OPERATORS,
    MONTH_FILE_RE,
    SCREENER_CORE_COLUMNS,
    SCREENER_METRIC_MAP,
    SCREENER_METRIC_REGISTRY,
    ScreenerMetricDef,
    SymbolSummaryLoadResult,
    format_bound as _format_bound,
)
from gui.summary.screener import (
    _SymbolAccumulator,
    _metric_value_for_row,
    aggregate_screener_universe,
    apply_screener_filters,
    export_screener_rows_csv,
    export_screener_spec_json,
)
from gui.summary.symbol_loader import (
    _estimate_warmup_months,
    _select_contiguous_warmup_months,
    combine_daily_sessions_df,
    load_symbol_summary,
)

__all__ = [
    "BASE_SUMMARY_COLUMNS",
    "MONTH_FILE_RE",
    "SCREENER_CORE_COLUMNS",
    "SCREENER_METRIC_MAP",
    "SCREENER_METRIC_REGISTRY",
    "ScreenerMetricDef",
    "SymbolSummaryLoadResult",
    "aggregate_screener_universe",
    "apply_screener_filters",
    "clear_summary_caches",
    "combine_daily_sessions_df",
    "discover_summary_months",
    "export_screener_rows_csv",
    "export_screener_spec_json",
    "inspect_all_summary_months",
    "inspect_summary_month",
    "list_symbols_for_months",
    "load_symbol_summary",
    "select_month_range",
]
