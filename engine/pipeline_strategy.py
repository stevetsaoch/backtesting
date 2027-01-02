"""Unified Nautilus Strategy evaluating signals, scoring, brackets, and EOD closes."""

from __future__ import annotations

import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, QuoteTick, TradeTick
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.trading.strategy import Strategy

from candidate.scoring import MultiFactorScorer
from engine.pipeline_actor import BacktestPipelineActor
from event.manager import EventManager
from event.schemas import (
    CandidatesRankedPayload,
    EntrySignalTriggeredPayload,
    EventType,
    ExitSignalTriggeredPayload,
)
from indicator.contract import IndicatorEvent
from indicator.runtime import IndicatorView
from order.composer import PipelineOrderComposer
from order.validator import PipelineOrderValidator
from preset.schemas import PresetSpec
from trading_signal.contract import (
    PositionContext,
    SessionContext,
    SignalBindingSpec,
    SignalContext,
    SignalRole,
    SignalState,
    StopTargetSpec,
)
from trading_signal.plugins.registry import get_signal_plugin
from watchlist.engine import WatchlistSnapshotView


class BacktestPipelineStrategyConfig(StrategyConfig, frozen=True):
    """Configuration stub for ``BacktestPipelineStrategy``."""


class BacktestPipelineStrategy(Strategy):
    """Evaluates signal plugins synchronously on each actor tick/bar update."""

    def __init__(
        self,
        *,
        config: BacktestPipelineStrategyConfig,
        preset_spec: PresetSpec,
        pipeline_actor: BacktestPipelineActor,
        event_manager: EventManager,
    ) -> None:
        super().__init__(config=config)
        self._preset_spec = preset_spec
        self._market_tz = ZoneInfo(preset_spec.market_timezone)
        self._actor = pipeline_actor
        self._event_manager = event_manager
        self._scorer = MultiFactorScorer(preset_spec.scoring)
        self._validator = PipelineOrderValidator(
            sizing_and_risk=preset_spec.sizing_and_risk,
            event_manager=event_manager,
        )
        self._composer = PipelineOrderComposer(
            sizing_and_risk=preset_spec.sizing_and_risk,
            order_factory_method_provider=self.order_factory,
            event_manager=event_manager,
        )

        self._signal_bindings: list[tuple[SignalBindingSpec, SignalRole]] = []
        for binding in preset_spec.signals:
            plugin = get_signal_plugin(binding.plugin_name)
            role = binding.role_override or plugin.role
            self._signal_bindings.append((binding, role))

        self._signal_states: dict[str, dict[str, SignalState]] = {}
        self._active_session_date: datetime.date | None = None
        self._trades_today: int = 0
        self._closed_positions: int = 0
        self._forced_closed_date: datetime.date | None = None

    @property
    def closed_position_count(self) -> int:
        return self._closed_positions

    def on_start(self) -> None:
        self._actor.register_tick_callback(self.on_pipeline_tick)

    def _ensure_signal_states(self, instrument_id: str) -> dict[str, SignalState]:
        bucket = self._signal_states.get(instrument_id)
        if bucket is None:
            bucket = {}
            for binding, _ in self._signal_bindings:
                plugin = get_signal_plugin(binding.plugin_name)
                params = plugin.params_model.model_validate(binding.params)
                bucket[binding.id] = plugin.create_state(params)
            self._signal_states[instrument_id] = bucket
        return bucket

    def _reset_session(self) -> None:
        for bucket in self._signal_states.values():
            for state in bucket.values():
                state.reset_session()
        self._trades_today = 0
        self._composer.reset()

    @staticmethod
    def _event_price(event: IndicatorEvent) -> Decimal | None:
        if isinstance(event, Bar):
            return Decimal(str(event.close.as_double()))
        if isinstance(event, TradeTick):
            return Decimal(str(event.price.as_double()))
        if isinstance(event, QuoteTick):
            mid = (event.bid_price.as_double() + event.ask_price.as_double()) / 2.0
            return Decimal(str(mid))
        return None

    def _open_position_context(self, instrument_id: str) -> PositionContext | None:
        iid = InstrumentId.from_str(instrument_id)
        positions = self.cache.positions_open(instrument_id=iid)
        if not positions:
            return None
        pos = positions[0]
        return PositionContext(
            instrument_id=instrument_id,
            side="long" if pos.is_long else "short",
            quantity=Decimal(str(pos.quantity.as_double())),
            avg_entry_price=Decimal(str(pos.avg_px_open)),
            opening_order_id=str(pos.opening_order_id),
        )

    def _close_all_open_positions(self, reason: str) -> None:
        del reason
        for pos in self.cache.positions_open():
            if pos.quantity.as_double() <= 0:
                continue
            side = OrderSide.SELL if pos.is_long else OrderSide.BUY
            ticket = self._composer.compose_close_ticket(
                instrument_id=pos.instrument_id,
                quantity=Decimal(str(pos.quantity.as_double())),
                order_side=side,
                size_precision=pos.quantity.precision,
            )
            self.submit_order(ticket.order)
            self._closed_positions += 1

    def on_pipeline_tick(
        self,
        instrument_id: str,
        event: IndicatorEvent,
        timestamp_utc: datetime.datetime,
        local_dt: datetime.datetime,
        ind_view: IndicatorView,
        wl_view: WatchlistSnapshotView,
        wl_updated: bool,
    ) -> None:
        del wl_updated
        # Session rollover: close residual positions before resetting session states.
        if (
            self._active_session_date is not None
            and local_dt.date() != self._active_session_date
        ):
            self._close_all_open_positions("session_rollover")
            self._reset_session()
        self._active_session_date = local_dt.date()

        # EOD forced close gate
        if local_dt.time() >= self._preset_spec.sizing_and_risk.forced_close_at:
            if self._forced_closed_date != local_dt.date():
                self._close_all_open_positions("forced_eod_close")
                self._forced_closed_date = local_dt.date()
            return

        states = self._ensure_signal_states(instrument_id)
        pos_ctx = self._open_position_context(instrument_id)
        ctx = SignalContext(
            event=event,
            timestamp_utc=timestamp_utc,
            local_dt=local_dt,
            instrument_id=instrument_id,
            indicators=ind_view,
            watchlist=wl_view,
            session=SessionContext(
                trading_date_local=local_dt.date(),
                market_tz=self._preset_spec.market_timezone,
            ),
            position=pos_ctx,
        )
        ts_naive = timestamp_utc.replace(tzinfo=None)

        # 1. Exit evaluation when position is open
        if pos_ctx is not None:
            for binding, role in self._signal_bindings:
                if role not in {"exit", "both"}:
                    continue
                result = states[binding.id].evaluate(ctx)
                if result.exit_triggered:
                    self._event_manager.emit(
                        event_type=EventType.EXIT_SIGNAL_TRIGGERED,
                        symbol=instrument_id,
                        timestamp_utc=ts_naive,
                        bar_timestamp_utc=ts_naive,
                        payload=ExitSignalTriggeredPayload(
                            signal_name=binding.id,
                            opening_order_id=pos_ctx.opening_order_id or "",
                        ),
                    )
                    iid = InstrumentId.from_str(instrument_id)
                    side = OrderSide.SELL if pos_ctx.side == "long" else OrderSide.BUY
                    ticket = self._composer.compose_close_ticket(
                        instrument_id=iid,
                        quantity=pos_ctx.quantity,
                        order_side=side,
                    )
                    self.submit_order(ticket.order)
                    self._closed_positions += 1
                    return
            return

        # 2. Entry evaluation strictly on active watchlist symbols (same-bar activation!)
        if instrument_id not in wl_view:
            return
        if local_dt.time() < self._preset_spec.sizing_and_risk.trading_start_at:
            return

        factor_scores: dict[str, float] = {}
        entry_triggered = False
        chosen_stop_target: StopTargetSpec | None = None
        for binding, role in self._signal_bindings:
            if role not in {"entry", "both"}:
                continue
            result = states[binding.id].evaluate(ctx)
            for fname, fval in result.factor_scores.items():
                factor_scores[f"{binding.id}.{fname}"] = fval
            if result.entry_triggered:
                entry_triggered = True
                if chosen_stop_target is None and result.stop_target is not None:
                    chosen_stop_target = result.stop_target
                self._event_manager.emit(
                    event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
                    symbol=instrument_id,
                    timestamp_utc=ts_naive,
                    bar_timestamp_utc=ts_naive,
                    payload=EntrySignalTriggeredPayload(
                        signal_name=binding.id,
                        metrics=dict(result.factor_scores),
                    ),
                )

        if not entry_triggered:
            return

        ranked = self._scorer.score({instrument_id: factor_scores})
        if ranked:
            self._event_manager.emit(
                event_type=EventType.CANDIDATES_RANKED,
                timestamp_utc=ts_naive,
                bar_timestamp_utc=ts_naive,
                payload=CandidatesRankedPayload(
                    candidate_count=len(ranked),
                    ranked_symbols=[c.instrument_id for c in ranked],
                    scores={c.instrument_id: c.composite_score for c in ranked},
                ),
            )
        if not ranked and self._preset_spec.scoring.min_composite_score is not None:
            return

        entry_price = self._event_price(event)
        if entry_price is None:
            return

        iid = InstrumentId.from_str(instrument_id)
        accounts = self.cache.accounts()
        balance = (
            Decimal(str(accounts[0].balance_total().as_double()))
            if accounts
            else self._preset_spec.sizing_and_risk.starting_balance
        )
        stop_price = chosen_stop_target.stop_price if chosen_stop_target else None
        tp_price = chosen_stop_target.take_profit_price if chosen_stop_target else None
        quantity = self._composer.calculate_quantity(
            entry_price=entry_price,
            stop_price=stop_price,
            account_balance=balance,
            remaining_capital=balance,
        )
        open_positions = self.cache.positions_open()
        open_orders = self.cache.orders_open(instrument_id=iid)
        passed, _ = self._validator.validate_entry(
            instrument_id=iid,
            timestamp_utc=timestamp_utc,
            entry_price=entry_price,
            stop_price=stop_price,
            quantity=quantity,
            open_positions_count=len(open_positions),
            trades_taken_today=self._trades_today,
            has_open_order_or_position=bool(open_orders),
        )
        if not passed:
            return

        group = self._composer.compose_entry_bracket(
            instrument_id=iid,
            quantity=quantity,
            stop_price=stop_price,
            take_profit_price=tp_price,
        )
        self.submit_order(group.parent.order)
        self.submit_order(group.child.order)
        self._trades_today += 1


__all__ = [
    "BacktestPipelineStrategy",
    "BacktestPipelineStrategyConfig",
]
