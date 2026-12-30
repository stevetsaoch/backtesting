"""Drop-in custom metric and custom screener plugin package."""

from __future__ import annotations

from market_data.summary.screeners.protocol import (
    CustomMetricPlugin,
    CustomScreenerPlugin,
    ScreenerContext,
    ScreenerMetricFormatKind,
)
from market_data.summary.screeners.registry import (
    discover_screener_plugins,
    get_custom_metric,
    get_screener,
    list_custom_metrics,
    list_screeners,
    register_custom_metric,
    register_custom_screener,
    register_metric,
    register_screener,
    reset_screener_plugin_registry,
    unregister_custom_metric,
    unregister_custom_screener,
)

__all__ = [
    "CustomMetricPlugin",
    "CustomScreenerPlugin",
    "ScreenerContext",
    "ScreenerMetricFormatKind",
    "discover_screener_plugins",
    "get_custom_metric",
    "get_screener",
    "list_custom_metrics",
    "list_screeners",
    "register_custom_metric",
    "register_custom_screener",
    "register_metric",
    "register_screener",
    "reset_screener_plugin_registry",
    "unregister_custom_metric",
    "unregister_custom_screener",
]
