"""Central plugin registry and auto-discovery for custom metrics and screeners."""

from __future__ import annotations

import importlib
import pkgutil
from typing import TypeVar, overload

from market_data.summary.screener_registry import SCREENER_METRIC_MAP
from market_data.summary.screeners.protocol import (
    CustomMetricPlugin,
    CustomScreenerPlugin,
)

_INTERNAL_MODULES: frozenset[str] = frozenset({"protocol", "registry"})

_CUSTOM_METRICS: dict[str, CustomMetricPlugin] = {}
_CUSTOM_SCREENERS: dict[str, CustomScreenerPlugin] = {}
_DISCOVERED: bool = False

TMetric = TypeVar("TMetric", bound=CustomMetricPlugin)
TScreener = TypeVar("TScreener", bound=CustomScreenerPlugin)


def register_custom_metric(plugin: CustomMetricPlugin) -> CustomMetricPlugin:
    """Register a ``CustomMetricPlugin`` instance, rejecting invalid or duplicate keys."""
    key = plugin.key.strip()
    if not key:
        raise ValueError("Custom metric plugin key must be a non-empty string.")
    if key != plugin.key:
        raise ValueError(
            f"Custom metric plugin key {plugin.key!r} must not have leading/trailing whitespace."
        )
    if key in SCREENER_METRIC_MAP:
        raise ValueError(
            f"Custom metric key {key!r} collides with a built-in screener metric."
        )
    if key in _CUSTOM_METRICS:
        raise ValueError(f"Duplicate custom metric key {key!r} is already registered.")
    _CUSTOM_METRICS[key] = plugin
    return plugin


@overload
def register_metric(plugin_or_cls: type[TMetric]) -> type[TMetric]: ...


@overload
def register_metric(plugin_or_cls: TMetric) -> TMetric: ...


def register_metric(
    plugin_or_cls: type[TMetric] | TMetric,
) -> type[TMetric] | TMetric:
    """Decorator or helper to register a ``CustomMetricPlugin`` class or instance."""
    if isinstance(plugin_or_cls, type):
        instance = plugin_or_cls()
        register_custom_metric(instance)
        return plugin_or_cls
    register_custom_metric(plugin_or_cls)
    return plugin_or_cls


def register_custom_screener(plugin: CustomScreenerPlugin) -> CustomScreenerPlugin:
    """Register a ``CustomScreenerPlugin`` instance, rejecting invalid or duplicate names."""
    name = plugin.name.strip()
    if not name:
        raise ValueError("Custom screener plugin name must be a non-empty string.")
    if name != plugin.name:
        raise ValueError(
            f"Custom screener plugin name {plugin.name!r} must not have leading/trailing whitespace."
        )
    if name in _CUSTOM_SCREENERS:
        raise ValueError(
            f"Duplicate custom screener name {name!r} is already registered."
        )
    _CUSTOM_SCREENERS[name] = plugin
    return plugin


@overload
def register_screener(plugin_or_cls: type[TScreener]) -> type[TScreener]: ...


@overload
def register_screener(plugin_or_cls: TScreener) -> TScreener: ...


def register_screener(
    plugin_or_cls: type[TScreener] | TScreener,
) -> type[TScreener] | TScreener:
    """Decorator or helper to register a ``CustomScreenerPlugin`` class or instance."""
    if isinstance(plugin_or_cls, type):
        instance = plugin_or_cls()
        register_custom_screener(instance)
        return plugin_or_cls
    register_custom_screener(plugin_or_cls)
    return plugin_or_cls


def unregister_custom_metric(key: str) -> None:
    """Remove a registered custom metric by key if present."""
    _CUSTOM_METRICS.pop(key, None)


def unregister_custom_screener(name: str) -> None:
    """Remove a registered custom screener by name if present."""
    _CUSTOM_SCREENERS.pop(name, None)


def reset_screener_plugin_registry() -> None:
    """Clear all registered plugins and reset discovery state (primarily for tests)."""
    global _DISCOVERED
    _CUSTOM_METRICS.clear()
    _CUSTOM_SCREENERS.clear()
    _DISCOVERED = False


def discover_screener_plugins(*, force: bool = False) -> tuple[str, ...]:
    """Import non-private plugin modules under ``market_data.summary.screeners``.

    Modules whose leaf name starts with ``_`` (such as ``_example_template.py``)
    and internal package modules (``protocol``, ``registry``) are skipped.
    """
    global _DISCOVERED
    if _DISCOVERED and not force:
        return ()

    package = importlib.import_module("market_data.summary.screeners")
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


def get_screener(name: str) -> CustomScreenerPlugin:
    """Look up a registered custom screener by name."""
    discover_screener_plugins()
    plugin = _CUSTOM_SCREENERS.get(name)
    if plugin is None:
        available = sorted(_CUSTOM_SCREENERS.keys())
        raise KeyError(
            f"Unknown custom screener {name!r}. Available custom screeners: {available}"
        )
    return plugin


def list_screeners() -> tuple[CustomScreenerPlugin, ...]:
    """Return all registered custom screeners sorted by name."""
    discover_screener_plugins()
    return tuple(_CUSTOM_SCREENERS[name] for name in sorted(_CUSTOM_SCREENERS))


def get_custom_metric(key: str) -> CustomMetricPlugin:
    """Look up a registered custom metric by key."""
    discover_screener_plugins()
    plugin = _CUSTOM_METRICS.get(key)
    if plugin is None:
        available = sorted(_CUSTOM_METRICS.keys())
        raise KeyError(
            f"Unknown custom metric {key!r}. Available custom metrics: {available}"
        )
    return plugin


def list_custom_metrics() -> tuple[CustomMetricPlugin, ...]:
    """Return all registered custom metrics sorted by key."""
    discover_screener_plugins()
    return tuple(_CUSTOM_METRICS[key] for key in sorted(_CUSTOM_METRICS))
