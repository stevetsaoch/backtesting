import datetime
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Generic, Callable
from zoneinfo import ZoneInfo

from nautilus_trader.config import StrategyConfig
from nautilus_trader.trading.strategy import Strategy
from nautilus_trader.model import InstrumentId, Bar, BarType, ClientOrderId
from nautilus_trader.model.enums import OrderStatus
from nautilus_trader.model.events.position import PositionClosed, PositionOpened
from nautilus_trader.model.events import (
    OrderInitialized,
    OrderSubmitted,
    OrderAccepted,
    OrderRejected,
    OrderCanceled,
    OrderExpired,
    OrderFilled,
)

from watchlist.interfaces import WatchlistManagerProvider, T_WL_CO
from trading_signal.schemas import SignalMeta, AggregationMethod
from trading_signal.manager import SignalManager
from trading_signal.manager_registry import SIGNAL_MANAGER_REGISTRY
from trading_rule.schemas import TradingRule
from trading_rule.registry import TRADING_RULE_MANAGER_REGISTRY
from candidate.ranking import CandidateRankingMethod
from candidate.registry import RANKING_METHOD_REGISTRY, CANDIDATE_MANAGER_REGISTRY
from order.registry import ORDER_VALIDATOR_REGISTRY, ORDER_COMPOSER_REGISTRY
from order.order import OrderState, OrderTicket, OrderTicketManager
from order.composer import OrderTicketComposer
from position.registry import POSITION_EVALUATOR_REGISTRY
from market_data.provider.calendar import (
    NY_TZ,
    TradingCalendarService,
    next_et_time_utc,
)
from event.manager import EventManager
from event.schemas import (
    AccountStateUpdatedPayload,
    EventType,
    SessionEndedPayload,
    SessionStartedPayload,
)

UTC_TZ = ZoneInfo("UTC")


class BaseCustomStrategyConfig(StrategyConfig, frozen=True):
    pass


class BaseCustomStrategy(Strategy, ABC, Generic[T_WL_CO]):
    def __init__(
        self,
        name: str,
        config: BaseCustomStrategyConfig,
        watchlist_manager_provider: WatchlistManagerProvider[T_WL_CO],
        event_manager: EventManager,
        trading_rule: TradingRule,
        # data
        warmup_data_start_datetime: datetime.datetime,
        data_start_datetime: datetime.datetime,
        bar_types: dict[InstrumentId, list[BarType]],
        # signal
        signal_manager_name: str,
        signal_meta_set: list[SignalMeta],
        # candidate
        candidate_manager_name: str,
        ranking_method: str,
        signal_aggregation_method: AggregationMethod,
        # trading rule
        trading_rule_manager_name: str,
        # order
        order_ticket_book: dict[ClientOrderId, OrderTicket],
        order_validator_name: str,
        order_composer_name: str,
        # position
        position_evaluator_name: str,
        calendar_service: TradingCalendarService | None = None,
        # event
    ):
        super().__init__(config)
        self._reset_callbacks: list[Callable[[], None]] = []
        self._name = name
        self._bar_types = bar_types
        self._data_start_datetime = data_start_datetime
        self._calendar_service = calendar_service

        # order
        self._order_ticket_book = order_ticket_book

        # session
        self._current_session_datetime: datetime.datetime | None = None
        self._current_session_bars: list[Bar] = []
        self._active_session_date_et: datetime.date | None = None
        self._session_trades_executed: int = 0
        self._session_realized_pnl: Decimal = Decimal("0")

        # watchlist
        self._watchlist_manager_provider = watchlist_manager_provider
        # event manager
        self._event_manager = event_manager

        # trading_rule
        self._trading_rule = trading_rule

        # signal
        self._signal_meta_set: list[SignalMeta] = signal_meta_set
        self._signal_manager: SignalManager = SIGNAL_MANAGER_REGISTRY[
            signal_manager_name
        ](signal_meta_set)

        # candidate
        self._candidate_ranking_method: (
            CandidateRankingMethod
        ) = RANKING_METHOD_REGISTRY[ranking_method](
            signal_aggregation_method=signal_aggregation_method,
            signal_meta_set=self._signal_meta_set,
        )

        # manager
        self._candidate_manager_name = candidate_manager_name
        self._trading_rule_manager_name = trading_rule_manager_name
        self._order_validator_name = order_validator_name
        self._order_composer_name = order_composer_name
        self._position_evaluator_name = position_evaluator_name

    def on_start(self):
        # watchlist
        self._watchlist_manager: T_WL_CO = (
            self._watchlist_manager_provider.get_watchlist_manager()
        )
        self._watchlist: list[InstrumentId] | None = None

        # candidate
        self._candidate_manager = CANDIDATE_MANAGER_REGISTRY[
            self._candidate_manager_name
        ](
            signal_manager=self._signal_manager,
            candidate_ranking_method=self._candidate_ranking_method,
            clock_provider=self.clock,
            event_manager=self._event_manager,
        )

        # order
        self._order_validator = ORDER_VALIDATOR_REGISTRY[self._order_validator_name](
            trading_rule=self._trading_rule,
            cache_info_provider=self.cache,
            clock_provider=self.clock,
            event_manager=self._event_manager,
            calendar_service=self._calendar_service,
        )
        self._order_ticket_manager: OrderTicketManager = OrderTicketManager(
            event_manager=self._event_manager,
            clock_provider=self.clock,
            order_ticket_book=self._order_ticket_book,
        )
        self._order_composer: OrderTicketComposer = ORDER_COMPOSER_REGISTRY[
            self._order_composer_name
        ](
            trading_rule=self._trading_rule,
            info_provider=self._watchlist_manager,
            clock_provider=self.clock,
            order_factory_method_provider=self.order_factory,
            cache_info_provider=self.cache,
            event_manager=self._event_manager,
            calendar_service=self._calendar_service,
        )

        # position
        self._position_evaluator = POSITION_EVALUATOR_REGISTRY[
            self._position_evaluator_name
        ](
            trading_rule=self._trading_rule,
            signal_manager=self._signal_manager,
            cache_info_provider=self.cache,
            clock_provider=self.clock,
            event_manager=self._event_manager,
            calendar_service=self._calendar_service,
        )

        # trading rule manager
        self._trading_rule_manager = TRADING_RULE_MANAGER_REGISTRY[
            self._trading_rule_manager_name
        ](
            trading_rule=self._trading_rule,
            account_info_provider=self.portfolio.account(
                self._trading_rule.portfolio_info.venue
            ),
        )

        # reset
        self._register_daily_reset(self._signal_manager.reset)
        self._register_daily_reset(self._candidate_manager.reset)
        self._register_daily_reset(self._order_validator.reset)
        self._register_daily_reset(self._order_composer.reset)
        self._register_daily_reset(self._order_ticket_manager.reset)
        self._register_daily_reset(self._position_evaluator.reset)
        self._register_daily_reset(self._event_manager.save_and_reset)

        for bts in self._bar_types.values():
            for bt in bts:
                self.subscribe_bars(bt)

        # reset
        self._schedule_next_daily_reset(self._data_start_datetime)

    def _schedule_next_daily_reset(self, reference_utc: datetime.datetime) -> None:
        next_reset_utc = next_et_time_utc(
            reference_utc, self._trading_rule.session_rule.daily_reset_at
        )
        self.clock.set_time_alert(
            name="daily_reset",
            alert_time=next_reset_utc,
            callback=self._daily_reset,
        )

    def _et_time_to_naive_utc(
        self, trading_date_et: datetime.date, t: datetime.time
    ) -> datetime.datetime:
        dt_et = datetime.datetime.combine(trading_date_et, t, tzinfo=NY_TZ)
        return dt_et.astimezone(UTC_TZ).replace(tzinfo=None)

    def _ensure_session_started(self, current_utc: datetime.datetime) -> None:
        trading_date_et = (
            current_utc.replace(tzinfo=UTC_TZ).astimezone(NY_TZ).date()
        )
        if self._active_session_date_et == trading_date_et:
            return
        self._active_session_date_et = trading_date_et
        self._session_trades_executed = 0
        self._session_realized_pnl = Decimal("0")
        sr = self._trading_rule.session_rule
        open_positions = len(self.cache.positions_open())
        self._event_manager.emit(
            event_type=EventType.SESSION_STARTED,
            timestamp_utc=current_utc,
            bar_timestamp_utc=current_utc,
            payload=SessionStartedPayload(
                trading_date_et=trading_date_et,
                market_open_utc=self._et_time_to_naive_utc(
                    trading_date_et, sr.market_open_at
                ),
                market_close_utc=self._et_time_to_naive_utc(
                    trading_date_et, sr.market_close_at
                ),
                forced_close_utc=self._et_time_to_naive_utc(
                    trading_date_et, sr.forced_close_at
                ),
                starting_balance=Decimal(
                    str(self._trading_rule.portfolio_info.balance)
                ),
                remaining_trades=int(self._trading_rule.risk_rule.remaining_trade),
                open_positions_count=open_positions,
            ),
        )

    def _emit_account_state(self, timestamp_utc: datetime.datetime) -> None:
        self._event_manager.emit(
            event_type=EventType.ACCOUNT_STATE_UPDATED,
            timestamp_utc=timestamp_utc,
            payload=AccountStateUpdatedPayload(
                balance=Decimal(str(self._trading_rule.portfolio_info.balance)),
                intraday_pnl=self._session_realized_pnl,
                remaining_trades=int(self._trading_rule.risk_rule.remaining_trade),
                kill_switch_active=(
                    self._session_realized_pnl
                    <= -self._trading_rule.risk_rule.intraday_loss_maximum
                ),
                open_positions_count=len(self.cache.positions_open()),
            ),
        )

    # Fire strictly after BaseCustomActor.POST_ON_BAR_DELAY (+1s) so the
    # actor updates the watchlist before strategy._post_on_bar reads it.
    POST_ON_BAR_DELAY = datetime.timedelta(seconds=2)

    def on_bar(self, bar: Bar):
        self._current_session_bars.append(bar)
        current_datetime = self.clock.utc_now().replace(tzinfo=None)
        self._ensure_session_started(current_datetime)
        if (
            self._current_session_datetime is None
            or self._current_session_datetime < current_datetime
        ):

            self._current_session_datetime = current_datetime
            self.clock.set_time_alert(
                name="post_on_bar",
                alert_time=current_datetime + self.POST_ON_BAR_DELAY,
                callback=self._post_on_bar,
            )

    def on_order_initialized(self, event: OrderInitialized) -> None:
        pass

    def on_order_submitted(self, event: OrderSubmitted):
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_order_submitted(
            event.client_order_id, datetime
        )

    def on_order_accepted(self, event: OrderAccepted) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_order_accepted(
            event.client_order_id,
            datetime,
            venue_order_id=str(event.venue_order_id),
        )

    def on_order_rejected(self, event: OrderRejected) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_order_rejected(
            event.client_order_id,
            datetime,
            reason=str(event.reason) if event.reason is not None else None,
        )

    def on_order_canceled(self, event: OrderCanceled) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_order_canceled(
            event.client_order_id, datetime
        )

    def on_order_expired(self, event: OrderExpired) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_order_expired(
            event.client_order_id, datetime
        )

    def on_order_filled(self, event: OrderFilled) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_order_filled_price_qty(
            event.client_order_id, event.last_qty, event.last_px
        )
        self._order_ticket_manager.update_cost(event.client_order_id, event.commission)

        cached_order = self.cache.order(event.client_order_id)
        is_partial = False
        if cached_order is not None:
            is_partial = cached_order.status == OrderStatus.PARTIALLY_FILLED
        else:
            ticket = self._order_ticket_manager.get_ticket(event.client_order_id)
            if ticket is not None and ticket.quantity is not None:
                filled_qty = sum(
                    (q for _, q in ticket.order_filled_price_qty), Decimal("0")
                )
                is_partial = filled_qty < ticket.quantity.as_decimal()

        self._order_ticket_manager.update_on_order_filled(
            event.client_order_id,
            datetime,
            last_px=event.last_px.as_decimal(),
            last_qty=event.last_qty.as_decimal(),
            commission=(
                event.commission.as_decimal()
                if event.commission is not None
                else Decimal("0")
            ),
            is_partial=is_partial,
        )

        # Submit child stop-market order only once the parent is fully filled
        # to avoid placing a full-size stop order against a partial position.
        if not is_partial:
            cot = self._order_ticket_manager.get_child_order_ticket(
                event.client_order_id
            )
            if cot is not None and cot.order_state == OrderState.CREATED:
                self.submit_order(cot.order)

    def on_position_opened(self, event: PositionOpened):
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_on_position_opened(
            client_order_id=event.opening_order_id,
            datetime=datetime,
            position_id=event.position_id,
            entry_px=Decimal(str(event.avg_px_open)),
            quantity=event.quantity.as_decimal(),
        )

        # register exit signal when order filled
        self._signal_manager.register_exit_signal(
            event.opening_order_id,
            event.instrument_id,
            established_at=self.clock.utc_now().replace(tzinfo=None),
        )
        self._trading_rule_manager.update_remaining_trade(size=1)
        self._session_trades_executed += 1
        self._emit_account_state(datetime)

    def on_position_closed(self, event: PositionClosed) -> None:
        datetime = self.clock.utc_now().replace(tzinfo=None)
        self._order_ticket_manager.update_position_realized_profit_and_loss(
            event.opening_order_id, event.realized_pnl
        )
        realized_dec = (
            event.realized_pnl.as_decimal() if event.realized_pnl is not None else None
        )
        self._order_ticket_manager.update_on_position_closed(
            client_order_id=event.opening_order_id,
            datetime=datetime,
            closing_order_id=(
                str(event.closing_order_id)
                if event.closing_order_id is not None
                else None
            ),
            entry_px=Decimal(str(event.avg_px_open)),
            exit_px=(
                Decimal(str(event.avg_px_close))
                if event.avg_px_close is not None
                else None
            ),
            quantity=event.quantity.as_decimal(),
            realized_pnl=realized_dec,
        )
        if realized_dec is not None:
            self._session_realized_pnl += realized_dec
        self._emit_account_state(datetime)

    def on_stop(self):
        pass

    def _daily_reset(self, event):
        if self._active_session_date_et is not None:
            reset_ts = self.clock.utc_now().replace(tzinfo=None)
            self._event_manager.emit(
                event_type=EventType.SESSION_ENDED,
                timestamp_utc=reset_ts,
                payload=SessionEndedPayload(
                    trading_date_et=self._active_session_date_et,
                    ending_balance=Decimal(
                        str(self._trading_rule.portfolio_info.balance)
                    ),
                    realized_pnl=self._session_realized_pnl,
                    trades_executed=self._session_trades_executed,
                    open_positions_count=len(self.cache.positions_open()),
                ),
            )
            self._active_session_date_et = None
            self._session_trades_executed = 0
            self._session_realized_pnl = Decimal("0")

        for cb in self._reset_callbacks:
            cb()
        self._trading_rule_manager.update()

        # session
        self._current_session_datetime: datetime.datetime | None = None
        self._current_session_bars: list[Bar] = []
        self._active_session_date_et: datetime.date | None = None
        self._session_trades_executed: int = 0
        self._session_realized_pnl: Decimal = Decimal("0")

        self._schedule_next_daily_reset(self.clock.utc_now())

    def _register_daily_reset(self, callback: Callable[[], None]) -> None:
        self._reset_callbacks.append(callback)

    @abstractmethod
    def _post_on_bar(self, event): ...

    @abstractmethod
    def _forced_close(self, event): ...
