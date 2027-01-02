"""Migrated intraday session indicator plugins using ``IndicatorPlugin``.

All plugins emit ``math.nan`` (numeric) or ``None`` (timestamp) prior to
warm-up, never ``±inf``, and convert timestamps with the active ``ZoneInfo``.
"""

from __future__ import annotations

import datetime
import math
from collections import deque
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from nautilus_trader.core.datetime import unix_nanos_to_dt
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
    register_indicator,
)


def _finite_float(value: IndicatorValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _bar_local_time(bar: Bar, market_tz: ZoneInfo) -> datetime.time:
    return unix_nanos_to_dt(bar.ts_event).astimezone(market_tz).time()


class IntradayEmptyParams(IndicatorParams):
    """Parameterless intraday indicator config."""


class IntradayAtrParams(IndicatorParams):
    """Parameters for ``intraday_atr``."""

    period: int = Field(
        default=14,
        ge=1,
        description="Rolling window of true-range samples.",
        json_schema_extra={
            "search_space": IntRange(low=5, high=50, step=1).model_dump()
        },
    )


class _SessionOpenState:
    def __init__(self) -> None:
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar) and math.isnan(self._value):
            self._value = event.open.as_double()
        return {"value": self._value}

    def reset_session(self) -> None:
        self._value = math.nan

    def reset(self) -> None:
        self._value = math.nan


@register_indicator
class SessionOpenPlugin:
    name: str = "session_open"
    description: str = "First bar open price of the current market-local session."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params, market_tz
        return _SessionOpenState()


class _SessionHighState:
    def __init__(self) -> None:
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            high = event.high.as_double()
            if math.isnan(self._value) or high > self._value:
                self._value = high
        return {"value": self._value}

    def reset_session(self) -> None:
        self._value = math.nan

    def reset(self) -> None:
        self._value = math.nan


@register_indicator
class SessionHighPlugin:
    name: str = "session_high"
    description: str = "Running session high price."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params, market_tz
        return _SessionHighState()


class _SessionLowState:
    def __init__(self) -> None:
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            low = event.low.as_double()
            if math.isnan(self._value) or low < self._value:
                self._value = low
        return {"value": self._value}

    def reset_session(self) -> None:
        self._value = math.nan

    def reset(self) -> None:
        self._value = math.nan


@register_indicator
class SessionLowPlugin:
    name: str = "session_low"
    description: str = "Running session low price."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params, market_tz
        return _SessionLowState()


class _SessionExtremeTimeState:
    def __init__(self, slot_name: str, market_tz: ZoneInfo) -> None:
        self._slot_name = slot_name
        self._market_tz = market_tz
        self._last_extreme: float | None = None
        self._value: datetime.time | None = None

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        if isinstance(event, Bar):
            current = _finite_float(upstream.get(self._slot_name))
            if current is not None and current != self._last_extreme:
                self._value = _bar_local_time(event, self._market_tz)
                self._last_extreme = current
        return {"value": self._value}

    def reset_session(self) -> None:
        self._last_extreme = None
        self._value = None

    def reset(self) -> None:
        self._last_extreme = None
        self._value = None


@register_indicator
class SessionHighTimePlugin:
    name: str = "session_high_time"
    description: str = "Market-local time when the session high was last updated."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("session_high",)

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="timestamp", pane="sub"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params
        return _SessionExtremeTimeState("session_high", market_tz)


@register_indicator
class SessionLowTimePlugin:
    name: str = "session_low_time"
    description: str = "Market-local time when the session low was last updated."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("session_low",)

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="timestamp", pane="sub"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params
        return _SessionExtremeTimeState("session_low", market_tz)


class _SessionDollarVolumeState:
    def __init__(self) -> None:
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            avg_price = (
                event.open.as_double()
                + event.high.as_double()
                + event.low.as_double()
                + event.close.as_double()
            ) / 4.0
            delta = avg_price * event.volume.as_double()
            self._value = delta if math.isnan(self._value) else self._value + delta
        return {"value": self._value}

    def reset_session(self) -> None:
        self._value = math.nan

    def reset(self) -> None:
        self._value = math.nan


@register_indicator
class SessionDollarVolumePlugin:
    name: str = "session_dollar_volume"
    description: str = "Cumulative session dollar volume using OHLC/4 price."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (
            IndicatorOutputSpec(
                name="value", dtype="float", pane="sub", unit="USD"
            ),
        )

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params, market_tz
        return _SessionDollarVolumeState()


class _SessionAmplitudeState:
    def __init__(self) -> None:
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        if isinstance(event, Bar):
            high = _finite_float(upstream.get("session_high"))
            low = _finite_float(upstream.get("session_low"))
            open_px = _finite_float(upstream.get("session_open"))
            if (
                high is not None
                and low is not None
                and open_px is not None
                and open_px > 0.0
            ):
                self._value = (high - low) / open_px
            else:
                self._value = math.nan
        return {"value": self._value}

    def reset_session(self) -> None:
        self._value = math.nan

    def reset(self) -> None:
        self._value = math.nan


@register_indicator
class SessionAmplitudePlugin:
    name: str = "session_amplitude"
    description: str = "Relative intraday range: (session_high - session_low) / session_open."
    params_model: type[IntradayEmptyParams] = IntradayEmptyParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("session_high", "session_low", "session_open")

    def outputs_for(
        self, params: IntradayEmptyParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: IntradayEmptyParams) -> int:
        del params
        return 1

    def create_state(
        self, params: IntradayEmptyParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del params, market_tz
        return _SessionAmplitudeState()


class _IntradayAtrState:
    def __init__(self, period: int) -> None:
        self._period = period
        self._prev_close: float | None = None
        self._tr_window: deque[float] = deque(maxlen=period)
        self._value: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            high = event.high.as_double()
            low = event.low.as_double()
            close = event.close.as_double()
            if self._prev_close is not None:
                tr = max(
                    high - low,
                    abs(high - self._prev_close),
                    abs(low - self._prev_close),
                )
                self._tr_window.append(tr)
                if len(self._tr_window) >= self._period:
                    self._value = sum(self._tr_window) / len(self._tr_window)
            self._prev_close = close
        return {"value": self._value}

    def reset_session(self) -> None:
        self._prev_close = None
        self._tr_window.clear()
        self._value = math.nan

    def reset(self) -> None:
        self._prev_close = None
        self._tr_window.clear()
        self._value = math.nan


@register_indicator
class IntradayAtrPlugin:
    name: str = "intraday_atr"
    description: str = "Rolling mean true range within the current session."
    params_model: type[IntradayAtrParams] = IntradayAtrParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: IntradayAtrParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: IntradayAtrParams) -> int:
        return params.period + 1

    def create_state(
        self, params: IntradayAtrParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        return _IntradayAtrState(params.period)
