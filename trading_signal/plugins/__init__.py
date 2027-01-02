"""Auto-discovered signal plugins package."""

from trading_signal.plugins.registry import (
    discover_signal_plugins,
    get_signal_plugin,
    list_signal_plugins,
    register_signal,
    register_signal_plugin,
    reset_signal_plugin_registry,
    unregister_signal_plugin,
)

__all__ = [
    "discover_signal_plugins",
    "get_signal_plugin",
    "list_signal_plugins",
    "register_signal",
    "register_signal_plugin",
    "reset_signal_plugin_registry",
    "unregister_signal_plugin",
]
