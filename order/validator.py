import re
from decimal import Decimal
from functools import wraps
from typing import Callable, Literal
from abc import ABC, abstractmethod
from collections import defaultdict

from nautilus_trader.model.enums import OrderSide, PositionSide
from nautilus_trader.model import InstrumentId, ClientOrderId, Bar


from trading_rule.schemas import TradingRule
from market_data.provider.calendar import NY_TZ, TradingCalendarService, utc_to_ny_time
from protocols.provider import ClockProvider, CacheInfoProvider
from order.helpers import (
    get_intraday_realized_profit,
    get_intraday_unrealized_profit,
    get_last_bar,
)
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
        date = self._clock_provider.utc_now().date()
        return get_intraday_realized_profit(self._cache_info_provider, date)

    def _get_intraday_unrealized_profit(self, instrument_id: InstrumentId) -> Decimal:
        date = self._clock_provider.utc_now().date()
        return get_intraday_unrealized_profit(
            self._cache_info_provider,
            self._trading_rule,
            self._position_side,
            date,
        )

    def _get_last_bar(self, instrument_id: InstrumentId) -> Bar | None:
        return get_last_bar(
            self._cache_info_provider, self._trading_rule, instrument_id
        )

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


class PipelineOrderValidator:
    """Data-driven entry validator driven by ``SizingAndRiskSpec``."""

    def __init__(
        self,
        *,
        sizing_and_risk: object,
        event_manager: EventManager,
    ) -> None:
        from preset.schemas import SizingAndRiskSpec

        if not isinstance(sizing_and_risk, SizingAndRiskSpec):
            raise TypeError(
                f"Expected SizingAndRiskSpec, got {type(sizing_and_risk).__name__}."
            )
        self._risk: SizingAndRiskSpec = sizing_and_risk
        self._event_manager = event_manager

    def estimate_fee(self, quantity: Decimal, entry_price: Decimal) -> Decimal:
        notional = entry_price * quantity
        raw_fee = max(
            self._risk.minimum_fee_per_order,
            self._risk.fee_per_share * quantity,
        )
        max_fee = notional * self._risk.maximum_fee_ratio_per_order
        return min(raw_fee, max_fee) if max_fee > Decimal("0") else raw_fee

    def validate_entry(
        self,
        *,
        instrument_id: InstrumentId,
        timestamp_utc: object,
        entry_price: Decimal,
        stop_price: Decimal | None,
        quantity: Decimal,
        open_positions_count: int,
        trades_taken_today: int,
        has_open_order_or_position: bool,
    ) -> tuple[bool, list[str]]:
        import datetime

        ts = (
            timestamp_utc.replace(tzinfo=None)
            if isinstance(timestamp_utc, datetime.datetime)
            else datetime.datetime.now()
        )
        rules: dict[str, bool] = {
            "quantity_positive": quantity > Decimal("0"),
            "position_limit": open_positions_count < self._risk.open_position_maximum,
            "session_trade_limit": trades_taken_today < self._risk.max_trades_per_session,
            "no_existing_exposure": not has_open_order_or_position,
        }
        estimated_cost = (
            self.estimate_fee(quantity, entry_price)
            if quantity > Decimal("0")
            else Decimal("0")
        )
        risk_amount = (
            (entry_price - stop_price) * quantity
            if stop_price is not None and stop_price < entry_price and quantity > Decimal("0")
            else None
        )
        if risk_amount is not None and risk_amount > Decimal("0") and stop_price is not None:
            rules["cost_ratio"] = (
                estimated_cost / risk_amount
            ) <= self._risk.cost_ratio_maximum
            rules["risk_value_ratio"] = (
                (entry_price - stop_price) / entry_price
                >= self._risk.risk_value_ratio_minimum
            )

        failed = [name for name, ok in rules.items() if not ok]
        passed = not failed
        symbol_str = str(instrument_id)
        self._event_manager.emit(
            event_type=EventType.POST_ORDER_VALIDATED,
            symbol=symbol_str,
            timestamp_utc=ts,
            bar_timestamp_utc=ts,
            payload=PostOrderValidatedPayload(
                passed=passed,
                rules=rules,
                failed_rules=failed,
                estimated_cost=estimated_cost,
                risk_amount=risk_amount,
                quantity=quantity,
            ),
        )
        if not passed:
            stage = (
                OpportunityDropStage.SIZING_ZERO
                if not rules["quantity_positive"]
                else OpportunityDropStage.POST_VALIDATION
            )
            self._event_manager.emit(
                event_type=EventType.OPPORTUNITY_DROPPED,
                symbol=symbol_str,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                payload=OpportunityDroppedPayload(
                    stage=stage,
                    reasons=failed,
                ),
            )
        return passed, failed
