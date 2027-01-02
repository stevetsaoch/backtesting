"""Unified Nautilus Actor driving ``IndicatorRuntimeHub`` and ``WatchlistEngine``."""

from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from nautilus_trader.common.actor import Actor
from nautilus_trader.config import ActorConfig
from nautilus_trader.core.datetime import unix_nanos_to_dt
from nautilus_trader.model.data import Bar, BarType, QuoteTick, TradeTick
from nautilus_trader.model.identifiers import InstrumentId

from event.manager import EventManager
from indicator.contract import IndicatorEvent, IndicatorValue
from indicator.runtime import IndicatorRuntimeHub, IndicatorView
from preset.schemas import PresetSpec
from watchlist.engine import WatchlistEngine, WatchlistSnapshotView

PipelineTickCallback = Callable[
    [
        str,
        IndicatorEvent,
        datetime.datetime,
        datetime.datetime,
        IndicatorView,
        WatchlistSnapshotView,
        bool,
    ],
    None,
]


class BacktestPipelineActorConfig(ActorConfig, frozen=True):
    """Configuration stub for ``BacktestPipelineActor``."""


class BacktestPipelineActor(Actor):
    """Drives ``IndicatorRuntimeHub`` -> synchronous ``WatchlistEngine`` on Bars/Ticks."""

    def __init__(
        self,
        *,
        config: BacktestPipelineActorConfig,
        preset_spec: PresetSpec,
        event_manager: EventManager | None = None,
        bar_types: Sequence[BarType] = (),
        tick_instrument_ids: Sequence[InstrumentId] = (),
        subscribe_quotes: bool = False,
        subscribe_trades: bool = False,
    ) -> None:
        super().__init__(config=config)
        self._preset_spec = preset_spec
        self._market_tz = ZoneInfo(preset_spec.market_timezone)
        self._hub = IndicatorRuntimeHub(
            preset_spec.indicators,
            market_tz=self._market_tz,
        )
        self._watchlist_engine = WatchlistEngine(
            preset_spec.watchlist,
            market_tz=self._market_tz,
            event_manager=event_manager,
        )
        self._bar_types: tuple[BarType, ...] = tuple(bar_types)
        self._tick_instrument_ids: tuple[InstrumentId, ...] = tuple(tick_instrument_ids)
        self._subscribe_quotes = subscribe_quotes
        self._subscribe_trades = subscribe_trades
        self._latest_snapshots: dict[str, dict[str, IndicatorValue]] = {}
        self._active_session_date: datetime.date | None = None
        self._callbacks: list[PipelineTickCallback] = []

    def register_tick_callback(self, callback: PipelineTickCallback) -> None:
        self._callbacks.append(callback)

    @property
    def indicators(self) -> IndicatorRuntimeHub:
        return self._hub

    @property
    def watchlist_view(self) -> WatchlistSnapshotView:
        return self._watchlist_engine.view

    @property
    def latest_snapshots(self) -> Mapping[str, Mapping[str, IndicatorValue]]:
        return self._latest_snapshots

    def indicators_view(self, instrument_id: str) -> IndicatorView:
        return self._hub.view(instrument_id)

    def on_start(self) -> None:
        for bt in self._bar_types:
            self.subscribe_bars(bt)
        for iid in self._tick_instrument_ids:
            if self._subscribe_quotes:
                self.subscribe_quote_ticks(iid)
            if self._subscribe_trades:
                self.subscribe_trade_ticks(iid)

    def on_bar(self, bar: Bar) -> None:
        timeframe = f"{bar.bar_type.spec.step}-{bar.bar_type.spec.aggregation}"
        self._process_event(
            instrument_id=str(bar.bar_type.instrument_id),
            event=bar,
            ts_event_ns=bar.ts_event,
            bar_timeframe=timeframe,
        )

    def on_quote_tick(self, tick: QuoteTick) -> None:
        self._process_event(
            instrument_id=str(tick.instrument_id),
            event=tick,
            ts_event_ns=tick.ts_event,
            bar_timeframe=None,
        )

    def on_trade_tick(self, tick: TradeTick) -> None:
        self._process_event(
            instrument_id=str(tick.instrument_id),
            event=tick,
            ts_event_ns=tick.ts_event,
            bar_timeframe=None,
        )

    def _process_event(
        self,
        *,
        instrument_id: str,
        event: IndicatorEvent,
        ts_event_ns: int,
        bar_timeframe: str | None,
    ) -> None:
        ts_utc = unix_nanos_to_dt(ts_event_ns)
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.replace(tzinfo=datetime.timezone.utc)
        local_dt = ts_utc.astimezone(self._market_tz)

        if (
            self._active_session_date is not None
            and local_dt.date() != self._active_session_date
        ):
            self._hub.reset_session()
            self._watchlist_engine.reset_session()
            self._latest_snapshots.clear()
        self._active_session_date = local_dt.date()

        ind_view = self._hub.on_event(
            instrument_id,
            event,
            feed_tag=bar_timeframe,
        )
        self._latest_snapshots[instrument_id] = ind_view.as_dict()
        wl_updated, wl_view = self._watchlist_engine.maybe_update(
            ts_utc,
            self._latest_snapshots,
            bar_timeframe=bar_timeframe,
        )
        for callback in self._callbacks:
            callback(
                instrument_id,
                event,
                ts_utc,
                local_dt,
                ind_view,
                wl_view,
                wl_updated,
            )


__all__ = [
    "BacktestPipelineActor",
    "BacktestPipelineActorConfig",
    "PipelineTickCallback",
]
