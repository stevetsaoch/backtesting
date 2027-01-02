"""Auto-discovery registry for indicator plugins under ``indicator.plugins``."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from indicator.contract import (
    IndicatorOutputSpec,
    IndicatorPlugin,
    _INDICATOR_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    _INDICATOR_REGISTRY_LOCK,  # pyright: ignore[reportPrivateUsage]
    register_indicator,
    register_indicator_plugin,
    unregister_indicator_plugin,
)

IndicatorKind = Literal["field", "composite"]


class IndicatorPluginSummary(BaseModel):
    """Read-only metadata descriptor for a registered ``IndicatorPlugin``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str
    kind: IndicatorKind
    is_builtin: bool
    source_path: str | None = None
    upstream_slots: tuple[str, ...] = ()
    default_outputs: tuple[IndicatorOutputSpec, ...] = ()
    params_schema: dict[str, Any] = Field(default_factory=dict)


_INTERNAL_MODULES: frozenset[str] = frozenset({"registry"})
_DISCOVERED: bool = False


def reset_indicator_plugin_registry() -> None:
    """Clear all registered indicator plugins and reset discovery state."""
    global _DISCOVERED
    with _INDICATOR_REGISTRY_LOCK:
        _INDICATOR_PLUGINS.clear()
        _DISCOVERED = False


def discover_indicator_plugins(*, force: bool = False) -> tuple[str, ...]:
    """Import built-ins and non-private plugin modules under ``indicator.plugins``.

    Modules whose leaf name starts with ``_`` (such as ``_example_template.py``)
    and internal package modules (``registry``) are skipped.
    """
    global _DISCOVERED
    with _INDICATOR_REGISTRY_LOCK:
        if _DISCOVERED and not force:
            return ()

        discovered: list[str] = []
        importlib.import_module("indicator.builtins")
        discovered.append("indicator.builtins")

        package = importlib.import_module("indicator.plugins")
        package_path = getattr(package, "__path__", None)
        if package_path is None:
            _DISCOVERED = True
            return tuple(discovered)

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
    with _INDICATOR_REGISTRY_LOCK:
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
    with _INDICATOR_REGISTRY_LOCK:
        discover_indicator_plugins()
        return tuple(_INDICATOR_PLUGINS[name] for name in sorted(_INDICATOR_PLUGINS))


def _build_indicator_summary(plugin: IndicatorPlugin[Any]) -> IndicatorPluginSummary:
    plugin_cls = type(plugin)
    mod = inspect.getmodule(plugin_cls)
    mod_name = getattr(mod, "__name__", "")
    is_builtin = mod_name == "indicator.builtins"
    source_path: str | None = None
    if not is_builtin:
        try:
            source_path = inspect.getsourcefile(plugin_cls)
        except (OSError, TypeError):
            source_path = None
    default_outputs: tuple[IndicatorOutputSpec, ...] = ()
    try:
        params = plugin.params_model()
        default_outputs = tuple(plugin.outputs_for(params))
    except (TypeError, ValueError):
        default_outputs = ()
    return IndicatorPluginSummary(
        name=plugin.name,
        description=plugin.description,
        kind="composite" if plugin.upstream_slots else "field",
        is_builtin=is_builtin,
        source_path=source_path,
        upstream_slots=tuple(plugin.upstream_slots),
        default_outputs=default_outputs,
        params_schema=plugin.params_model.model_json_schema(),
    )


def list_indicator_plugin_metadata() -> tuple[IndicatorPluginSummary, ...]:
    """Return read-only metadata descriptors for all registered indicator plugins."""
    with _INDICATOR_REGISTRY_LOCK:
        discover_indicator_plugins()
        return tuple(
            _build_indicator_summary(_INDICATOR_PLUGINS[name])
            for name in sorted(_INDICATOR_PLUGINS)
        )


__all__ = [
    "IndicatorKind",
    "IndicatorPluginSummary",
    "discover_indicator_plugins",
    "get_indicator_plugin",
    "list_indicator_plugin_metadata",
    "list_indicator_plugins",
    "register_indicator",
    "register_indicator_plugin",
    "reset_indicator_plugin_registry",
    "unregister_indicator_plugin",
]
