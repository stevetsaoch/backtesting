"""Template for custom indicator plugins.

Files starting with ``_`` are skipped by ``discover_indicator_plugins()``.
Copy this file without the leading underscore (e.g. ``my_indicator.py``) and
decorate your plugin class with ``@register_indicator`` to auto-register it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar
from pydantic import Field

from indicator.contract import (
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
    IntRange,
)


class ExampleParams(IndicatorParams):
    """Example typed parameter schema with optimization search-space metadata."""

    period: int = Field(
        default=14,
        ge=1,
        description="Lookback period in bars.",
        json_schema_extra={"search_space": IntRange(low=5, high=50, step=1).model_dump()},
    )


class _ExampleState:
    def __init__(self, params: ExampleParams) -> None:
        self._period = params.period
        self._last_close: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if not isinstance(event, Bar):
            return {"value": self._last_close}
        self._last_close = event.close.as_double()
        return {"value": self._last_close}

    def reset_session(self) -> None:
        self._last_close = math.nan

    def reset(self) -> None:
        self._last_close = math.nan


# @register_indicator  # Uncomment in your real plugin file.
class ExampleIndicatorPlugin:
    name: str = "example_indicator"
    description: str = "Minimal template indicator echoing the latest bar close."
    params_model: type[ExampleParams] = ExampleParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: ExampleParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: ExampleParams) -> int:
        return params.period

    def create_state(self, params: ExampleParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        return _ExampleState(params)
