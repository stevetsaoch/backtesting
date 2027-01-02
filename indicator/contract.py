"""Typed IndicatorPlugin contract, search-space schemas, and core registry storage."""

from __future__ import annotations

import datetime
import threading
from collections.abc import Mapping
from typing import (
    Annotated,
    Any,
    Literal,
    Protocol,
    TypeAlias,
    TypeVar,
    Union,
    overload,
    runtime_checkable,
)
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar, QuoteTick, TradeTick
from pydantic import BaseModel, ConfigDict, Field, model_validator

IndicatorEvent: TypeAlias = Union[Bar, QuoteTick, TradeTick]
IndicatorValue = float | int | bool | datetime.datetime | datetime.time | None
InputFeedKind = Literal["bar", "quote_tick", "trade_tick"]
OutputDType = Literal["float", "int", "bool", "timestamp"]
OutputPane = Literal["main", "sub"]


class IntRange(BaseModel):
    """Integer optimization range."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["int"] = "int"
    low: int
    high: int
    step: int = Field(default=1, ge=1)
    log: bool = False

    @model_validator(mode="after")
    def _validate_bounds(self) -> IntRange:
        if self.low > self.high:
            raise ValueError(f"IntRange low ({self.low}) must be <= high ({self.high}).")
        if self.log and self.low <= 0:
            raise ValueError(f"IntRange low ({self.low}) must be > 0 when log=True.")
        return self


class FloatRange(BaseModel):
    """Floating-point optimization range."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["float"] = "float"
    low: float
    high: float
    step: float | None = Field(default=None, gt=0.0)
    log: bool = False

    @model_validator(mode="after")
    def _validate_bounds(self) -> FloatRange:
        if self.low > self.high:
            raise ValueError(
                f"FloatRange low ({self.low}) must be <= high ({self.high})."
            )
        if self.log and self.low <= 0.0:
            raise ValueError(f"FloatRange low ({self.low}) must be > 0 when log=True.")
        return self


class Categorical(BaseModel):
    """Discrete categorical optimization search space."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["categorical"] = "categorical"
    choices: tuple[str | int | float | bool, ...] = Field(min_length=1)


SearchSpaceSpec = Annotated[
    IntRange | FloatRange | Categorical,
    Field(discriminator="kind"),
]


class InputFeedSpec(BaseModel):
    """Market data feed requirement declared by an indicator plugin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: InputFeedKind
    timeframe: str | None = None


class IndicatorOutputSpec(BaseModel):
    """Output series metadata declared by an indicator plugin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    dtype: OutputDType
    pane: OutputPane = "main"
    color: str | None = None
    line_style: str = "solid"
    unit: str = ""


class IndicatorParams(BaseModel):
    """Base Pydantic V2 parameter model for indicator plugins."""

    model_config = ConfigDict(frozen=True, extra="forbid")


@runtime_checkable
class IndicatorState(Protocol):
    """Per-instrument mutable state returned by ``IndicatorPlugin.create_state``."""

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]: ...

    def reset_session(self) -> None: ...

    def reset(self) -> None: ...


P = TypeVar("P", bound=BaseModel)


@runtime_checkable
class IndicatorPlugin(Protocol[P]):
    """Unified contract for built-in and custom indicator plugins."""

    name: str
    description: str
    params_model: type[P]
    input_feeds: tuple[InputFeedSpec, ...]
    upstream_slots: tuple[str, ...]

    def outputs_for(self, params: P) -> tuple[IndicatorOutputSpec, ...]: ...

    def warmup_bars(self, params: P) -> int: ...

    def create_state(self, params: P, market_tz: ZoneInfo) -> IndicatorState: ...


_INDICATOR_PLUGINS: dict[str, IndicatorPlugin[Any]] = {}
_INDICATOR_REGISTRY_LOCK = threading.RLock()
TPlugin = TypeVar("TPlugin", bound=IndicatorPlugin[Any])


def register_indicator_plugin(
    plugin: IndicatorPlugin[Any],
) -> IndicatorPlugin[Any]:
    """Register an ``IndicatorPlugin`` instance, rejecting invalid or duplicate names."""
    name = plugin.name.strip()
    if not name:
        raise ValueError("Indicator plugin name must be a non-empty string.")
    if name != plugin.name:
        raise ValueError(
            f"Indicator plugin name {plugin.name!r} must not have leading/trailing whitespace."
        )
    with _INDICATOR_REGISTRY_LOCK:
        if name in _INDICATOR_PLUGINS:
            raise ValueError(
                f"Duplicate indicator plugin name {name!r} is already registered."
            )
        _INDICATOR_PLUGINS[name] = plugin
    return plugin


@overload
def register_indicator(plugin_or_cls: type[TPlugin]) -> type[TPlugin]: ...


@overload
def register_indicator(plugin_or_cls: TPlugin) -> TPlugin: ...


def register_indicator(
    plugin_or_cls: type[TPlugin] | TPlugin,
) -> type[TPlugin] | TPlugin:
    """Decorator or helper to register an ``IndicatorPlugin`` class or instance."""
    if isinstance(plugin_or_cls, type):
        instance = plugin_or_cls()
        register_indicator_plugin(instance)
        return plugin_or_cls
    register_indicator_plugin(plugin_or_cls)
    return plugin_or_cls


def unregister_indicator_plugin(name: str) -> None:
    """Remove a registered indicator plugin by name if present."""
    with _INDICATOR_REGISTRY_LOCK:
        _INDICATOR_PLUGINS.pop(name, None)


__all__ = [
    "Categorical",
    "FloatRange",
    "IndicatorEvent",
    "IndicatorOutputSpec",
    "IndicatorParams",
    "IndicatorPlugin",
    "IndicatorState",
    "IndicatorValue",
    "InputFeedKind",
    "InputFeedSpec",
    "IntRange",
    "OutputDType",
    "OutputPane",
    "SearchSpaceSpec",
    "register_indicator",
    "register_indicator_plugin",
    "unregister_indicator_plugin",
]
