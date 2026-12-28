import re
from decimal import Decimal
from functools import wraps
from typing import Callable, Literal
from abc import ABC, abstractmethod
from collections import defaultdict

from nautilus_trader.model.enums import OrderSide, PositionSide
from nautilus_trader.core.datetime import unix_nanos_to_dt
from nautilus_trader.model import InstrumentId, ClientOrderId, Bar, BarType


from trading_rule.schemas import TradingRule
from market_data.provider.calendar import NY_TZ, TradingCalendarService, utc_to_ny_time
from protocols.provider import ClockProvider, CacheInfoProvider
from order.order import OrderTicket
from event.manager import EventManager
from event.schemas import (
    EventType,
    OpportunityDroppedPayload,
    OpportunityDropStage,
    PostOrderValidatedPayload,
    PreOrderValidatedPayload,
)


class OrderValidator(ABC):
    def __init__(
        self,
        trading_rule: TradingRule,
        cache_info_provider: CacheInfoProvider,
        clock_provider: ClockProvider,
        event_manager: EventManager,
        calendar_service: TradingCalendarService | None = None,
    ):
        self._trading_rule: TradingRule = trading_rule
        self._cache_info_provider = cache_info_provider
        self._clock_provider = clock_provider
        self._calendar_service = calendar_service
        self._pre_order_validation_result: dict[InstrumentId, dict[str, bool]] = (
            defaultdict(dict)
        )
        self._post_order_validation_result: dict[ClientOrderId, dict[str, bool]] = (
            defaultdict(dict)
        )
        self._event_manager: EventManager = event_manager

    @property
    @abstractmethod
    def pre_order_validation_result(self) -> dict[InstrumentId, dict[str, bool]]: ...

    @property
    @abstractmethod
    def post_order_validation_result(self) -> dict[ClientOrderId, dict[str, bool]]: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def _validate_trading_session(self, instrument_id: InstrumentId) -> bool: ...

    @abstractmethod
    def _validate_kill_switch(self, instrument_id: InstrumentId) -> bool: ...

    @abstractmethod
    def _validate_available_chance(self, instrument_id: InstrumentId) -> bool: ...

    @abstractmethod
    def _validate_instrument_id_not_present_in_open_orders(
        self, instrument_id: InstrumentId
    ) -> bool: ...

    @abstractmethod
    def _validate_instrument_id_not_present_in_open_positions(
        self, instrument_id: InstrumentId
    ) -> bool: ...

    @abstractmethod
    def _validate_intraday_profit_and_loss(
        self, instrument_id: InstrumentId
    ) -> bool: ...

    @abstractmethod
    def _validate_cost_minimum_and_risk_value_minimum(
        self, order_ticket: OrderTicket
    ) -> bool: ...

    @abstractmethod
    def pre_order_validate(self, instrument_ids: list[InstrumentId]) -> None: ...

    @abstractmethod
    def post_order_validate(self, order_ticket: OrderTicket) -> None: ...

    @staticmethod
    def validation_result(
        target_attr: Literal[
            "_pre_order_validation_result", "_post_order_validation_result"
        ],
        key: str | None = None,
    ) -> Callable:
        if target_attr == "_pre_order_validation_result":
            f_look_up_key = lambda args, kwargs: (
                args[0] if args else kwargs["instrument_id"]
            )
        else:
            f_look_up_key = lambda args, kwargs: (
                args[0].order_client_order_id
                if args
                else kwargs["order_ticket"].order_client_order_id
            )

        def decorator(func: Callable) -> Callable:
            @wraps(func)
            def wrapper(self, *args, **kwargs):
                result = func(self, *args, **kwargs)

                result_key = key
                if result_key is None:
                    name = func.__name__.lstrip("_")
                    name = re.sub(r"^validate_", "", name)
                    result_key = f"{name}_validation"

                look_up_key = f_look_up_key(args, kwargs)
                target_dict = getattr(self, target_attr)
                target_dict[look_up_key][result_key] = result
                return result

            return wrapper  # type: ignore[return-value]

        return decorator


class ORBLongOrderValidator(OrderValidator):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._order_side = OrderSide.BUY
        self._position_side = PositionSide.LONG
        self._pre_order_validation_result: dict[InstrumentId, dict[str, bool]] = (
            defaultdict(dict)
        )
        self._post_order_validation_result: dict[ClientOrderId, dict[str, bool]] = (
            defaultdict(dict)
        )

    @property
    def pre_order_validation_result(self) -> dict[InstrumentId, dict[str, bool]]:
        return self._pre_order_validation_result

    @property
    def post_order_validation_result(self) -> dict[ClientOrderId, dict[str, bool]]:
        return self._post_order_validation_result

    def reset(self):
        self._pre_order_validation_result: dict[InstrumentId, dict[str, bool]] = (
            defaultdict(dict)
        )
        self._post_order_validation_result: dict[ClientOrderId, dict[str, bool]] = (
            defaultdict(dict)
        )

    def _now_ny_time(self):
        return utc_to_ny_time(self._clock_provider.utc_now())

    def _effective_close_time(self, configured_close):
        if self._calendar_service is None:
            return configured_close
        ny_date = self._clock_provider.utc_now().astimezone(NY_TZ).date()
        session = self._calendar_service.get_session_bounds_utc(ny_date)
        if session is not None and session.close_et.time() < configured_close:
            return session.close_et.time()
        return configured_close

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_trading_session(self, instrument_id: InstrumentId):
        now_et = self._now_ny_time()
        effective_close = self._effective_close_time(
            self._trading_rule.session_rule.market_close_at
        )
        if now_et < self._trading_rule.session_rule.market_open_at:
            return False
        elif now_et < self._trading_rule.session_rule.trading_start_at:
            return False
        elif now_et > effective_close:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_kill_switch(self, instrument_id: InstrumentId):
        now_et = self._now_ny_time()
        effective_forced_close = self._effective_close_time(
            self._trading_rule.session_rule.forced_close_at
        )
        if now_et > effective_forced_close:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_remaining_trade(self, instrument_id: InstrumentId):
        if self._trading_rule.risk_rule.remaining_trade <= Decimal("0"):
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_available_chance(self, instrument_id: InstrumentId):
        open_orders = self._cache_info_provider.orders_open(side=self._order_side)

        open_positions = self._cache_info_provider.positions_open(
            side=self._position_side
        )
        occupied_chance = len(open_positions) + len(open_orders)
        if occupied_chance >= self._trading_rule.position_rule.open_position_maximum:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_instrument_id_not_present_in_open_orders(
        self, instrument_id: InstrumentId
    ):
        open_orders = self._cache_info_provider.orders_open(
            side=self._order_side, instrument_id=instrument_id
        )
        if len(open_orders) > 0:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_instrument_id_not_present_in_open_positions(
        self, instrument_id: InstrumentId
    ):
        open_positions = self._cache_info_provider.positions_open(
            side=self._position_side, instrument_id=instrument_id
        )
        if len(open_positions) > 0:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_pre_order_validation_result")
    def _validate_intraday_profit_and_loss(self, instrument_id: InstrumentId):
        unr_pnl = self._get_intraday_unrealized_profit(instrument_id)
        r_pnl = self._get_intraday_realized_profit()
        total_pnl = unr_pnl + r_pnl
        if total_pnl <= -self._trading_rule.risk_rule.intraday_loss_maximum:
            return False
        else:
            return True

    @OrderValidator.validation_result(target_attr="_post_order_validation_result")
    def _validate_cost_minimum_and_risk_value_minimum(self, order_ticket: OrderTicket):
        if (
            order_ticket.quantity is None
            or order_ticket.order_reference_price is None
            or order_ticket.order_risk_price is None
        ):
            return False
        order_risk_value = order_ticket.quantity.as_decimal() * (
            order_ticket.order_reference_price - order_ticket.order_risk_price
        )

        opportunity_cost_minimum = max(
            self._trading_rule.risk_rule.cost_efficiency_value_minimum,
            self._trading_rule.risk_rule.risk_value_minimum,
        )
        if order_risk_value < opportunity_cost_minimum:
            return False
        else:
            return True

    def _get_intraday_realized_profit(self) -> Decimal:
        total = Decimal("0")
        date = self._clock_provider.utc_now().date()
        for position in self._cache_info_provider.positions_closed():
            if position.ts_closed is not None:
                closed_dt = unix_nanos_to_dt(position.ts_closed)
                if closed_dt.date() == date:
                    total += position.realized_pnl.as_decimal()
        return total

    def _get_intraday_unrealized_profit(self, instrument_id: InstrumentId) -> Decimal:
        total = Decimal("0")
        date = self._clock_provider.utc_now().date()
        open_positions = self._cache_info_provider.positions_open(
            side=self._position_side
        )
        for p in open_positions:
            if unix_nanos_to_dt(p.ts_opened).date() == date:
                latest_bar = self._get_last_bar(p.instrument_id)
                if latest_bar is None:
                    continue
                pnl = p.unrealized_pnl(latest_bar.low)
                total += pnl.as_decimal()
        return total

    def _get_last_bar(self, instrument_id: InstrumentId) -> Bar | None:
        bar_type = BarType.from_str(
            f"{str(instrument_id)}-{self._trading_rule.order_rule.trading_bar_type}"
        )
        bars = self._cache_info_provider.bars(bar_type)
        if not bars:
            return None
        return bars[0]

    def pre_order_validate(self, instrument_ids: list[InstrumentId]):
        ts = self._clock_provider.utc_now().replace(tzinfo=None)
        for rank_idx, instrument_id in enumerate(instrument_ids, start=1):
            self._validate_trading_session(instrument_id)
            self._validate_kill_switch(instrument_id)
            self._validate_remaining_trade(instrument_id)
            self._validate_available_chance(instrument_id)
            self._validate_instrument_id_not_present_in_open_orders(instrument_id)
            self._validate_instrument_id_not_present_in_open_positions(instrument_id)
            self._validate_intraday_profit_and_loss(instrument_id)

            rules = dict(self._pre_order_validation_result[instrument_id])
            failed_rules = [name for name, ok in rules.items() if not ok]
            passed = len(failed_rules) == 0
            symbol_str = str(instrument_id)

            self._event_manager.emit(
                event_type=EventType.PRE_ORDER_VALIDATED,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                symbol=symbol_str,
                payload=PreOrderValidatedPayload(
                    passed=passed,
                    rules=rules,
                    failed_rules=failed_rules,
                ),
            )
            if not passed:
                self._event_manager.emit(
                    event_type=EventType.OPPORTUNITY_DROPPED,
                    timestamp_utc=ts,
                    bar_timestamp_utc=ts,
                    symbol=symbol_str,
                    payload=OpportunityDroppedPayload(
                        stage=OpportunityDropStage.PRE_VALIDATION,
                        reasons=failed_rules,
                        rank=rank_idx,
                    ),
                )

    def post_order_validate(self, order_ticket: OrderTicket):
        self._validate_cost_minimum_and_risk_value_minimum(order_ticket=order_ticket)
        ts = self._clock_provider.utc_now().replace(tzinfo=None)
        rules = dict(
            self._post_order_validation_result[order_ticket.order_client_order_id]
        )
        failed_rules = [name for name, ok in rules.items() if not ok]
        passed = len(failed_rules) == 0
        symbol_str = str(order_ticket.instrument_id)
        cid_str = str(order_ticket.order_client_order_id)
        trade_id = getattr(order_ticket, "trade_id", None)

        self._event_manager.emit(
            event_type=EventType.POST_ORDER_VALIDATED,
            timestamp_utc=ts,
            bar_timestamp_utc=ts,
            symbol=symbol_str,
            trade_id=trade_id,
            client_order_id=cid_str,
            payload=PostOrderValidatedPayload(
                passed=passed,
                rules=rules,
                failed_rules=failed_rules,
                quantity=(
                    order_ticket.order.quantity.as_decimal()
                    if order_ticket.order is not None
                    else None
                ),
            ),
        )
        if not passed:
            self._event_manager.emit(
                event_type=EventType.OPPORTUNITY_DROPPED,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                symbol=symbol_str,
                trade_id=trade_id,
                client_order_id=cid_str,
                payload=OpportunityDroppedPayload(
                    stage=OpportunityDropStage.POST_VALIDATION,
                    reasons=failed_rules,
                ),
            )
