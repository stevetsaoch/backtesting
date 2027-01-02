from __future__ import annotations

import datetime
from typing import Protocol

from nautilus_trader.model import Bar, BarType, Currency, InstrumentId, Money, Price, Quantity
from nautilus_trader.model.enums import OrderSide, PositionSide, TimeInForce
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.model.orders import Order
from nautilus_trader.model.position import Position


class AccountInfoProvider(Protocol):
    def balance_total(self, currency: Currency) -> Money | None: ...


class ClockProvider(Protocol):
    def utc_now(self) -> datetime.datetime: ...


class OrderFactoryMethodProvider(Protocol):
    def market(
        self,
        instrument_id: InstrumentId,
        order_side: OrderSide,
        quantity: Quantity,
        time_in_force: TimeInForce,
        reduce_only: bool = False,
    ) -> Order: ...

    def stop_market(
        self,
        instrument_id: InstrumentId,
        order_side: OrderSide,
        quantity: Quantity,
        trigger_price: Price,
        time_in_force: TimeInForce,
        expire_time: datetime.datetime | None = None,
        reduce_only: bool = False,
    ) -> Order: ...

    def limit(
        self,
        instrument_id: InstrumentId,
        order_side: OrderSide,
        quantity: Quantity,
        price: Price,
        time_in_force: TimeInForce,
        reduce_only: bool = False,
    ) -> Order: ...


class CacheInfoProvider(Protocol):
    def bars(self, bar_type: BarType) -> list[Bar]: ...
    def instrument(self, instrument_id: InstrumentId) -> Instrument | None: ...
    def positions_open(
        self, side: PositionSide, instrument_id: InstrumentId | None = None
    ) -> list[Position]: ...
    def positions_closed(self) -> list[Position]: ...
    def orders_open(
        self, side: OrderSide, instrument_id: InstrumentId | None = None
    ) -> list[Order]: ...
    def orders_inflight(
        self, side: OrderSide | None = None, instrument_id: InstrumentId | None = None
    ) -> list[Order]: ...
