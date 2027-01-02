"""Auto-discovered indicator plugins package."""

from indicator.plugins.registry import (
    discover_indicator_plugins,
    get_indicator_plugin,
    list_indicator_plugins,
    register_indicator,
    register_indicator_plugin,
    reset_indicator_plugin_registry,
    unregister_indicator_plugin,
)

__all__ = [
    "discover_indicator_plugins",
    "get_indicator_plugin",
    "list_indicator_plugins",
    "register_indicator",
    "register_indicator_plugin",
    "reset_indicator_plugin_registry",
    "unregister_indicator_plugin",
]
