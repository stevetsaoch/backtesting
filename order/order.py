import enum
import datetime
import pandas as pd
from typing import Literal
from decimal import Decimal
from collections import defaultdict
from pydantic import BaseModel, model_serializer, ConfigDict, Field

from nautilus_trader.model.orders import Order
from nautilus_trader.model import InstrumentId, ClientOrderId, PositionId, Bar
from nautilus_trader.model.enums import OrderSide, OrderType, TimeInForce
from nautilus_trader.model.objects import Price, Quantity, Money

from protocols.provider import ClockProvider
from event.manager import EventManager
from event.schemas import (
    EventType,
    OpportunityDroppedPayload,
    OpportunityDropStage,
    OrderAcceptedPayload,
    OrderCanceledPayload,
    OrderCreatedPayload,
    OrderExpiredPayload,
    OrderFilledPayload,
    OrderPartiallyFilledPayload,
    OrderRejectedPayload,
    OrderSubmittedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
)


# model
class OrderState(str, enum.Enum):
    REQUEST = "request"
    VALIDATION_FAILED = "validation_failed"
    VALIDATION_SUCCESSED = "validation_succeed"
    CREATED = "created"
    ACCEPTED = "accepted"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    CANCELED = "canceled"
    FILLED = "filled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class OrderRole(str, enum.Enum):
    PARENT = "parent"
    CHILD = "child"
    FORCED_CLOSE = "forced_close"


class PositionState(str, enum.Enum):
    OPENED = "opened"
    CLOSED = "closed"


class OrderTicket(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    is_forced_close_order: bool = False
    # for event log
    # time
    order_created_at: datetime.datetime | None = None
    order_validation_failed_at: datetime.datetime | None = None
    order_validation_succeed_at: datetime.datetime | None = None
    order_accepted_at: datetime.datetime | None = None
    order_submitted_at: datetime.datetime | None = None
    order_rejected_at: datetime.datetime | None = None
    order_canceled_at: datetime.datetime | None = None
    order_expired_at: datetime.datetime | None = None
    order_filled_at: datetime.datetime | None = None
    # for event log
    trade_id: str | None = None
    order_state: OrderState = Field(default=OrderState.REQUEST)
    order_role: OrderRole | None = None
    order_client_order_id: ClientOrderId | None = None
    order_reference_price: Decimal | None = None
    order_risk_price: Decimal | None = None
    order_child_order_id: ClientOrderId | None = None
    order_parent_order_id: ClientOrderId | None = None
    order_filled_price_qty: list[tuple[Decimal, Decimal]] = Field(default_factory=list)
    order: Order | None = None
    # position
    position_id: PositionId | None = None
    position_state: PositionState | None = None
    position_opened_at: datetime.datetime | None = None
    position_closed_at: datetime.datetime | None = None
    position_realized_profit_and_loss: Decimal | None = None
    position_maximum_favorable_excursion: Decimal | None = None
    position_maximum_adverse_excursion: Decimal | None = None
    # cost
    cost: Decimal | None = None
    # for order factory
    instrument_id: InstrumentId | None = None
    order_side: OrderSide | None = None
    quantity: Quantity | None = None
    entry_order_type: OrderType | None = None
    entry_price: Price | None = None
    tp_price: Price | None = None
    trigger_price: Price | None = None
    sl_trigger_price: Price | None = None
    time_in_force: TimeInForce | None = None
    expire_time: datetime.datetime | None = None
    reduce_only: bool = False

    @model_serializer(mode="wrap")
    def convert_data_type(self, handler):
        data = handler(self)

        for k, v in data.items():
            if isinstance(v, datetime.datetime):
                data[k] = v
            elif isinstance(v, Decimal):
                data[k] = float(v)
            elif isinstance(v, Money):
                data[k] = v.as_decimal()
            elif isinstance(v, Price):
                data[k] = float(v)
            elif isinstance(v, Quantity):
                data[k] = float(v)
            elif isinstance(v, ClientOrderId):
                data[k] = str(v)
            elif isinstance(v, Order):
                data[k] = None
            elif isinstance(v, PositionId):
                data[k] = str(v)
            elif isinstance(v, InstrumentId):
                data[k] = str(v)
            elif isinstance(v, OrderType):
                if v == OrderType.MARKET:
                    data[k] = "market"
                elif v == OrderType.LIMIT:
                    data[k] = "limit"
                elif v == OrderType.STOP_LIMIT:
                    data[k] = "stop limit"
                elif v == OrderType.STOP_MARKET:
                    data[k] = "stop market"
                elif v == OrderType.MARKET_TO_LIMIT:
                    data[k] = "market to limit"
                elif v == OrderType.MARKET_IF_TOUCHED:
                    data[k] = "market if touch"
                elif v == OrderType.LIMIT_IF_TOUCHED:
                    data[k] = "limit if touch"
                elif v == OrderType.TRAILING_STOP_LIMIT:
                    data[k] = "trailing stop limit"
                elif v == OrderType.TRAILING_STOP_MARKET:
                    data[k] = "trailing stop market"
            elif isinstance(v, OrderSide):
                if v == OrderSide.BUY:
                    data[k] = "buy"
                elif v == OrderSide.SELL:
                    data[k] = "sell"
            elif isinstance(v, TimeInForce):
                if v == TimeInForce.DAY:
                    data[k] = "day order"
                elif v == TimeInForce.GTC:
                    data[k] = "good till canceled"
                elif v == TimeInForce.IOC:
                    data[k] = "immediate or cancel"
                elif v == TimeInForce.FOK:
                    data[k] = "fill or kill"
                elif v == TimeInForce.GTD:
                    data[k] = "good til date"
                elif v == TimeInForce.AT_THE_OPEN:
                    data[k] = "at the open"
                elif v == TimeInForce.AT_THE_CLOSE:
                    data[k] = "at the close"
        return data


class OrderTicketManager:
    def __init__(
        self,
        event_manager: EventManager,
        clock_provider: ClockProvider,
        order_ticket_book: dict[ClientOrderId, OrderTicket],
    ):
        self._books: dict[ClientOrderId, OrderTicket] = order_ticket_book
        self._instrument_ids: set[InstrumentId] = set()
        self._event_manager: EventManager = event_manager
        self._clock_provider: ClockProvider = clock_provider
        self._closed_position_count: int = 0

    @property
    def open_order_count(self):
        oot = 0
        for ot in self._books.values():
            if ot.order_state == OrderState.ACCEPTED:
                oot += 1

        return oot

    @property
    def closed_position_count(self) -> int:
        return self._closed_position_count

    def reset(self):
        if self._books:
            tickets = [ticket.model_dump() for ticket in self._books.values()]
            data = pd.DataFrame(tickets)
            ts = self._clock_provider.utc_now().replace(tzinfo=None)
            self._event_manager.save_reference(
                f"{ts.date().isoformat()}_order_tickets", data
            )

        # reset (preserve shared dict reference)
        self._books.clear()
        self._instrument_ids.clear()

    def get_tickets(self) -> dict[ClientOrderId, OrderTicket]:
        return self._books

    def get_ticket(self, client_order_id: ClientOrderId):
        return self._books.get(client_order_id)

    def get_tickets_with_specific_state(
        self, order_state: OrderState
    ) -> dict[ClientOrderId, OrderTicket]:
        r = {k: v for k, v in self._books.items() if v.order_state == order_state}
        return r

    def get_open_position_tickets_with_instrument_id(
        self, instrument_id: InstrumentId
    ) -> list[OrderTicket]:
        ots = []
        for ot in self._books.values():
            if (
                ot.instrument_id == instrument_id
                and ot.position_state == PositionState.OPENED
            ):

                ots.append(ot)
        return ots

    def get_child_order_ticket(
        self, client_order_id: ClientOrderId
    ) -> OrderTicket | None:
        ot = self._books.get(client_order_id)
        if ot is None or ot.order_role != OrderRole.PARENT:
            return None
        if ot.order_child_order_id is None:
            return None
        return self._books.get(ot.order_child_order_id)

    def register_ticket(
        self, client_order_id: ClientOrderId, order_ticket: OrderTicket
    ):
        self._books[client_order_id] = order_ticket
        if order_ticket.instrument_id is not None:
            self._instrument_ids.add(order_ticket.instrument_id)

        ts = self._clock_provider.utc_now().replace(tzinfo=None)
        qty = (
            order_ticket.quantity.as_decimal()
            if order_ticket.quantity is not None
            else Decimal("0")
        )
        price = (
            order_ticket.entry_price.as_decimal()
            if order_ticket.entry_price is not None
            else order_ticket.order_reference_price
        )
        trigger_px = (
            order_ticket.trigger_price.as_decimal()
            if order_ticket.trigger_price is not None
            else None
        )
        intended_risk: Decimal | None = None
        if (
            order_ticket.order_reference_price is not None
            and order_ticket.order_risk_price is not None
        ):
            intended_risk = (
                abs(order_ticket.order_reference_price - order_ticket.order_risk_price)
                * qty
            )

        self._event_manager.emit(
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=ts,
            bar_timestamp_utc=ts,
            symbol=(
                str(order_ticket.instrument_id)
                if order_ticket.instrument_id is not None
                else None
            ),
            trade_id=order_ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderCreatedPayload(
                order_role=(
                    order_ticket.order_role.value
                    if order_ticket.order_role is not None
                    else "unknown"
                ),
                order_side=(
                    order_ticket.order_side.name
                    if order_ticket.order_side is not None
                    else "UNKNOWN"
                ),
                order_type=(
                    order_ticket.entry_order_type.name
                    if order_ticket.entry_order_type is not None
                    else "UNKNOWN"
                ),
                quantity=qty,
                price=price,
                trigger_price=trigger_px,
                parent_order_id=(
                    str(order_ticket.order_parent_order_id)
                    if order_ticket.order_parent_order_id is not None
                    else None
                ),
                child_order_id=(
                    str(order_ticket.order_child_order_id)
                    if order_ticket.order_child_order_id is not None
                    else None
                ),
                is_forced_close=order_ticket.is_forced_close_order,
                intended_risk=intended_risk,
            ),
        )

    def update_on_post_validation_failed(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.VALIDATION_FAILED
        self._books[client_order_id].order_validation_failed_at = datetime

    def update_on_post_validation_succeed(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.VALIDATION_SUCCESSED
        self._books[client_order_id].order_validation_succeed_at = datetime

    def update_on_order_submitted(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        ticket = self._books[client_order_id]
        ticket.order_state = OrderState.SUBMITTED
        ticket.order_submitted_at = datetime

        self._event_manager.emit(
            event_type=EventType.ORDER_SUBMITTED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderSubmittedPayload(),
        )

    def update_on_order_accepted(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        venue_order_id: str | None = None,
    ):
        ticket = self._books[client_order_id]
        ticket.order_state = OrderState.ACCEPTED
        ticket.order_accepted_at = datetime

        self._event_manager.emit(
            event_type=EventType.ORDER_ACCEPTED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderAcceptedPayload(venue_order_id=venue_order_id),
        )

    def update_on_order_rejected(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        reason: str | None = None,
    ):
        ticket = self._books[client_order_id]
        ticket.order_state = OrderState.REJECTED
        ticket.order_rejected_at = datetime
        symbol_str = (
            str(ticket.instrument_id) if ticket.instrument_id is not None else None
        )

        self._event_manager.emit(
            event_type=EventType.ORDER_REJECTED,
            timestamp_utc=datetime,
            symbol=symbol_str,
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderRejectedPayload(reason=reason),
        )
        if ticket.order_role == OrderRole.PARENT and not ticket.is_forced_close_order:
            self._event_manager.emit(
                event_type=EventType.OPPORTUNITY_DROPPED,
                timestamp_utc=datetime,
                symbol=symbol_str,
                trade_id=ticket.trade_id,
                client_order_id=str(client_order_id),
                payload=OpportunityDroppedPayload(
                    stage=OpportunityDropStage.ORDER_REJECTED,
                    reasons=[reason] if reason else ["order_rejected"],
                ),
            )

    def update_on_order_canceled(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        reason: str | None = None,
    ):
        ticket = self._books[client_order_id]
        ticket.order_state = OrderState.CANCELED
        ticket.order_canceled_at = datetime

        self._event_manager.emit(
            event_type=EventType.ORDER_CANCELED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderCanceledPayload(reason=reason),
        )

    def update_on_order_expired(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        reason: str | None = None,
    ):
        ticket = self._books[client_order_id]
        ticket.order_state = OrderState.EXPIRED
        ticket.order_expired_at = datetime

        self._event_manager.emit(
            event_type=EventType.ORDER_EXPIRED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            payload=OrderExpiredPayload(reason=reason),
        )

    def update_on_order_filled(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        *,
        last_px: Decimal | None = None,
        last_qty: Decimal | None = None,
        commission: Decimal = Decimal("0"),
        is_partial: bool = False,
    ):
        ticket = self._books[client_order_id]
        if is_partial:
            ticket.order_state = OrderState.PARTIALLY_FILLED
        else:
            ticket.order_state = OrderState.FILLED
            ticket.order_filled_at = datetime

        px = last_px if last_px is not None else Decimal("0")
        qty = last_qty if last_qty is not None else Decimal("0")
        symbol_str = (
            str(ticket.instrument_id) if ticket.instrument_id is not None else None
        )

        if is_partial:
            self._event_manager.emit(
                event_type=EventType.ORDER_PARTIALLY_FILLED,
                timestamp_utc=datetime,
                symbol=symbol_str,
                trade_id=ticket.trade_id,
                client_order_id=str(client_order_id),
                payload=OrderPartiallyFilledPayload(
                    last_px=px,
                    last_qty=qty,
                    commission=commission,
                ),
            )
        else:
            avg_px: Decimal | None = None
            total_qty: Decimal | None = None
            if ticket.order_filled_price_qty:
                tot_q = sum(
                    (q for _, q in ticket.order_filled_price_qty), Decimal("0")
                )
                if tot_q > 0:
                    total_qty = tot_q
                    avg_px = (
                        sum(
                            (p * q for p, q in ticket.order_filled_price_qty),
                            Decimal("0"),
                        )
                        / tot_q
                    )
            self._event_manager.emit(
                event_type=EventType.ORDER_FILLED,
                timestamp_utc=datetime,
                symbol=symbol_str,
                trade_id=ticket.trade_id,
                client_order_id=str(client_order_id),
                payload=OrderFilledPayload(
                    last_px=px,
                    last_qty=qty,
                    avg_px=avg_px if avg_px is not None else (px if px > 0 else None),
                    total_qty=(
                        total_qty
                        if total_qty is not None
                        else (qty if qty > 0 else None)
                    ),
                    commission=commission,
                ),
            )

    def update_on_position_opened(
        self,
        client_order_id: ClientOrderId,
        position_id: PositionId,
        datetime: datetime.datetime,
        *,
        entry_px: Decimal | None = None,
        quantity: Decimal | None = None,
    ):
        ticket = self._books[client_order_id]
        ticket.position_state = PositionState.OPENED
        ticket.position_opened_at = datetime
        ticket.position_id = position_id

        side_str = (
            "LONG"
            if ticket.order_side == OrderSide.BUY
            else ("SHORT" if ticket.order_side == OrderSide.SELL else "UNKNOWN")
        )
        self._event_manager.emit(
            event_type=EventType.POSITION_OPENED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            position_id=str(position_id),
            payload=PositionOpenedPayload(
                opening_order_id=str(client_order_id),
                side=side_str,
                entry_px=entry_px,
                quantity=(
                    quantity
                    if quantity is not None
                    else (
                        ticket.quantity.as_decimal()
                        if ticket.quantity is not None
                        else None
                    )
                ),
                initial_stop_px=ticket.order_risk_price,
            ),
        )

    def update_on_position_closed(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
        *,
        closing_order_id: str | None = None,
        entry_px: Decimal | None = None,
        exit_px: Decimal | None = None,
        quantity: Decimal | None = None,
        realized_pnl: Decimal | None = None,
        exit_reason: str | None = None,
    ):
        ticket = self._books[client_order_id]
        already_closed = ticket.position_state == PositionState.CLOSED
        ticket.position_state = PositionState.CLOSED
        ticket.position_closed_at = datetime
        if not already_closed:
            self._closed_position_count += 1

        duration_s: float | None = None
        holding_days: int | None = None
        if ticket.position_opened_at is not None:
            delta = datetime - ticket.position_opened_at
            duration_s = delta.total_seconds()
            holding_days = delta.days

        resolved_pnl = (
            realized_pnl
            if realized_pnl is not None
            else ticket.position_realized_profit_and_loss
        )
        self._event_manager.emit(
            event_type=EventType.POSITION_CLOSED,
            timestamp_utc=datetime,
            symbol=(
                str(ticket.instrument_id) if ticket.instrument_id is not None else None
            ),
            trade_id=ticket.trade_id,
            client_order_id=str(client_order_id),
            position_id=(
                str(ticket.position_id) if ticket.position_id is not None else None
            ),
            payload=PositionClosedPayload(
                opening_order_id=str(client_order_id),
                closing_order_id=closing_order_id,
                entry_px=entry_px,
                exit_px=exit_px,
                quantity=(
                    quantity
                    if quantity is not None
                    else (
                        ticket.quantity.as_decimal()
                        if ticket.quantity is not None
                        else None
                    )
                ),
                realized_pnl=resolved_pnl,
                commission_total=ticket.cost,
                mae=ticket.position_maximum_adverse_excursion,
                mfe=ticket.position_maximum_favorable_excursion,
                exit_reason=exit_reason,
                duration_s=duration_s,
                holding_days=holding_days,
            ),
        )

    def update_order_filled_price_qty(
        self, client_order_id: ClientOrderId, qty: Quantity, price: Price
    ):
        self._books[client_order_id].order_filled_price_qty.append(
            (price.as_decimal(), qty.as_decimal())
        )

    def update_cost(self, client_order_id: ClientOrderId, cost: Money) -> None:
        cost_dec = cost.as_decimal()
        if self._books[client_order_id].cost is None:
            self._books[client_order_id].cost = cost_dec
        else:
            current_cost = self._books[client_order_id].cost
            assert current_cost is not None
            self._books[client_order_id].cost = current_cost + cost_dec

    def update_position_realized_profit_and_loss(
        self, client_order_id: ClientOrderId, realized_profit_and_loss: Money
    ) -> None:
        self._books[client_order_id].position_realized_profit_and_loss = (
            realized_profit_and_loss.as_decimal()
        )

    def update_mae_mfe(self, bars: list[Bar]) -> None:
        zero = Decimal("0")
        for bar in bars:
            if bar.bar_type.instrument_id not in self._instrument_ids:
                continue
            bar_low = bar.low.as_decimal()
            bar_high = bar.high.as_decimal()
            for v in self._books.values():
                if v.instrument_id != bar.bar_type.instrument_id:
                    continue
                if v.position_id is None:
                    continue
                if v.position_state != PositionState.OPENED:
                    continue
                if v.order_role != OrderRole.PARENT:
                    continue
                if v.is_forced_close_order:
                    continue

                if v.order_side == OrderSide.BUY:
                    tmp_mae = sum(
                        ((bar_low - fpq[0]) * fpq[1] for fpq in v.order_filled_price_qty),
                        start=zero,
                    )
                    tmp_mfe = sum(
                        ((bar_high - fpq[0]) * fpq[1] for fpq in v.order_filled_price_qty),
                        start=zero,
                    )
                elif v.order_side == OrderSide.SELL:
                    tmp_mfe = sum(
                        ((bar_low - fpq[0]) * fpq[1] for fpq in v.order_filled_price_qty),
                        start=zero,
                    ) * Decimal("-1")
                    tmp_mae = sum(
                        ((bar_high - fpq[0]) * fpq[1] for fpq in v.order_filled_price_qty),
                        start=zero,
                    ) * Decimal("-1")
                else:
                    continue

                if tmp_mfe > zero and (
                    v.position_maximum_favorable_excursion is None
                    or tmp_mfe > v.position_maximum_favorable_excursion
                ):
                    v.position_maximum_favorable_excursion = tmp_mfe

                if tmp_mae < zero and (
                    v.position_maximum_adverse_excursion is None
                    or tmp_mae < v.position_maximum_adverse_excursion
                ):
                    v.position_maximum_adverse_excursion = tmp_mae
