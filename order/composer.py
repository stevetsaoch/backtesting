from typing import Generic, Literal
from decimal import Decimal
from pydantic import BaseModel
from abc import ABC, abstractmethod

from nautilus_trader.model import InstrumentId, Bar
from nautilus_trader.model.orders import Order
from nautilus_trader.model.enums import OrderSide, OrderType, TimeInForce, PositionSide
from nautilus_trader.model.objects import Quantity

from watchlist.interfaces import (
    T_WL_CO,
    ORBWatchlistManagerInterface,
)
from protocols.provider import (
    ClockProvider,
    OrderFactoryMethodProvider,
    CacheInfoProvider,
)
from order.helpers import (
    get_intraday_realized_profit,
    get_intraday_unrealized_profit,
    get_last_bar,
)
from order.order import OrderTicket, OrderState, OrderRole
from market_data.provider.calendar import (
    NY_TZ,
    TradingCalendarService,
    et_datetime_to_naive_utc,
)
from trading_rule.schemas import TradingRule
from event.manager import EventManager
from event.schemas import (
    EventType,
    OpportunityDroppedPayload,
    OpportunityDropStage,
)


class OrderTicketGroup(BaseModel):
    parent: OrderTicket
    child: OrderTicket


class OrderTicketComposer(ABC, Generic[T_WL_CO]):
    def __init__(
        self,
        trading_rule: TradingRule,
        info_provider: T_WL_CO,
        clock_provider: ClockProvider,
        order_factory_method_provider: OrderFactoryMethodProvider,
        cache_info_provider: CacheInfoProvider,
        event_manager: EventManager,
        calendar_service: TradingCalendarService | None = None,
    ):
        self._trading_rule = trading_rule
        self._order_ticket_groups: list[OrderTicketGroup] = []
        self._info_provider = info_provider
        self._clock_provider = clock_provider
        self._order_factory_method_provider = order_factory_method_provider
        self._cache_info_provider = cache_info_provider
        self._event_manager = event_manager
        self._calendar_service = calendar_service

    def _resolve_forced_close_utc(self):
        utc_now = self._clock_provider.utc_now()
        ny_date = utc_now.astimezone(NY_TZ).date()
        forced_close_et = self._trading_rule.session_rule.forced_close_at
        if self._calendar_service is not None:
            return self._calendar_service.resolve_et_time_utc(
                ny_date, forced_close_et, clamp_to_close=True
            )
        return et_datetime_to_naive_utc(ny_date, forced_close_et)

    @property
    @abstractmethod
    def order_ticket_groups(self) -> list[OrderTicketGroup]:
        return self._order_ticket_groups

    @abstractmethod
    def compose(self, candidates: list[InstrumentId]): ...

    @abstractmethod
    def compose_forced_close_order_ticket(
        self, order_tickets: list[OrderTicket]
    ) -> list[OrderTicket]: ...

    @abstractmethod
    def reset(self) -> None: ...


class ORBOrderTicketComposer(OrderTicketComposer[ORBWatchlistManagerInterface]):
    def __init__(
        self,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._order_side = OrderSide.BUY
        self._position_side = PositionSide.LONG
        self._parent_order_ticket: OrderTicket
        self._child_order_ticket: OrderTicket

    @property
    def order_ticket_groups(self):
        return self._order_ticket_groups

    def reset(self):
        self._parent_order_ticket: OrderTicket
        self._child_order_ticket: OrderTicket
        self._order_ticket_groups: list[OrderTicketGroup] = []

    def compose(self, candidates: list[InstrumentId]) -> None:
        if not candidates:
            return
        ts = self._clock_provider.utc_now().replace(tzinfo=None)
        for rank_idx, dropped_iid in enumerate(candidates[1:], start=2):
            self._event_manager.emit(
                event_type=EventType.OPPORTUNITY_DROPPED,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                symbol=str(dropped_iid),
                payload=OpportunityDroppedPayload(
                    stage=OpportunityDropStage.RANKED_OUT,
                    reasons=["top_1_candidate_selected"],
                    rank=rank_idx,
                ),
            )

        candidate = candidates[0]
        instrument = self._cache_info_provider.instrument(candidate)
        if instrument is None:
            return
        self._create_child_order_ticket(candidate)
        self._create_parent_order_ticket(candidate)
        # risk price
        risk_price = self._calculate_risk_price(candidate)
        self._parent_order_ticket.order_risk_price = risk_price
        self._child_order_ticket.trigger_price = instrument.make_price(risk_price)
        # quantity
        quantity = self._calculate_quantity(candidate)
        # happen when the bar.close is lower than stop loss price
        if quantity is None:
            self._event_manager.emit(
                event_type=EventType.OPPORTUNITY_DROPPED,
                timestamp_utc=ts,
                bar_timestamp_utc=ts,
                symbol=str(candidate),
                payload=OpportunityDroppedPayload(
                    stage=OpportunityDropStage.SIZING_ZERO,
                    reasons=["non_positive_risk_or_zero_qty"],
                    rank=1,
                ),
            )
            return
        self._parent_order_ticket.quantity = instrument.make_qty(quantity)
        self._child_order_ticket.quantity = instrument.make_qty(quantity)

        # order group
        order_ticket_group = OrderTicketGroup(
            parent=self._parent_order_ticket, child=self._child_order_ticket
        )
        self._order_ticket_groups.append(order_ticket_group)
        self._create_order()

    def _create_parent_order_ticket(self, instrument_id: InstrumentId):
        parent_order_ticket: OrderTicket = OrderTicket(instrument_id=instrument_id)
        parent_order_ticket.order_side = OrderSide.BUY
        parent_order_ticket.entry_order_type = OrderType.MARKET
        parent_order_ticket.time_in_force = TimeInForce.FOK
        parent_order_ticket.expire_time = self._resolve_forced_close_utc()
        parent_order_ticket.order_reference_price = self._calculate_entry_price(
            instrument_id
        )
        parent_order_ticket.order_role = OrderRole.PARENT
        self._parent_order_ticket = parent_order_ticket

    def _create_child_order_ticket(self, instrument_id: InstrumentId):
        # child order
        child_order_ticket: OrderTicket = OrderTicket(instrument_id=instrument_id)
        child_order_ticket.order_role = OrderRole.CHILD
        child_order_ticket.order_side = OrderSide.SELL
        child_order_ticket.entry_order_type = OrderType.STOP_MARKET
        child_order_ticket.time_in_force = TimeInForce.GTD
        child_order_ticket.expire_time = self._resolve_forced_close_utc()
        child_order_ticket.reduce_only = True
        child_order_ticket.order_reference_price = self._calculate_risk_price(
            instrument_id
        )
        self._child_order_ticket = child_order_ticket

    def _create_order(self):
        for otg in self._order_ticket_groups:
            # child order
            c_order = self._create_stop_market_order(otg.child)
            otg.child.order = c_order
            otg.child.order_client_order_id = c_order.client_order_id
            # parent order
            p_order = self._create_market_order(otg.parent)
            otg.parent.order = p_order
            otg.parent.order_client_order_id = p_order.client_order_id

            trade_id = str(p_order.client_order_id)
            otg.parent.trade_id = trade_id
            otg.child.trade_id = trade_id

            created_ts = self._clock_provider.utc_now().replace(tzinfo=None)
            otg.child.order_parent_order_id = p_order.client_order_id
            otg.child.order_state = OrderState.CREATED
            otg.child.order_created_at = created_ts
            otg.parent.order_child_order_id = c_order.client_order_id
            otg.parent.order_state = OrderState.CREATED
            otg.parent.order_created_at = created_ts

    def _calculate_quantity(self, instrument_id: InstrumentId) -> Quantity | None:
        bar = self._get_last_bar(instrument_id)
        if bar is None:
            return None
        target_price = bar.close.as_decimal()
        if target_price <= Decimal("0"):
            return None

        sl_price = (
            self._get_intraday_low(instrument_id)
            - self._trading_rule.order_rule.stop_price_buffer
        )
        risk = bar.close.as_decimal() - sl_price
        if risk <= Decimal(str(0.0)):
            return None
        budget = self._calculate_budget(instrument_id)
        theo_qty = budget / risk
        theo_cost = bar.close.as_decimal() * theo_qty

        qty: Decimal = Decimal(str(0.0))

        if theo_cost > budget:
            qty = budget / target_price
        elif theo_cost <= budget:
            qty = theo_qty

        if self._is_down_sizing_trigger(instrument_id=instrument_id):
            qty = qty * self._trading_rule.order_rule.order_size_multiplier_ratio

        int_qty = int(qty)
        if int_qty <= 0:
            return None

        instrument = self._cache_info_provider.instrument(instrument_id)
        if instrument is None:
            return None
        return instrument.make_qty(int_qty)

    def _is_down_sizing_trigger(self, instrument_id: InstrumentId) -> bool:
        current_pnl = (
            self._get_intraday_realized_profit()
            + self._get_intraday_unrealized_profit(instrument_id)
        )
        if current_pnl < 0:
            if (
                abs(current_pnl)
                > self._trading_rule.order_rule.order_size_multiplier_trigger_minimum
            ):
                return True
            else:
                return False
        else:
            return False

    def _calculate_budget(self, instrument_id: InstrumentId) -> Decimal:
        deployed_balance = self._get_deployed_balance()
        budget = (
            Decimal(self._trading_rule.risk_rule.tradable_balance) - deployed_balance
        )
        if budget > self._trading_rule.order_rule.order_value_maximum:
            budget = self._trading_rule.order_rule.order_value_maximum
        return max(budget, Decimal("0"))

    def _calculate_tp_price(self, instrument_id: InstrumentId) -> Decimal:
        bar = self._get_last_bar(instrument_id)
        if bar is None:
            raise ValueError(f"No bar available for {instrument_id}")
        price = bar.high.as_decimal() * Decimal(100)

        return price

    def _calculate_risk_price(self, instrument_id: InstrumentId) -> Decimal:
        price = Decimal(self._get_intraday_low(instrument_id)) - Decimal(
            self._trading_rule.order_rule.stop_price_buffer
        )
        return price

    def _calculate_entry_price(self, instrument_id: InstrumentId) -> Decimal:
        bar = self._get_last_bar(instrument_id)
        if bar is None:
            raise ValueError(f"No bar available for {instrument_id}")
        return bar.close.as_decimal()

    def _get_deployed_balance(self) -> Decimal:
        balance_from_positions = sum(
            (
                Decimal(str(p.avg_px_open)) * p.quantity.as_decimal()
                for p in self._cache_info_provider.positions_open(
                    side=self._position_side
                )
            ),
            start=Decimal(0),
        )

        pending_orders = list(self._cache_info_provider.orders_inflight()) + list(
            self._cache_info_provider.orders_open(side=self._order_side)
        )
        balance_from_pending_orders = Decimal(0)
        for o in pending_orders:
            order_bar = self._get_last_bar(o.instrument_id)
            if order_bar is None:
                continue
            mid_price = (
                order_bar.high.as_decimal() + order_bar.low.as_decimal()
            ) / Decimal(2)
            balance_from_pending_orders += mid_price * o.quantity.as_decimal()

        return balance_from_positions + balance_from_pending_orders

    def _get_last_bar(self, instrument_id: InstrumentId) -> Bar | None:
        return get_last_bar(
            self._cache_info_provider, self._trading_rule, instrument_id
        )

    def _get_intraday_high(self, instrument_id: InstrumentId) -> Decimal:
        return Decimal(self._info_provider.get_snapshot_intraday_high(instrument_id))

    def _get_intraday_low(self, instrument_id: InstrumentId) -> Decimal:
        return Decimal(self._info_provider.get_snapshot_intraday_low(instrument_id))

    def _get_intraday_realized_profit(self) -> Decimal:
        date = self._clock_provider.utc_now().replace(tzinfo=None).date()
        return get_intraday_realized_profit(self._cache_info_provider, date)

    def _get_intraday_unrealized_profit(self, instrument_id: InstrumentId) -> Decimal:
        date = self._clock_provider.utc_now().replace(tzinfo=None).date()
        return get_intraday_unrealized_profit(
            self._cache_info_provider,
            self._trading_rule,
            self._position_side,
            date,
        )

    def _create_market_order(self, order_ticket: OrderTicket) -> Order:
        if (
            order_ticket.instrument_id is None
            or order_ticket.order_side is None
            or order_ticket.quantity is None
            or order_ticket.time_in_force is None
        ):
            raise ValueError("Market order ticket is missing required fields.")
        return self._order_factory_method_provider.market(
            instrument_id=order_ticket.instrument_id,
            order_side=order_ticket.order_side,
            quantity=order_ticket.quantity,
            time_in_force=order_ticket.time_in_force,
        )

    def _create_stop_market_order(self, order_ticket: OrderTicket) -> Order:
        if (
            order_ticket.instrument_id is None
            or order_ticket.order_side is None
            or order_ticket.quantity is None
            or order_ticket.trigger_price is None
            or order_ticket.time_in_force is None
        ):
            raise ValueError("Stop-market order ticket is missing required fields.")
        return self._order_factory_method_provider.stop_market(
            instrument_id=order_ticket.instrument_id,
            order_side=order_ticket.order_side,
            quantity=order_ticket.quantity,
            trigger_price=order_ticket.trigger_price,
            time_in_force=order_ticket.time_in_force,
            expire_time=order_ticket.expire_time,
            reduce_only=True,
        )

    # force close
    def compose_forced_close_order_ticket(self, order_tickets: list[OrderTicket]):
        ots = []
        for ot in order_tickets:
            order_ticket = ForcedCloseOrderComposer().compose(ot)
            order = self._create_forced_close_market(order_ticket)
            order_ticket.order = order
            order_ticket.order_client_order_id = order.client_order_id
            order_ticket.order_state = OrderState.CREATED
            order_ticket.order_created_at = self._clock_provider.utc_now().replace(
                tzinfo=None
            )
            order_ticket.is_forced_close_order = True
            ots.append(order_ticket)
        return ots

    def _create_forced_close_market(self, order_ticket: OrderTicket) -> Order:
        if (
            order_ticket.instrument_id is None
            or order_ticket.order_side is None
            or order_ticket.quantity is None
            or order_ticket.time_in_force is None
        ):
            raise ValueError("Forced-close order ticket is missing required fields.")
        return self._order_factory_method_provider.market(
            instrument_id=order_ticket.instrument_id,
            order_side=order_ticket.order_side,
            quantity=order_ticket.quantity,
            time_in_force=order_ticket.time_in_force,
            reduce_only=True,
        )


class ForcedCloseOrderComposer:
    def __init__(self):
        pass

    def compose(self, parent_order_ticket: OrderTicket):
        order_ticket: OrderTicket = OrderTicket(
            instrument_id=parent_order_ticket.instrument_id
        )
        order_ticket.order_side = (
            OrderSide.SELL
            if parent_order_ticket.order_side == OrderSide.BUY
            else OrderSide.BUY
        )
        order_ticket.entry_order_type = OrderType.MARKET
        order_ticket.time_in_force = TimeInForce.GTC
        order_ticket.order_role = OrderRole.FORCED_CLOSE
        order_ticket.reduce_only = True
        order_ticket.quantity = parent_order_ticket.quantity
        order_ticket.trade_id = parent_order_ticket.trade_id
        order_ticket.order_parent_order_id = parent_order_ticket.order_client_order_id
        return order_ticket


class PipelineOrderComposer:
    """Data-driven order composer using ``StopTargetSpec`` and ``SizingAndRiskSpec``.

    Zero references to ``ORBWatchlistManager`` or hardcoded indicator keys.
    """

    def __init__(
        self,
        *,
        sizing_and_risk: object,
        order_factory_method_provider: OrderFactoryMethodProvider,
        event_manager: EventManager,
    ) -> None:
        from preset.schemas import SizingAndRiskSpec

        if not isinstance(sizing_and_risk, SizingAndRiskSpec):
            raise TypeError(
                f"Expected SizingAndRiskSpec, got {type(sizing_and_risk).__name__}."
            )
        self._risk: SizingAndRiskSpec = sizing_and_risk
        self._factory = order_factory_method_provider
        self._event_manager = event_manager
        self._order_ticket_groups: list[OrderTicketGroup] = []

    @property
    def order_ticket_groups(self) -> list[OrderTicketGroup]:
        return self._order_ticket_groups

    def reset(self) -> None:
        self._order_ticket_groups = []

    def calculate_quantity(
        self,
        *,
        entry_price: Decimal,
        stop_price: Decimal | None,
        account_balance: Decimal,
        remaining_capital: Decimal,
    ) -> Decimal:
        if entry_price <= Decimal("0") or remaining_capital <= Decimal("0"):
            return Decimal("0")
        tradable = remaining_capital * self._risk.tradable_balance_ratio
        cap_qty = tradable // entry_price
        if stop_price is not None and stop_price < entry_price:
            risk_per_share = entry_price - stop_price
            risk_budget = account_balance * self._risk.intraday_risk_ratio
            risk_qty = risk_budget // risk_per_share
            qty = min(cap_qty, risk_qty)
        else:
            qty = cap_qty
        return max(Decimal("0"), qty)

    def compose_entry_bracket(
        self,
        *,
        instrument_id: InstrumentId,
        quantity: Decimal,
        stop_price: Decimal | None,
        take_profit_price: Decimal | None = None,
        trailing_offset: Decimal | None = None,
        size_precision: int = 0,
    ) -> OrderTicketGroup:
        del trailing_offset
        from nautilus_trader.model.objects import Price

        qty_obj = Quantity(quantity, precision=size_precision)
        parent_order = self._factory.market(
            instrument_id=instrument_id,
            order_side=OrderSide.BUY,
            quantity=qty_obj,
            time_in_force=TimeInForce.DAY,
        )
        parent_ticket = OrderTicket(
            instrument_id=instrument_id,
            order=parent_order,
            order_client_order_id=parent_order.client_order_id,
            order_side=OrderSide.BUY,
            entry_order_type=OrderType.MARKET,
            time_in_force=TimeInForce.DAY,
            order_role=OrderRole.PARENT,
            order_state=OrderState.CREATED,
            quantity=qty_obj,
        )

        if stop_price is not None:
            buffered = max(Decimal("0.01"), stop_price - self._risk.stop_price_buffer)
            trigger = Price.from_str(f"{buffered:.2f}")
            child_order = self._factory.stop_market(
                instrument_id=instrument_id,
                order_side=OrderSide.SELL,
                quantity=qty_obj,
                trigger_price=trigger,
                time_in_force=TimeInForce.DAY,
                reduce_only=True,
            )
            child_type = OrderType.STOP_MARKET
        elif take_profit_price is not None:
            limit_px = Price.from_str(f"{take_profit_price:.2f}")
            child_order = self._factory.limit(
                instrument_id=instrument_id,
                order_side=OrderSide.SELL,
                quantity=qty_obj,
                price=limit_px,
                time_in_force=TimeInForce.DAY,
                reduce_only=True,
            )
            child_type = OrderType.LIMIT
        else:
            child_order = self._factory.market(
                instrument_id=instrument_id,
                order_side=OrderSide.SELL,
                quantity=qty_obj,
                time_in_force=TimeInForce.DAY,
                reduce_only=True,
            )
            child_type = OrderType.MARKET

        child_ticket = OrderTicket(
            instrument_id=instrument_id,
            order=child_order,
            order_client_order_id=child_order.client_order_id,
            order_parent_order_id=parent_order.client_order_id,
            order_side=OrderSide.SELL,
            entry_order_type=child_type,
            time_in_force=TimeInForce.DAY,
            order_role=OrderRole.CHILD,
            order_state=OrderState.CREATED,
            quantity=qty_obj,
            reduce_only=True,
        )
        group = OrderTicketGroup(parent=parent_ticket, child=child_ticket)
        self._order_ticket_groups.append(group)
        return group

    def compose_close_ticket(
        self,
        *,
        instrument_id: InstrumentId,
        quantity: Decimal,
        order_side: OrderSide = OrderSide.SELL,
        role: OrderRole = OrderRole.FORCED_CLOSE,
        size_precision: int = 0,
    ) -> OrderTicket:
        qty_obj = Quantity(quantity, precision=size_precision)
        order = self._factory.market(
            instrument_id=instrument_id,
            order_side=order_side,
            quantity=qty_obj,
            time_in_force=TimeInForce.DAY,
            reduce_only=True,
        )
        return OrderTicket(
            instrument_id=instrument_id,
            order=order,
            order_client_order_id=order.client_order_id,
            order_side=order_side,
            entry_order_type=OrderType.MARKET,
            time_in_force=TimeInForce.DAY,
            order_role=role,
            order_state=OrderState.CREATED,
            quantity=qty_obj,
            reduce_only=True,
            is_forced_close_order=(role == OrderRole.FORCED_CLOSE),
        )
