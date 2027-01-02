"""Core reference intraday signal plugins."""

from __future__ import annotations

import datetime
from decimal import Decimal

from nautilus_trader.model.data import Bar
from pydantic import BaseModel, ConfigDict, Field

from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
    StopTargetSpec,
    register_signal,
)


def _to_decimal(value: float) -> Decimal:
    return Decimal(str(round(value, 6)))


def _lookup_float(ctx: SignalContext, key: str) -> float | None:
    wl_val = ctx.watchlist.get_float(ctx.instrument_id, key)
    if wl_val is not None:
        return wl_val
    return ctx.indicators.get_float(key)


class OrbBreakoutParams(BaseModel):
    """Parameters for ``orb_breakout_entry``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_high_key: str = "session_high"
    session_low_key: str = "session_low"
    min_clv: float = Field(default=0.0, ge=-1.0, le=1.0)
    risk_reward: float = Field(default=2.0, gt=0.0)
    trailing_offset_pct: float | None = Field(default=None, gt=0.0)


class _OrbBreakoutState:
    def __init__(self, params: OrbBreakoutParams) -> None:
        self._params = params

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        if not isinstance(ctx.event, Bar) or ctx.instrument_id not in ctx.watchlist:
            return SignalEvaluationResult()
        session_high = _lookup_float(ctx, self._params.session_high_key)
        if session_high is None:
            return SignalEvaluationResult()

        high = ctx.event.high.as_double()
        low = ctx.event.low.as_double()
        close = ctx.event.close.as_double()
        clv = 0.0 if high == low else ((close - low) - (high - close)) / (high - low)
        triggered = close > session_high and clv >= self._params.min_clv
        if not triggered:
            return SignalEvaluationResult(factor_scores={"clv": clv})

        session_low = _lookup_float(ctx, self._params.session_low_key)
        stop_float = session_low if session_low is not None and session_low < close else low
        risk = max(close - stop_float, 0.01)
        stop_target = StopTargetSpec(
            stop_price=_to_decimal(stop_float),
            take_profit_price=_to_decimal(close + risk * self._params.risk_reward),
            trailing_offset=(
                _to_decimal(close * self._params.trailing_offset_pct)
                if self._params.trailing_offset_pct is not None
                else None
            ),
        )
        return SignalEvaluationResult(
            entry_triggered=True,
            factor_scores={"clv": clv},
            stop_target=stop_target,
        )

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return


@register_signal
class OrbBreakoutEntryPlugin:
    name: str = "orb_breakout_entry"
    description: str = "Triggers when bar close breaks above watchlist session_high with CLV score."
    role: SignalRole = "entry"
    params_model: type[OrbBreakoutParams] = OrbBreakoutParams
    required_indicators: tuple[str, ...] = ("session_high", "session_low")
    factor_names: tuple[str, ...] = ("clv",)

    def create_state(self, params: OrbBreakoutParams) -> SignalState:
        return _OrbBreakoutState(params)


class TwoBarMomentumParams(BaseModel):
    """Parameters for ``two_bar_momentum_entry``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_spread: float = 0.0


class _TwoBarMomentumState:
    def __init__(self, params: TwoBarMomentumParams) -> None:
        self._params = params
        self._prev_close: float | None = None

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        if not isinstance(ctx.event, Bar):
            return SignalEvaluationResult()
        close = ctx.event.close.as_double()
        prev_close = self._prev_close
        self._prev_close = close
        if prev_close is None or ctx.instrument_id not in ctx.watchlist:
            return SignalEvaluationResult()
        spread = close - prev_close
        return SignalEvaluationResult(
            entry_triggered=spread > self._params.min_spread,
            factor_scores={"momentum_spread": spread},
        )

    def reset_session(self) -> None:
        self._prev_close = None

    def reset(self) -> None:
        self._prev_close = None


@register_signal
class TwoBarMomentumEntryPlugin:
    name: str = "two_bar_momentum_entry"
    description: str = "Triggers when consecutive bar close-to-close spread exceeds min_spread."
    role: SignalRole = "entry"
    params_model: type[TwoBarMomentumParams] = TwoBarMomentumParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ("momentum_spread",)

    def create_state(self, params: TwoBarMomentumParams) -> SignalState:
        return _TwoBarMomentumState(params)


class StalledHighExitParams(BaseModel):
    """Parameters for exit-only ``stalled_high_exit`` (zero ranking boilerplate)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stall_minutes: int = Field(default=60, ge=1)


class _StalledHighExitState:
    def __init__(self, params: StalledHighExitParams) -> None:
        self._stall_delta = datetime.timedelta(minutes=params.stall_minutes)
        self._highest: float | None = None
        self._highest_at: datetime.datetime | None = None

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        if not isinstance(ctx.event, Bar):
            return SignalEvaluationResult()
        high = ctx.event.high.as_double()
        if self._highest is None or high > self._highest:
            self._highest = high
            self._highest_at = ctx.timestamp_utc
        if ctx.position is None or self._highest_at is None:
            return SignalEvaluationResult()
        stalled = (ctx.timestamp_utc - self._highest_at) >= self._stall_delta
        if not stalled:
            return SignalEvaluationResult()
        return SignalEvaluationResult(
            exit_triggered=True,
            stop_target=StopTargetSpec(exit_reason="stalled_high"),
        )

    def reset_session(self) -> None:
        self._highest = None
        self._highest_at = None

    def reset(self) -> None:
        self._highest = None
        self._highest_at = None


@register_signal
class StalledHighExitPlugin:
    name: str = "stalled_high_exit"
    description: str = "Exit-only plugin firing when no new session high prints for stall_minutes."
    role: SignalRole = "exit"
    params_model: type[StalledHighExitParams] = StalledHighExitParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ()

    def create_state(self, params: StalledHighExitParams) -> SignalState:
        return _StalledHighExitState(params)


__all__ = [
    "OrbBreakoutEntryPlugin",
    "OrbBreakoutParams",
    "StalledHighExitPlugin",
    "StalledHighExitParams",
    "TwoBarMomentumEntryPlugin",
    "TwoBarMomentumParams",
]
