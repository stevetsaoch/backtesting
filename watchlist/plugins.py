"""Optional ``WatchlistFilterPlugin`` protocol and ``pkgutil`` auto-discovery."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Mapping
from typing import Protocol, TypeVar, overload, runtime_checkable
from zoneinfo import ZoneInfo

from indicator.contract import IndicatorValue

_INTERNAL_MODULES: frozenset[str] = frozenset(
    {"engine", "interfaces", "manager", "plugins", "registry", "schemas"}
)
_WATCHLIST_HOOKS: dict[str, WatchlistFilterPlugin] = {}
_DISCOVERED: bool = False


@runtime_checkable
class WatchlistFilterPlugin(Protocol):
    """Custom Python filter/ranking hook executed after declarative rules."""

    name: str
    description: str

    def filter_and_rank(
        self,
        snapshot: Mapping[str, Mapping[str, IndicatorValue]],
        params: Mapping[str, object],
        market_tz: ZoneInfo,
    ) -> tuple[str, ...]: ...


THook = TypeVar("THook", bound=WatchlistFilterPlugin)


def register_watchlist_hook_plugin(
    plugin: WatchlistFilterPlugin,
) -> WatchlistFilterPlugin:
    """Register a ``WatchlistFilterPlugin`` instance, rejecting invalid or duplicate names."""
    name = plugin.name.strip()
    if not name:
        raise ValueError("Watchlist hook name must be a non-empty string.")
    if name != plugin.name:
        raise ValueError(
            f"Watchlist hook name {plugin.name!r} must not have leading/trailing whitespace."
        )
    if name in _WATCHLIST_HOOKS:
        raise ValueError(f"Duplicate watchlist hook name {name!r} is already registered.")
    _WATCHLIST_HOOKS[name] = plugin
    return plugin


@overload
def register_watchlist_hook(plugin_or_cls: type[THook]) -> type[THook]: ...


@overload
def register_watchlist_hook(plugin_or_cls: THook) -> THook: ...


def register_watchlist_hook(
    plugin_or_cls: type[THook] | THook,
) -> type[THook] | THook:
    """Decorator or helper to register a ``WatchlistFilterPlugin`` class or instance."""
    if isinstance(plugin_or_cls, type):
        register_watchlist_hook_plugin(plugin_or_cls())
        return plugin_or_cls
    register_watchlist_hook_plugin(plugin_or_cls)
    return plugin_or_cls


def unregister_watchlist_hook(name: str) -> None:
    """Remove a registered watchlist hook by name if present."""
    _WATCHLIST_HOOKS.pop(name, None)


def reset_watchlist_hook_registry() -> None:
    """Clear registered watchlist hooks and reset discovery state."""
    global _DISCOVERED
    _WATCHLIST_HOOKS.clear()
    _DISCOVERED = False


def discover_watchlist_hooks(*, force: bool = False) -> tuple[str, ...]:
    """Import non-private custom hook modules under ``watchlist``.

    Skips ``_``-prefixed modules (templates) and internal package modules.
    """
    global _DISCOVERED
    if _DISCOVERED and not force:
        return ()

    package = importlib.import_module("watchlist")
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


def get_watchlist_hook(name: str) -> WatchlistFilterPlugin:
    """Look up a registered watchlist hook by name."""
    discover_watchlist_hooks()
    plugin = _WATCHLIST_HOOKS.get(name)
    if plugin is None:
        available = sorted(_WATCHLIST_HOOKS.keys())
        raise KeyError(
            f"Unknown watchlist hook {name!r}. Available hooks: {available}"
        )
    return plugin


def list_watchlist_hooks() -> tuple[WatchlistFilterPlugin, ...]:
    """Return all registered watchlist hooks sorted by name."""
    discover_watchlist_hooks()
    return tuple(_WATCHLIST_HOOKS[name] for name in sorted(_WATCHLIST_HOOKS))


__all__ = [
    "WatchlistFilterPlugin",
    "discover_watchlist_hooks",
    "get_watchlist_hook",
    "list_watchlist_hooks",
    "register_watchlist_hook",
    "register_watchlist_hook_plugin",
    "reset_watchlist_hook_registry",
    "unregister_watchlist_hook",
]
