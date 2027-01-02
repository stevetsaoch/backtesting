"""Auto-discovery registry for indicator plugins under ``indicator.plugins``."""

from __future__ import annotations

import importlib
import pkgutil

from typing import Any

from indicator.contract import (
    IndicatorPlugin,
    _INDICATOR_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    register_indicator,
    register_indicator_plugin,
    unregister_indicator_plugin,
)

_INTERNAL_MODULES: frozenset[str] = frozenset({"registry"})
_DISCOVERED: bool = False


def reset_indicator_plugin_registry() -> None:
    """Clear all registered indicator plugins and reset discovery state."""
    global _DISCOVERED
    _INDICATOR_PLUGINS.clear()
    _DISCOVERED = False


def discover_indicator_plugins(*, force: bool = False) -> tuple[str, ...]:
    """Import non-private plugin modules under ``indicator.plugins``.

    Modules whose leaf name starts with ``_`` (such as ``_example_template.py``)
    and internal package modules (``registry``) are skipped.
    """
    global _DISCOVERED
    if _DISCOVERED and not force:
        return ()

    package = importlib.import_module("indicator.plugins")
    package_path = getattr(package, "__path__", None)
    if package_path is None:
        _DISCOVERED = True
        return ()

    discovered: list[str] = []
    module_infos = sorted(
        pkgutil.iter_modules(package_path, prefix=f"{package.__name__}."),
        key=lambda info: info.name,
    )
    for info in module_infos:
        leaf = info.name.rsplit(".", 1)[-1]
        if leaf.startswith("_") or leaf in _INTERNAL_MODULES:
            continue
        importlib.import_module(info.name)
        discovered.append(info.name)

    _DISCOVERED = True
    return tuple(discovered)


def get_indicator_plugin(name: str) -> IndicatorPlugin[Any]:
    """Look up a registered indicator plugin by name."""
    discover_indicator_plugins()
    plugin = _INDICATOR_PLUGINS.get(name)
    if plugin is None:
        available = sorted(_INDICATOR_PLUGINS.keys())
        raise KeyError(
            f"Unknown indicator plugin {name!r}. Available indicator plugins: {available}"
        )
    return plugin


def list_indicator_plugins() -> tuple[IndicatorPlugin[Any], ...]:
    """Return all registered indicator plugins sorted by name."""
    discover_indicator_plugins()
    return tuple(_INDICATOR_PLUGINS[name] for name in sorted(_INDICATOR_PLUGINS))


__all__ = [
    "discover_indicator_plugins",
    "get_indicator_plugin",
    "list_indicator_plugins",
    "register_indicator",
    "register_indicator_plugin",
    "reset_indicator_plugin_registry",
    "unregister_indicator_plugin",
]
