"""Streaming multi-month screener aggregation, filtering, and export helpers.

Delegates to ``market_data.summary.screener`` while preserving GUI imports.
"""

from __future__ import annotations

from market_data.summary.screener import (
    _SymbolAccumulator,
    _metric_value_for_row,
    aggregate_screener_date_range,
    aggregate_screener_universe,
    apply_screener_filters,
    export_screener_rows_csv,
    export_screener_spec_json,
    run_screener,
)

__all__ = [
    "_SymbolAccumulator",
    "_metric_value_for_row",
    "aggregate_screener_date_range",
    "aggregate_screener_universe",
    "apply_screener_filters",
    "export_screener_rows_csv",
    "export_screener_spec_json",
    "run_screener",
]
