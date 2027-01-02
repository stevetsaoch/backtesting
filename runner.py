from __future__ import annotations

from collections.abc import Callable, Iterable
import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import pandas as pd
from loguru import logger
from nautilus_trader.analysis import create_tearsheet
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import (
    BacktestEngineConfig,
    DataEngineConfig,
    LoggingConfig,
)
from nautilus_trader.model import Bar, ClientOrderId, Money
from nautilus_trader.model.instruments import Instrument
from pydantic import BaseModel, ConfigDict, Field

from actor.base import BaseCustomActor, BaseCustomActorConfig
from actor.registry import ACTOR_CONFIG_REGISTRY, ACTOR_REGISTRY
from event.manager import EventManager
from event.schemas import (
    EventRecordLevel,
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
)
from event.store import EventStore, ParquetEventStore
from market_data.provider.calendar import TradingCalendarService
from mission.manager import MissionManager
from mission.plan import MissionExecutionPlan
from mission.schemas import MissionOutbound
from order.order import OrderTicket
from schemas import VenueConfig
from strategy.base import BaseCustomStrategy, BaseCustomStrategyConfig
from strategy.registry import STRATEGY_CONFIG_REGISTRY, STRATEGY_REGISTRY
from trading_rule.schemas import TradingRule
from watchlist.interfaces import WatchlistManagerProvider


class SharedInfo(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    trading_rule: TradingRule
    order_ticket_book: dict[ClientOrderId, OrderTicket] = Field(default_factory=dict)


class BacktestingRunner:
    MISSION_REPORT_PATH = "reports"

    def __init__(
        self,
        *,
        run_id: UUID,
        output_dir: Path,
        mission_manager: MissionManager,
        # engine
        trader_id: str,
        log_level: Literal["INFO", "DEBUG"],
        time_bars_timestamp_on_close: bool,
        time_bars_build_with_no_updates: bool,
        time_bars_skip_first_non_full_bar: bool,
        # actor & strategy (optional CLI overrides; defaults to MissionOutbound preset values)
        actor_name: str | None = None,
        strategy_name: str | None = None,
        # calendar
        calendar_service: TradingCalendarService | None = None,
        # events
        event_store: EventStore | None = None,
        event_record_level: EventRecordLevel = EventRecordLevel.STANDARD,
        require_oos: bool = False,
    ) -> None:
        self._run_id = run_id
        self._output_dir = output_dir
        self._mission_manager = mission_manager
        self._calendar_service = calendar_service
        self._event_store: EventStore = (
            event_store if event_store is not None else ParquetEventStore(output_dir)
        )
        self._event_record_level: EventRecordLevel = event_record_level
        self._require_oos = require_oos

        # engine
        self._trader_id = trader_id
        self._log_level: Literal["INFO", "DEBUG"] = log_level
        self._time_bars_timestamp_on_close = time_bars_timestamp_on_close
        self._time_bars_build_with_no_updates = time_bars_build_with_no_updates
        self._time_bars_skip_first_non_full_bar = time_bars_skip_first_non_full_bar

        # actor & strategy
        self._actor_name: str | None = actor_name
        self._strategy_name: str | None = strategy_name
        self._actor: BaseCustomActor | None = None
        self._strategy: BaseCustomStrategy | None = None

        # shared state across cycles
        self._mission_name_shared_info_pair: dict[str, SharedInfo] = {}
        self._current_mission: str | None = None

    def cycle_run(self) -> None:
        """Run all pending IS missions for ``self._run_id``."""
        self._run_missions(
            self._mission_manager.iter_pending_mission_configs(self._run_id),
            max_rounds=None,
        )

    def debug_cycle_run(self, symbol_size: int, rounds: int) -> None:
        """Run up to ``rounds`` pending IS missions using a capped ``symbol_size``."""
        self._run_missions(
            self._mission_manager.iter_pending_mission_configs(
                self._run_id, symbol_size=symbol_size
            ),
            max_rounds=rounds,
        )

    def oos_run(self, *, symbol_size: int | None = None) -> None:
        """Run all pending materialized OOS missions for ``self._run_id``."""
        self._run_missions(
            self._mission_manager.iter_pending_oos_mission_configs(
                self._run_id, symbol_size=symbol_size
            ),
            max_rounds=None,
            finalize_run=False,
        )

    def _run_missions(
        self,
        mission_configs: Iterable[MissionOutbound],
        *,
        max_rounds: int | None,
        finalize_run: bool = True,
    ) -> None:
        if max_rounds is not None and max_rounds <= 0:
            return

        executed_rounds = 0
        for mission_config in mission_configs:

            existing_info = self._mission_name_shared_info_pair.get(mission_config.name)
            if existing_info is None:
                order_ticket_book: dict[ClientOrderId, OrderTicket] = {}
                trading_rule = mission_config.trading_rule
                venue = mission_config.venue
                prior_balance = self._mission_manager.get_last_completed_balance(
                    self._run_id, mission_config.name
                )
                if prior_balance is not None:
                    trading_rule.portfolio_info.balance = prior_balance
                    venue.starting_balances = [
                        Money(prior_balance, trading_rule.portfolio_info.currency)
                    ]
                self._mission_name_shared_info_pair[mission_config.name] = SharedInfo(
                    trading_rule=trading_rule,
                    order_ticket_book=order_ticket_book,
                )
                self._current_mission = mission_config.mission
            else:
                order_ticket_book = existing_info.order_ticket_book
                trading_rule = existing_info.trading_rule
                venue = mission_config.venue
                if self._current_mission != mission_config.mission:
                    venue.starting_balances = [
                        Money(
                            trading_rule.portfolio_info.balance,
                            trading_rule.portfolio_info.currency,
                        )
                    ]
                    self._current_mission = mission_config.mission

            engine = self._build_engine()
            event_manager = EventManager(
                run_id=str(self._run_id),
                mission_id=mission_config.mission,
                store=self._event_store,
                record_level=self._event_record_level,
            )
            try:
                instruments = mission_config.catalog.instruments or []
                symbol_ids = [str(ins.id) for ins in instruments]
                universe_ref: str | None = None
                if symbol_ids:
                    universe_ref = event_manager.save_reference(
                        "universe", pd.DataFrame({"symbol": symbol_ids})
                    )
                bar_type_strs = [
                    str(bt)
                    for bts in (mission_config.catalog.bar_types or {}).values()
                    for bt in bts
                ]
                starting_balance = Decimal(str(trading_rule.portfolio_info.balance))
                event_manager.emit(
                    event_type=EventType.MISSION_STARTED,
                    timestamp_utc=mission_config.catalog.data_start_datetime,
                    reference_file=universe_ref,
                    payload=MissionStartedPayload(
                        preset_name=mission_config.name,
                        preset_params={},
                        universe_size=len(symbol_ids),
                        bar_types=bar_type_strs[:200],
                        start_datetime_utc=mission_config.catalog.data_start_datetime,
                        end_datetime_utc=mission_config.catalog.data_end_datetime,
                        starting_balance=starting_balance,
                        currency=str(trading_rule.portfolio_info.currency),
                        record_level=self._event_record_level,
                    ),
                )

                self._actor = self._init_actor(
                    event_manager=event_manager,
                    mission_config=mission_config,
                )
                self._strategy = self._init_strategy(
                    event_manager=event_manager,
                    mission_config=mission_config,
                    watchlist_manager_provider=self._actor,
                    trading_rule=trading_rule,
                    order_ticket_book=order_ticket_book,
                )
                self._add_venue(engine=engine, venue_config=venue)
                self._add_instrument(engine=engine, instruments=instruments)
                self._add_data(engine=engine, bars=mission_config.catalog.bars or [])
                engine.add_actor(self._actor)
                engine.add_strategy(self._strategy)

                self._mission_manager.mark_running(self._run_id, mission_config.mission)
                engine.run()
                ending_balance = Decimal(str(trading_rule.portfolio_info.balance))
                total_trades = self._resolve_total_trades(self._strategy)
                ended_ts = (
                    mission_config.catalog.data_end_datetime
                    or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
                )
                event_manager.emit(
                    event_type=EventType.MISSION_ENDED,
                    timestamp_utc=ended_ts,
                    payload=MissionEndedPayload(
                        status="completed",
                        ending_balance=ending_balance,
                        total_trades=total_trades,
                    ),
                )
                event_manager.save_and_reset()
                self._save_report(
                    engine=engine,
                    output_dir=self._output_dir,
                    mission=mission_config.mission,
                )
                self._mission_manager.mark_completed(
                    self._run_id,
                    mission_config.mission,
                    ending_balance=trading_rule.portfolio_info.balance,
                )
            except BaseException as exc:
                ended_ts = (
                    mission_config.catalog.data_end_datetime
                    or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
                )
                total_trades = self._resolve_total_trades(self._strategy)
                if isinstance(exc, KeyboardInterrupt):
                    try:
                        event_manager.emit(
                            event_type=EventType.MISSION_ENDED,
                            timestamp_utc=ended_ts,
                            payload=MissionEndedPayload(
                                status="interrupted",
                                ending_balance=Decimal(
                                    str(trading_rule.portfolio_info.balance)
                                ),
                                total_trades=total_trades,
                                error="KeyboardInterrupt",
                            ),
                        )
                        event_manager.save_and_reset()
                    except Exception:
                        logger.exception(
                            "Failed to flush events for interrupted mission {} in run {}",
                            mission_config.mission,
                            self._run_id,
                        )
                    self._mission_manager.mark_pending(
                        self._run_id, mission_config.mission
                    )
                    logger.warning(
                        "Mission {} interrupted in run {}; reset to pending.",
                        mission_config.mission,
                        self._run_id,
                    )
                else:
                    try:
                        event_manager.emit(
                            event_type=EventType.MISSION_ENDED,
                            timestamp_utc=ended_ts,
                            payload=MissionEndedPayload(
                                status="failed",
                                ending_balance=Decimal(
                                    str(trading_rule.portfolio_info.balance)
                                ),
                                total_trades=total_trades,
                                error=str(exc),
                            ),
                        )
                        event_manager.save_and_reset()
                    except Exception:
                        logger.exception(
                            "Failed to flush events for failed mission {} in run {}",
                            mission_config.mission,
                            self._run_id,
                        )
                    self._mission_manager.mark_failed(
                        self._run_id, mission_config.mission, str(exc)
                    )
                    logger.exception(
                        "Mission {} failed in run {}",
                        mission_config.mission,
                        self._run_id,
                    )
                raise
            finally:
                engine.dispose()

            executed_rounds += 1
            if max_rounds is not None and executed_rounds >= max_rounds:
                break

        if finalize_run:
            self._mission_manager.finalize_run_if_done(
                self._run_id, require_oos=self._require_oos
            )

    def _build_engine(self) -> BacktestEngine:
        return BacktestEngine(
            config=BacktestEngineConfig(
                trader_id=self._trader_id,
                logging=LoggingConfig(log_level=self._log_level),
                data_engine=DataEngineConfig(
                    time_bars_timestamp_on_close=self._time_bars_timestamp_on_close,
                    time_bars_build_with_no_updates=self._time_bars_build_with_no_updates,
                    time_bars_skip_first_non_full_bar=self._time_bars_skip_first_non_full_bar,
                ),
            )
        )

    def _add_venue(
        self, engine: BacktestEngine, venue_config: VenueConfig | None
    ) -> None:
        if venue_config is None:
            return
        engine.add_venue(**venue_config.model_dump())

    def _add_instrument(
        self, engine: BacktestEngine, instruments: list[Instrument]
    ) -> None:
        for ins in instruments:
            engine.add_instrument(ins)

    def _add_data(self, engine: BacktestEngine, bars: list[Bar]) -> None:
        engine.add_data(bars)

    def _init_actor(
        self, event_manager: EventManager, mission_config: MissionOutbound
    ) -> BaseCustomActor:
        if mission_config.catalog.bar_types is None:
            raise ValueError(
                f"Mission '{mission_config.mission}' has no catalog bar_types."
            )
        resolved_actor_name = self._actor_name or mission_config.actor_name
        actor_config: BaseCustomActorConfig = ACTOR_CONFIG_REGISTRY[
            resolved_actor_name
        ]()
        actor: BaseCustomActor = ACTOR_REGISTRY[resolved_actor_name](
            config=actor_config,
            event_manager=event_manager,
            warmup_data_start_datetime=mission_config.catalog.warmup_data_start_datetime,
            data_start_datetime=mission_config.catalog.data_start_datetime,
            bar_types=mission_config.catalog.bar_types,
            indicator_meta_set=mission_config.indicator_metas,
            snapshot_time=mission_config.backtesting_config.snapshot_time,
            watchlist_manager_name=mission_config.managers.watchlist_manager,
            daily_reset_at=mission_config.trading_rule.session_rule.daily_reset_at,
        )
        return actor

    def _init_strategy(
        self,
        event_manager: EventManager,
        mission_config: MissionOutbound,
        watchlist_manager_provider: WatchlistManagerProvider,
        trading_rule: TradingRule | None,
        order_ticket_book: dict[ClientOrderId, OrderTicket],
    ) -> BaseCustomStrategy:
        if mission_config.catalog.bar_types is None:
            raise ValueError(
                f"Mission '{mission_config.mission}' has no catalog bar_types."
            )
        resolved_strategy_name = self._strategy_name or mission_config.strategy_name
        strategy_config: BaseCustomStrategyConfig = STRATEGY_CONFIG_REGISTRY[
            resolved_strategy_name
        ]()
        strategy: BaseCustomStrategy = STRATEGY_REGISTRY[resolved_strategy_name](
            name=mission_config.name,
            config=strategy_config,
            order_ticket_book=order_ticket_book,
            watchlist_manager_provider=watchlist_manager_provider,
            event_manager=event_manager,
            trading_rule=(
                mission_config.trading_rule if trading_rule is None else trading_rule
            ),
            warmup_data_start_datetime=mission_config.catalog.warmup_data_start_datetime,
            data_start_datetime=mission_config.catalog.data_start_datetime,
            bar_types=mission_config.catalog.bar_types,
            signal_manager_name=mission_config.managers.signal_manager,
            signal_meta_set=mission_config.trading_signal_metas,
            candidate_manager_name=mission_config.managers.candidate_manager,
            ranking_method=mission_config.candidate_ranking_config.ranking_method,
            signal_aggregation_method=mission_config.candidate_ranking_config.signal_aggregation_method,
            trading_rule_manager_name=mission_config.managers.trading_rule_manager,
            order_validator_name=mission_config.managers.order_validator,
            order_composer_name=mission_config.managers.order_composer,
            position_evaluator_name=mission_config.managers.position_evaluator,
            calendar_service=self._calendar_service,
        )
        return strategy

    @staticmethod
    def _resolve_total_trades(strategy: BaseCustomStrategy | None) -> int:
        if strategy is None:
            return 0
        otm = getattr(strategy, "_order_ticket_manager", None)
        if otm is None:
            return 0
        count = getattr(otm, "closed_position_count", 0)
        if isinstance(count, int) and not isinstance(count, bool):
            return max(count, 0)
        return 0

    def _save_report(
        self, engine: BacktestEngine, output_dir: Path, mission: str
    ) -> None:
        report_path = output_dir / self.MISSION_REPORT_PATH / f"{mission}.html"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        create_tearsheet(engine=engine, output_path=str(report_path))

    def run_plan(
        self,
        plans: Iterable[MissionExecutionPlan],
        *,
        data_loader: Callable[
            [MissionExecutionPlan], tuple[list[Instrument], list[Any]]
        ],
        save_report: bool = True,
    ) -> list[dict[str, object]]:
        """Execute ``MissionExecutionPlan`` items lazily, releasing feeds per mission."""
        from nautilus_trader.model.data import Bar
        from nautilus_trader.model.enums import AccountType, OmsType
        from nautilus_trader.model.identifiers import Venue
        from nautilus_trader.model.objects import Currency

        from engine.pipeline_actor import (
            BacktestPipelineActor,
            BacktestPipelineActorConfig,
        )
        from engine.pipeline_strategy import (
            BacktestPipelineStrategy,
            BacktestPipelineStrategyConfig,
        )

        results: list[dict[str, object]] = []
        for plan in plans:
            # Lazy load per mission — never retain multiple missions' bars in RAM.
            instruments, events = data_loader(plan)
            engine = BacktestEngine(
                config=BacktestEngineConfig(
                    trader_id=self._trader_id,
                    logging=LoggingConfig(
                        log_level=self._log_level,
                        bypass_logging=True,
                    ),
                    data_engine=DataEngineConfig(
                        time_bars_timestamp_on_close=self._time_bars_timestamp_on_close,
                        time_bars_build_with_no_updates=self._time_bars_build_with_no_updates,
                        time_bars_skip_first_non_full_bar=self._time_bars_skip_first_non_full_bar,
                    ),
                )
            )
            event_manager = EventManager(
                run_id=str(plan.run_id),
                mission_id=plan.mission_id,
                store=self._event_store,
                record_level=self._event_record_level,
            )
            risk = plan.preset_spec.sizing_and_risk
            currency = Currency.from_str(risk.currency)
            engine.add_venue(
                venue=Venue(risk.venue),
                oms_type=OmsType.NETTING,
                account_type=AccountType.MARGIN,
                starting_balances=[Money(risk.starting_balance, currency)],
                base_currency=currency,
            )
            self._add_instrument(engine, instruments)
            engine.add_data(events)

            bar_types = sorted(
                {ev.bar_type for ev in events if isinstance(ev, Bar)},
                key=str,
            )
            actor = BacktestPipelineActor(
                config=BacktestPipelineActorConfig(),
                preset_spec=plan.preset_spec,
                event_manager=event_manager,
                bar_types=bar_types,
            )
            strategy = BacktestPipelineStrategy(
                config=BacktestPipelineStrategyConfig(),
                preset_spec=plan.preset_spec,
                pipeline_actor=actor,
                event_manager=event_manager,
            )
            engine.add_actor(actor)
            engine.add_strategy(strategy)

            event_manager.emit(
                event_type=EventType.MISSION_STARTED,
                timestamp_utc=plan.data_start_datetime,
                payload=MissionStartedPayload(
                    preset_name=plan.preset_spec.name,
                    preset_params={},
                    universe_size=len(instruments),
                    bar_types=[str(bt) for bt in bar_types[:200]],
                    start_datetime_utc=plan.data_start_datetime,
                    end_datetime_utc=plan.data_end_datetime,
                    starting_balance=risk.starting_balance,
                    currency=risk.currency,
                    record_level=self._event_record_level,
                ),
            )
            status: Literal["completed", "failed"] = "completed"
            error_msg: str | None = None
            try:
                engine.run()
                if save_report:
                    self._save_report(engine, self._output_dir, plan.mission_id)
            except Exception as exc:  # noqa: BLE001 - record failure in event stream
                status = "failed"
                error_msg = str(exc)
            finally:
                event_manager.emit(
                    event_type=EventType.MISSION_ENDED,
                    timestamp_utc=plan.data_end_datetime,
                    payload=MissionEndedPayload(
                        status=status,
                        total_trades=strategy.closed_position_count,
                        error=error_msg,
                    ),
                )
                event_manager.flush()
                results.append(
                    {
                        "mission_id": plan.mission_id,
                        "status": status,
                        "total_trades": strategy.closed_position_count,
                        "error": error_msg,
                    }
                )
                engine.dispose()
                del instruments, events, engine
        return results
