"""Auto-discovery registry for signal plugins under ``trading_signal.plugins``."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any

from trading_signal.contract import (
    SignalPlugin,
    _SIGNAL_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    register_signal,
    register_signal_plugin,
    unregister_signal_plugin,
)

_INTERNAL_MODULES: frozenset[str] = frozenset({"registry"})
_DISCOVERED: bool = False


def reset_signal_plugin_registry() -> None:
    """Clear all registered signal plugins and reset discovery state."""
    global _DISCOVERED
    _SIGNAL_PLUGINS.clear()
    _DISCOVERED = False


def discover_signal_plugins(*, force: bool = False) -> tuple[str, ...]:
    """Import non-private plugin modules under ``trading_signal.plugins``."""
    global _DISCOVERED
    if _DISCOVERED and not force:
        return ()

    package = importlib.import_module("trading_signal.plugins")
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


def get_signal_plugin(name: str) -> SignalPlugin[Any]:
    """Look up a registered signal plugin by name."""
    discover_signal_plugins()
    plugin = _SIGNAL_PLUGINS.get(name)
    if plugin is None:
        available = sorted(_SIGNAL_PLUGINS.keys())
        raise KeyError(
            f"Unknown signal plugin {name!r}. Available signal plugins: {available}"
        )
    return plugin


def list_signal_plugins() -> tuple[SignalPlugin[Any], ...]:
    """Return all registered signal plugins sorted by name."""
    discover_signal_plugins()
    return tuple(_SIGNAL_PLUGINS[name] for name in sorted(_SIGNAL_PLUGINS))


__all__ = [
    "discover_signal_plugins",
    "get_signal_plugin",
    "list_signal_plugins",
    "register_signal",
    "register_signal_plugin",
    "reset_signal_plugin_registry",
    "unregister_signal_plugin",
]
