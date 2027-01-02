"""Built-in ``nautilus_trader.indicators`` wrapped as ``IndicatorPlugin``s."""

from __future__ import annotations

import datetime
import math
from collections.abc import Mapping
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.indicators import (
    AverageTrueRange,
    BollingerBands,
    ExponentialMovingAverage,
    MovingAverageConvergenceDivergence,
    MovingAverageType,
    RelativeStrengthIndex,
    SimpleMovingAverage,
    VolumeWeightedAveragePrice,
)
from nautilus_trader.model.data import Bar, QuoteTick, TradeTick
from nautilus_trader.model.enums import PriceType
from pydantic import Field, model_validator

from indicator.contract import (
    FloatRange,
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
    IntRange,
    register_indicator,
)

MaTypeName = Literal[
    "SIMPLE",
    "EXPONENTIAL",
    "WILDER",
    "WEIGHTED",
    "DOUBLE_EXPONENTIAL",
    "HULL",
    "ADAPTIVE",
    "VARIABLE_INDEX_DYNAMIC",
]
PriceTypeName = Literal["LAST", "MID", "BID", "ASK", "MARK"]

_MA_TYPE_MAP: dict[MaTypeName, MovingAverageType] = {
    "SIMPLE": MovingAverageType.SIMPLE,
    "EXPONENTIAL": MovingAverageType.EXPONENTIAL,
    "WILDER": MovingAverageType.WILDER,
    "WEIGHTED": MovingAverageType.WEIGHTED,
    "DOUBLE_EXPONENTIAL": MovingAverageType.DOUBLE_EXPONENTIAL,
    "HULL": MovingAverageType.HULL,
    "ADAPTIVE": MovingAverageType.ADAPTIVE,
    "VARIABLE_INDEX_DYNAMIC": MovingAverageType.VARIABLE_INDEX_DYNAMIC,
}

_PRICE_TYPE_MAP: dict[PriceTypeName, PriceType] = {
    "LAST": PriceType.LAST,
    "MID": PriceType.MID,
    "BID": PriceType.BID,
    "ASK": PriceType.ASK,
    "MARK": PriceType.MARK,
}

_ALL_FEEDS: tuple[InputFeedSpec, ...] = (
    InputFeedSpec(kind="bar"),
    InputFeedSpec(kind="quote_tick"),
    InputFeedSpec(kind="trade_tick"),
)
_BAR_ONLY_FEEDS: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)


class _NautilusScalarIndicator(Protocol):
    initialized: bool
    value: float

    def handle_bar(self, bar: Bar) -> None: ...
    def handle_quote_tick(self, tick: QuoteTick) -> None: ...
    def handle_trade_tick(self, tick: TradeTick) -> None: ...
    def reset(self) -> None: ...


class _NautilusBBIndicator(Protocol):
    initialized: bool
    upper: float
    middle: float
    lower: float

    def handle_bar(self, bar: Bar) -> None: ...
    def handle_quote_tick(self, tick: QuoteTick) -> None: ...
    def handle_trade_tick(self, tick: TradeTick) -> None: ...
    def reset(self) -> None: ...


def _feed_event(
    indicator: _NautilusScalarIndicator | _NautilusBBIndicator,
    event: IndicatorEvent,
) -> None:
    if isinstance(event, Bar):
        indicator.handle_bar(event)
    elif isinstance(event, QuoteTick):
        indicator.handle_quote_tick(event)
    else:
        indicator.handle_trade_tick(event)


def _require_columns(events_df: pd.DataFrame, required: tuple[str, ...]) -> None:
    missing = [col for col in required if col not in events_df.columns]
    if missing:
        raise ValueError(f"events_df missing required column(s): {missing}")


class _ScalarIndicatorState:
    def __init__(
        self,
        indicator: _NautilusScalarIndicator,
        *,
        session_scoped: bool = False,
    ) -> None:
        self._indicator = indicator
        self._session_scoped = session_scoped

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        _feed_event(self._indicator, event)
        value = float(self._indicator.value) if self._indicator.initialized else math.nan
        return {"value": value}

    def reset_session(self) -> None:
        if self._session_scoped:
            self._indicator.reset()

    def reset(self) -> None:
        self._indicator.reset()


class _BollingerBandsState:
    def __init__(self, indicator: _NautilusBBIndicator) -> None:
        self._indicator = indicator

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        _feed_event(self._indicator, event)
        if not self._indicator.initialized:
            return {"upper": math.nan, "middle": math.nan, "lower": math.nan}
        return {
            "upper": float(self._indicator.upper),
            "middle": float(self._indicator.middle),
            "lower": float(self._indicator.lower),
        }

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        self._indicator.reset()


class PeriodPriceParams(IndicatorParams):
    """Parameters for period-based moving averages."""

    period: int = Field(
        default=20,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=2, high=200, step=1).model_dump()},
    )
    price_type: PriceTypeName = "LAST"


class AtrParams(IndicatorParams):
    """Parameters for ``atr``."""

    period: int = Field(
        default=14,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=2, high=100, step=1).model_dump()},
    )
    ma_type: MaTypeName = "SIMPLE"
    use_previous: bool = True
    value_floor: float = Field(default=0.0, ge=0.0)


class RsiParams(IndicatorParams):
    """Parameters for ``rsi`` (output normalized to [0.0, 1.0] per Nautilus)."""

    period: int = Field(
        default=14,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=2, high=100, step=1).model_dump()},
    )
    ma_type: MaTypeName | None = None


class VwapParams(IndicatorParams):
    """Parameterless config for ``vwap``."""


class BollingerBandsParams(IndicatorParams):
    """Parameters for ``bollinger_bands``."""

    period: int = Field(
        default=20,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=5, high=100, step=1).model_dump()},
    )
    k: float = Field(
        default=2.0,
        gt=0.0,
        json_schema_extra={
            "search_space": FloatRange(low=0.5, high=4.0, step=0.1).model_dump()
        },
    )
    ma_type: MaTypeName = "SIMPLE"


class MacdParams(IndicatorParams):
    """Parameters for ``macd``."""

    fast_period: int = Field(
        default=12,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=2, high=50, step=1).model_dump()},
    )
    slow_period: int = Field(
        default=26,
        ge=2,
        json_schema_extra={"search_space": IntRange(low=5, high=100, step=1).model_dump()},
    )
    ma_type: MaTypeName = "EXPONENTIAL"
    price_type: PriceTypeName = "LAST"

    @model_validator(mode="after")
    def _validate_periods(self) -> MacdParams:
        if self.fast_period >= self.slow_period:
            raise ValueError(
                f"fast_period ({self.fast_period}) must be < slow_period ({self.slow_period})."
            )
        return self


@register_indicator
class SmaPlugin:
    name: str = "sma"
    description: str = "Nautilus SimpleMovingAverage indicator."
    params_model: type[PeriodPriceParams] = PeriodPriceParams
    input_feeds: tuple[InputFeedSpec, ...] = _ALL_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: PeriodPriceParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: PeriodPriceParams) -> int:
        return params.period

    def create_state(
        self, params: PeriodPriceParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        ind = SimpleMovingAverage(params.period, _PRICE_TYPE_MAP[params.price_type])
        return _ScalarIndicatorState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: PeriodPriceParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("close",))
        ind = SimpleMovingAverage(params.period, _PRICE_TYPE_MAP[params.price_type])
        values: list[float] = []
        for close in events_df["close"].to_numpy(dtype=float):
            ind.update_raw(float(close))
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


@register_indicator
class EmaPlugin:
    name: str = "ema"
    description: str = "Nautilus ExponentialMovingAverage indicator."
    params_model: type[PeriodPriceParams] = PeriodPriceParams
    input_feeds: tuple[InputFeedSpec, ...] = _ALL_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: PeriodPriceParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: PeriodPriceParams) -> int:
        return params.period

    def create_state(
        self, params: PeriodPriceParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        ind = ExponentialMovingAverage(
            params.period, _PRICE_TYPE_MAP[params.price_type]
        )
        return _ScalarIndicatorState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: PeriodPriceParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("close",))
        ind = ExponentialMovingAverage(
            params.period, _PRICE_TYPE_MAP[params.price_type]
        )
        values: list[float] = []
        for close in events_df["close"].to_numpy(dtype=float):
            ind.update_raw(float(close))
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


@register_indicator
class AtrPlugin:
    name: str = "atr"
    description: str = "Nautilus AverageTrueRange indicator."
    params_model: type[AtrParams] = AtrParams
    input_feeds: tuple[InputFeedSpec, ...] = _BAR_ONLY_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: AtrParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: AtrParams) -> int:
        return params.period

    def create_state(self, params: AtrParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        ind = AverageTrueRange(
            params.period,
            ma_type=_MA_TYPE_MAP[params.ma_type],
            use_previous=params.use_previous,
            value_floor=params.value_floor,
        )
        return _ScalarIndicatorState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: AtrParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("high", "low", "close"))
        ind = AverageTrueRange(
            params.period,
            ma_type=_MA_TYPE_MAP[params.ma_type],
            use_previous=params.use_previous,
            value_floor=params.value_floor,
        )
        values: list[float] = []
        highs = events_df["high"].to_numpy(dtype=float)
        lows = events_df["low"].to_numpy(dtype=float)
        closes = events_df["close"].to_numpy(dtype=float)
        for high, low, close in zip(highs, lows, closes, strict=True):
            ind.update_raw(float(high), float(low), float(close))
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


@register_indicator
class RsiPlugin:
    name: str = "rsi"
    description: str = "Nautilus RelativeStrengthIndex indicator (range [0.0, 1.0])."
    params_model: type[RsiParams] = RsiParams
    input_feeds: tuple[InputFeedSpec, ...] = _BAR_ONLY_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: RsiParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: RsiParams) -> int:
        return params.period

    def create_state(self, params: RsiParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        ma_type = _MA_TYPE_MAP[params.ma_type] if params.ma_type is not None else None
        ind = RelativeStrengthIndex(params.period, ma_type=ma_type)
        return _ScalarIndicatorState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: RsiParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("close",))
        ma_type = _MA_TYPE_MAP[params.ma_type] if params.ma_type is not None else None
        ind = RelativeStrengthIndex(params.period, ma_type=ma_type)
        values: list[float] = []
        for close in events_df["close"].to_numpy(dtype=float):
            ind.update_raw(float(close))
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


@register_indicator
class VwapPlugin:
    name: str = "vwap"
    description: str = "Nautilus VolumeWeightedAveragePrice indicator."
    params_model: type[VwapParams] = VwapParams
    input_feeds: tuple[InputFeedSpec, ...] = _BAR_ONLY_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: VwapParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: VwapParams) -> int:
        del params
        return 1

    def create_state(self, params: VwapParams, market_tz: ZoneInfo) -> IndicatorState:
        del params, market_tz
        return _ScalarIndicatorState(VolumeWeightedAveragePrice(), session_scoped=True)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: VwapParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, params
        _require_columns(events_df, ("high", "low", "close", "volume"))
        if "timestamp" in events_df.columns:
            ts_values = pd.to_datetime(events_df["timestamp"], utc=True)
        else:
            ts_values = pd.to_datetime(events_df.index, utc=True)
        ind = VolumeWeightedAveragePrice()
        values: list[float] = []
        highs = events_df["high"].to_numpy(dtype=float)
        lows = events_df["low"].to_numpy(dtype=float)
        closes = events_df["close"].to_numpy(dtype=float)
        volumes = events_df["volume"].to_numpy(dtype=float)
        prev_day: datetime.date | None = None
        for high, low, close, volume, ts in zip(
            highs, lows, closes, volumes, ts_values, strict=True
        ):
            ts_dt = ts.to_pydatetime()
            local_day = ts_dt.astimezone(market_tz).date()
            if prev_day is not None and local_day != prev_day:
                ind.reset()
            prev_day = local_day
            typical_price = (float(high) + float(low) + float(close)) / 3.0
            ind.update_raw(typical_price, float(volume), ts_dt)
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


@register_indicator
class BollingerBandsPlugin:
    name: str = "bollinger_bands"
    description: str = "Nautilus BollingerBands indicator (upper, middle, lower)."
    params_model: type[BollingerBandsParams] = BollingerBandsParams
    input_feeds: tuple[InputFeedSpec, ...] = _ALL_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: BollingerBandsParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (
            IndicatorOutputSpec(name="upper", dtype="float", pane="main"),
            IndicatorOutputSpec(name="middle", dtype="float", pane="main"),
            IndicatorOutputSpec(name="lower", dtype="float", pane="main"),
        )

    def warmup_bars(self, params: BollingerBandsParams) -> int:
        return params.period

    def create_state(
        self, params: BollingerBandsParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        ind = BollingerBands(
            params.period, params.k, ma_type=_MA_TYPE_MAP[params.ma_type]
        )
        return _BollingerBandsState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: BollingerBandsParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("high", "low", "close"))
        ind = BollingerBands(
            params.period, params.k, ma_type=_MA_TYPE_MAP[params.ma_type]
        )
        uppers: list[float] = []
        middles: list[float] = []
        lowers: list[float] = []
        highs = events_df["high"].to_numpy(dtype=float)
        lows = events_df["low"].to_numpy(dtype=float)
        closes = events_df["close"].to_numpy(dtype=float)
        for high, low, close in zip(highs, lows, closes, strict=True):
            ind.update_raw(float(high), float(low), float(close))
            if ind.initialized:
                uppers.append(float(ind.upper))
                middles.append(float(ind.middle))
                lowers.append(float(ind.lower))
            else:
                uppers.append(math.nan)
                middles.append(math.nan)
                lowers.append(math.nan)
        return pd.DataFrame(
            {"upper": uppers, "middle": middles, "lower": lowers},
            index=events_df.index,
        )


@register_indicator
class MacdPlugin:
    name: str = "macd"
    description: str = "Nautilus MovingAverageConvergenceDivergence indicator."
    params_model: type[MacdParams] = MacdParams
    input_feeds: tuple[InputFeedSpec, ...] = _ALL_FEEDS
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: MacdParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: MacdParams) -> int:
        return params.slow_period

    def create_state(self, params: MacdParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        ind = MovingAverageConvergenceDivergence(
            params.fast_period,
            params.slow_period,
            ma_type=_MA_TYPE_MAP[params.ma_type],
            price_type=_PRICE_TYPE_MAP[params.price_type],
        )
        return _ScalarIndicatorState(ind)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: MacdParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del upstream_df, market_tz
        _require_columns(events_df, ("close",))
        ind = MovingAverageConvergenceDivergence(
            params.fast_period,
            params.slow_period,
            ma_type=_MA_TYPE_MAP[params.ma_type],
            price_type=_PRICE_TYPE_MAP[params.price_type],
        )
        values: list[float] = []
        for close in events_df["close"].to_numpy(dtype=float):
            ind.update_raw(float(close))
            values.append(float(ind.value) if ind.initialized else math.nan)
        return pd.DataFrame({"value": values}, index=events_df.index)


__all__ = [
    "AtrParams",
    "AtrPlugin",
    "BollingerBandsParams",
    "BollingerBandsPlugin",
    "EmaPlugin",
    "MacdParams",
    "MacdPlugin",
    "PeriodPriceParams",
    "RsiParams",
    "RsiPlugin",
    "SmaPlugin",
    "VwapParams",
    "VwapPlugin",
]
