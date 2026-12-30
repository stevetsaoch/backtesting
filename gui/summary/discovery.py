"""Parquet-only footer discovery, cached month inspection, and sidecar reading.

Delegates to ``market_data.summary.screener`` while preserving GUI imports and caches.
"""

from __future__ import annotations

from market_data.summary.screener import (
    _MONTH_DETAIL_CACHE,
    _MONTH_SYMBOLS_CACHE,
    clear_summary_caches,
    discover_extra_numeric_columns,
    discover_summary_months,
    discover_summary_timezones,
    inspect_all_summary_months,
    inspect_summary_month,
    is_numeric_arrow_type,
    list_symbols_for_months,
    read_month_with_sidecar,
    select_month_range,
    sidecar_path,
)

__all__ = [
    "_MONTH_DETAIL_CACHE",
    "_MONTH_SYMBOLS_CACHE",
    "clear_summary_caches",
    "discover_extra_numeric_columns",
    "discover_summary_months",
    "discover_summary_timezones",
    "inspect_all_summary_months",
    "inspect_summary_month",
    "is_numeric_arrow_type",
    "list_symbols_for_months",
    "read_month_with_sidecar",
    "select_month_range",
    "sidecar_path",
]
