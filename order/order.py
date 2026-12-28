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
from event.schemas import Event, EventType, EventPayload


# model
class OrderState(str, enum.Enum):
    REQUEST = "request"
    VALIDATION_FAILED = "validation_failed"
    VALIDATION_SUCCESSED = "validation_succeed"
    CREATED = "created"
    ACCEPTED = "accepted"
    SUBMITTED = "submitted"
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


# event
class UpdateOnPostValidationFailedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_POST_VALIDATION_FAILED


class UpdateOnPostValidationSucceedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_POST_VALIDATION_SUCCEED


class RegisterOrderTicketEvent(Event):
    event_type: EventType = EventType.REGISTER_ORDER_TICKET


class UpdateOnOrderSubmittedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_SUBMITTED


class UpdateOnOrderAcceptedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_ACCEPTED


class UpdateOnOrderFilledEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_FILLED


class UpdateOnOrderPartiallyFilledEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_PARTIALLY_FILLED


class UpdateOnOrderModifiedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_MODIFIED


class UpdateOnOrderCanceledEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_CANCELED


class UpdateOnOrderRejectedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_REJECTED


class UpdateOnOrderExpiredEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_ORDER_EXPIRED


class UpdateOnPositionOpenedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_POSITION_OPENED


class UpdateOnPositionClosedEvent(Event):
    event_type: EventType = EventType.UPDATE_ON_POSITION_CLOSED


class RecordOrderTicketEvent(Event):
    event_type: EventType = EventType.RECORD_ORDER_TICKET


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

    @property
    def open_order_count(self):
        oot = 0
        for ot in self._books.values():
            if ot.order_state == OrderState.ACCEPTED:
                oot += 1

        return oot

    def reset(self):
        # event
        tickets = [ticket.model_dump() for ticket in self._books.values()]
        data = pd.DataFrame(tickets)
        file_name = "order_tickets"
        event = RecordOrderTicketEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(reference_data=data, reference_file_name=file_name),
        )
        self._event_manager.add(event)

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
        self._instrument_ids.add(order_ticket.instrument_id)
        # event
        event = RegisterOrderTicketEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result=order_ticket.model_dump()),
        )
        self._event_manager.add(event)

    def update_on_post_validation_failed(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.VALIDATION_FAILED
        self._books[client_order_id].order_validation_failed_at = datetime

        # event
        event = UpdateOnPostValidationFailedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(
                result={str(client_order_id): OrderState.VALIDATION_FAILED}
            ),
        )
        self._event_manager.add(event)

    def update_on_post_validation_succeed(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.VALIDATION_SUCCESSED
        self._books[client_order_id].order_validation_succeed_at = datetime

        # event
        event = UpdateOnPostValidationSucceedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(
                result={str(client_order_id): OrderState.VALIDATION_SUCCESSED}
            ),
        )
        self._event_manager.add(event)

    def update_on_order_submitted(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.SUBMITTED
        self._books[client_order_id].order_submitted_at = datetime

        # event
        event = UpdateOnOrderSubmittedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.SUBMITTED}),
        )
        self._event_manager.add(event)

    def update_on_order_accepted(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.ACCEPTED
        self._books[client_order_id].order_accepted_at = datetime

        # event
        event = UpdateOnOrderAcceptedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.ACCEPTED}),
        )
        self._event_manager.add(event)

    def update_on_order_rejected(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.REJECTED
        self._books[client_order_id].order_rejected_at = datetime

        # event
        event = UpdateOnOrderRejectedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.REJECTED}),
        )
        self._event_manager.add(event)

    def update_on_order_canceled(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.CANCELED
        self._books[client_order_id].order_canceled_at = datetime

        # event
        event = UpdateOnOrderCanceledEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.CANCELED}),
        )
        self._event_manager.add(event)

    def update_on_order_expired(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.EXPIRED
        self._books[client_order_id].order_expired_at = datetime

        # event
        event = UpdateOnOrderExpiredEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.EXPIRED}),
        )
        self._event_manager.add(event)

    def update_on_order_filled(
        self, client_order_id: ClientOrderId, datetime: datetime.datetime
    ):
        self._books[client_order_id].order_state = OrderState.FILLED
        self._books[client_order_id].order_filled_at = datetime

        # event
        event = UpdateOnOrderFilledEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): OrderState.FILLED}),
        )
        self._event_manager.add(event)

    def update_on_position_opened(
        self,
        client_order_id: ClientOrderId,
        position_id: PositionId,
        datetime: datetime.datetime,
    ):
        self._books[client_order_id].position_state = PositionState.OPENED
        self._books[client_order_id].position_opened_at = datetime
        self._books[client_order_id].position_id = position_id

        # event
        event = UpdateOnPositionOpenedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): PositionState.OPENED}),
        )
        self._event_manager.add(event)

    def update_on_position_closed(
        self,
        client_order_id: ClientOrderId,
        datetime: datetime.datetime,
    ):
        self._books[client_order_id].position_state = PositionState.CLOSED
        self._books[client_order_id].position_closed_at = datetime

        # event
        event = UpdateOnPositionClosedEvent(
            created_at=self._clock_provider.utc_now().replace(tzinfo=None),
            payload=EventPayload(result={str(client_order_id): PositionState.CLOSED}),
        )
        self._event_manager.add(event)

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
