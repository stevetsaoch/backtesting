from __future__ import annotations

import datetime
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from nautilus_trader.model import (
    Bar,
    BarType,
    ClientOrderId,
    Currency,
    InstrumentId,
    Money,
    PositionId,
    Price,
    Quantity,
)
from nautilus_trader.model.enums import OrderSide, OrderStatus, PositionSide
from nautilus_trader.model.orders import Order

from event.schemas import EventType, OpportunityDroppedPayload, OpportunityDropStage
from order.composer import ORBOrderTicketComposer
from order.helpers import (
    get_intraday_realized_profit,
    get_intraday_unrealized_profit,
    get_last_bar,
)
from order.order import OrderRole, OrderState, OrderTicket, OrderTicketManager, PositionState
from order.validator import ORBLongOrderValidator
from strategy.base import BaseCustomStrategy
from tests.backtesting.test_session_alignment import (
    _FakeClock,
    _FakeEventManager,
    _make_cal_service,
    _make_trading_rule,
)


def _make_bar(
    symbol: str,
    *,
    o: float,
    h: float,
    l: float,
    c: float,
    v: float = 100.0,
    ts_utc: datetime.datetime | None = None,
) -> Bar:
    dt = ts_utc or datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC)
    ns = int(dt.timestamp() * 1_000_000_000)
    return Bar(
        bar_type=BarType.from_str(f"{symbol}.SIM-1-MINUTE-LAST-EXTERNAL"),
        open=Price.from_str(f"{o:.2f}"),
        high=Price.from_str(f"{h:.2f}"),
        low=Price.from_str(f"{l:.2f}"),
        close=Price.from_str(f"{c:.2f}"),
        volume=Quantity.from_str(f"{v:.0f}"),
        ts_event=ns,
        ts_init=ns,
    )


def _make_composer(
    *,
    cache: object,
    info_provider: object | None = None,
    clock: _FakeClock | None = None,
    event_manager: _FakeEventManager | None = None,
    order_factory: object | None = None,
    tradable_balance: Decimal = Decimal("10000"),
    order_value_maximum: Decimal = Decimal("10000"),
    stop_price_buffer: Decimal = Decimal("0"),
    order_size_multiplier_trigger_minimum: Decimal = Decimal("10000"),
) -> ORBOrderTicketComposer:
    rule = _make_trading_rule()
    rule.risk_rule.tradable_balance = tradable_balance
    rule.order_rule.order_value_maximum = order_value_maximum
    rule.order_rule.stop_price_buffer = stop_price_buffer
    rule.order_rule.order_size_multiplier_trigger_minimum = (
        order_size_multiplier_trigger_minimum
    )
    return ORBOrderTicketComposer(
        trading_rule=rule,
        info_provider=info_provider or SimpleNamespace(
            get_snapshot_intraday_low=lambda _iid: Decimal("99.00"),
            get_snapshot_intraday_high=lambda _iid: Decimal("101.00"),
        ),  # type: ignore[arg-type]
        clock_provider=clock or _FakeClock(
            datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC)
        ),  # type: ignore[arg-type]
        order_factory_method_provider=order_factory or MagicMock(),  # type: ignore[arg-type]
        cache_info_provider=cache,  # type: ignore[arg-type]
        event_manager=event_manager or _FakeEventManager(),  # type: ignore[arg-type]
        calendar_service=_make_cal_service(),
    )


class TestOrderSizingAndDeployedBalance(unittest.TestCase):
    def test_deployed_balance_sums_across_all_instruments_and_prices_inflight_with_own_bar(
        self,
    ) -> None:
        aapl = InstrumentId.from_str("AAPL.SIM")
        msft = InstrumentId.from_str("MSFT.SIM")
        nvda = InstrumentId.from_str("NVDA.SIM")
        missing = InstrumentId.from_str("MISS.SIM")

        bars_by_symbol = {
            str(aapl): [_make_bar("AAPL", o=100, h=102, l=98, c=100)],  # mid = 100
            str(msft): [_make_bar("MSFT", o=400, h=404, l=396, c=400)],  # mid = 400
            str(nvda): [_make_bar("NVDA", o=200, h=202, l=198, c=200)],  # mid = 200
        }
        seen_pos_instrument_ids: list[InstrumentId | None] = []
        seen_ord_instrument_ids: list[InstrumentId | None] = []

        def positions_open(
            side: PositionSide, instrument_id: InstrumentId | None = None
        ) -> list[object]:
            seen_pos_instrument_ids.append(instrument_id)
            return [
                SimpleNamespace(
                    instrument_id=msft,
                    avg_px_open=200.0,
                    quantity=Quantity.from_int(10),
                ),  # 2000
                SimpleNamespace(
                    instrument_id=aapl,
                    avg_px_open=50.0,
                    quantity=Quantity.from_int(20),
                ),  # 1000
            ]

        def orders_open(
            side: OrderSide, instrument_id: InstrumentId | None = None
        ) -> list[object]:
            seen_ord_instrument_ids.append(instrument_id)
            return [
                SimpleNamespace(instrument_id=nvda, quantity=Quantity.from_int(5)),  # 5 * 200 = 1000
            ]

        def orders_inflight(
            side: OrderSide | None = None, instrument_id: InstrumentId | None = None
        ) -> list[object]:
            return [
                SimpleNamespace(instrument_id=msft, quantity=Quantity.from_int(2)),  # 2 * 400 = 800
                SimpleNamespace(instrument_id=missing, quantity=Quantity.from_int(3)),  # skipped safely
            ]

        cache = SimpleNamespace(
            bars=lambda bt: bars_by_symbol.get(str(bt.instrument_id), []),
            positions_open=positions_open,
            orders_open=orders_open,
            orders_inflight=orders_inflight,
            positions_closed=lambda: [],
        )
        composer = _make_composer(cache=cache, tradable_balance=Decimal("10000"))

        deployed = composer._get_deployed_balance()
        # 2000 (MSFT pos) + 1000 (AAPL pos) + 1000 (NVDA open @ 200) + 800 (MSFT inflight @ 400)
        self.assertEqual(deployed, Decimal("4800"))
        self.assertEqual(seen_pos_instrument_ids, [None])
        self.assertEqual(seen_ord_instrument_ids, [None])

        # Budget reflects portfolio-wide deployed balance (10000 - 4800 = 5200)
        self.assertEqual(composer._calculate_budget(aapl), Decimal("5200"))

    def test_calculate_quantity_returns_none_when_qty_rounds_to_zero(self) -> None:
        aapl = InstrumentId.from_str("AAPL.SIM")
        make_qty_mock = MagicMock()
        instrument = SimpleNamespace(
            make_qty=make_qty_mock,
            make_price=lambda p: Price.from_str(f"{Decimal(p):.2f}"),
        )
        cache = SimpleNamespace(
            bars=lambda bt: [_make_bar("AAPL", o=500, h=505, l=495, c=500)],
            instrument=lambda _iid: instrument,
            positions_open=lambda side, instrument_id=None: [],
            orders_open=lambda side, instrument_id=None: [],
            orders_inflight=lambda: [],
            positions_closed=lambda: [],
        )
        fake_em = _FakeEventManager()
        composer = _make_composer(
            cache=cache,
            info_provider=SimpleNamespace(
                get_snapshot_intraday_low=lambda _iid: Decimal("490.00"),
                get_snapshot_intraday_high=lambda _iid: Decimal("510.00"),
            ),
            event_manager=fake_em,
            tradable_balance=Decimal("400"),  # < 1 share at $500 -> int(0.8) == 0
            order_value_maximum=Decimal("400"),
        )

        self.assertIsNone(composer._calculate_quantity(aapl))
        make_qty_mock.assert_not_called()

        composer.compose([aapl])
        self.assertEqual(len(composer.order_ticket_groups), 0)
        dropped = [e for e in fake_em.events if e["event_type"] == EventType.OPPORTUNITY_DROPPED]
        self.assertEqual(len(dropped), 1)
        payload = dropped[0]["payload"]
        assert isinstance(payload, OpportunityDroppedPayload)
        self.assertEqual(payload.stage, OpportunityDropStage.SIZING_ZERO)

    def test_calculate_quantity_returns_none_when_bar_missing_or_risk_non_positive(
        self,
    ) -> None:
        aapl = InstrumentId.from_str("AAPL.SIM")
        empty_cache = SimpleNamespace(
            bars=lambda _bt: [],
            instrument=lambda _iid: SimpleNamespace(make_qty=MagicMock()),
        )
        composer_empty = _make_composer(cache=empty_cache)
        self.assertIsNone(composer_empty._calculate_quantity(aapl))

        flat_cache = SimpleNamespace(
            bars=lambda _bt: [_make_bar("AAPL", o=100, h=101, l=99, c=99)],
            instrument=lambda _iid: SimpleNamespace(make_qty=MagicMock()),
        )
        composer_flat = _make_composer(
            cache=flat_cache,
            info_provider=SimpleNamespace(
                get_snapshot_intraday_low=lambda _iid: Decimal("100.00"),
                get_snapshot_intraday_high=lambda _iid: Decimal("102.00"),
            ),
        )
        self.assertIsNone(composer_flat._calculate_quantity(aapl))


class TestPartialFillAndMaeMfe(unittest.TestCase):
    def test_update_on_order_filled_sets_partially_filled_state(self) -> None:
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        fake_em = _FakeEventManager()
        otm = OrderTicketManager(
            event_manager=fake_em,  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book={},
        )
        aapl = InstrumentId.from_str("AAPL.SIM")
        cid = ClientOrderId("O-PARENT")
        ticket = OrderTicket(
            order_client_order_id=cid,
            instrument_id=aapl,
            order_role=OrderRole.PARENT,
            order_side=OrderSide.BUY,
            quantity=Quantity.from_int(100),
        )
        otm.register_ticket(cid, ticket)

        t1 = datetime.datetime(2025, 1, 15, 15, 1)
        otm.update_order_filled_price_qty(cid, Quantity.from_int(40), Price.from_str("100.00"))
        otm.update_on_order_filled(
            cid,
            t1,
            last_px=Decimal("100.00"),
            last_qty=Decimal("40"),
            is_partial=True,
        )
        self.assertEqual(ticket.order_state, OrderState.PARTIALLY_FILLED)
        self.assertIsNone(ticket.order_filled_at)
        self.assertEqual(fake_em.events[-1]["event_type"], EventType.ORDER_PARTIALLY_FILLED)

        t2 = datetime.datetime(2025, 1, 15, 15, 2)
        otm.update_order_filled_price_qty(cid, Quantity.from_int(60), Price.from_str("101.00"))
        otm.update_on_order_filled(
            cid,
            t2,
            last_px=Decimal("101.00"),
            last_qty=Decimal("60"),
            is_partial=False,
        )
        self.assertEqual(ticket.order_state, OrderState.FILLED)
        self.assertEqual(ticket.order_filled_at, t2)
        self.assertEqual(fake_em.events[-1]["event_type"], EventType.ORDER_FILLED)

    def test_on_order_filled_defers_child_stop_until_parent_fully_filled(self) -> None:
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        fake_em = _FakeEventManager()
        otm = OrderTicketManager(
            event_manager=fake_em,  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book={},
        )
        aapl = InstrumentId.from_str("AAPL.SIM")
        p_cid = ClientOrderId("O-P")
        c_cid = ClientOrderId("O-C")
        child_order = MagicMock(spec=Order)
        parent_ticket = OrderTicket(
            order_client_order_id=p_cid,
            order_child_order_id=c_cid,
            instrument_id=aapl,
            order_role=OrderRole.PARENT,
            order_side=OrderSide.BUY,
            quantity=Quantity.from_int(100),
            order_state=OrderState.ACCEPTED,
        )
        child_ticket = OrderTicket(
            order_client_order_id=c_cid,
            order_parent_order_id=p_cid,
            instrument_id=aapl,
            order_role=OrderRole.CHILD,
            order_side=OrderSide.SELL,
            quantity=Quantity.from_int(100),
            order_state=OrderState.CREATED,
            order=child_order,
        )
        otm.register_ticket(p_cid, parent_ticket)
        otm.register_ticket(c_cid, child_ticket)

        cached_order = SimpleNamespace(status=OrderStatus.PARTIALLY_FILLED)
        fake_strategy = SimpleNamespace(
            clock=clock,
            cache=SimpleNamespace(order=lambda _cid: cached_order),
            _order_ticket_manager=otm,
            submit_order=MagicMock(),
        )
        usd = Currency.from_str("USD")
        ev1 = SimpleNamespace(
            client_order_id=p_cid,
            last_qty=Quantity.from_int(40),
            last_px=Price.from_str("100.00"),
            commission=Money(Decimal("1.00"), usd),
        )
        BaseCustomStrategy.on_order_filled(fake_strategy, ev1)  # type: ignore[arg-type]
        self.assertEqual(parent_ticket.order_state, OrderState.PARTIALLY_FILLED)
        fake_strategy.submit_order.assert_not_called()

        # Final fill completes the parent order -> child stop order is now submitted once.
        cached_order.status = OrderStatus.FILLED
        ev2 = SimpleNamespace(
            client_order_id=p_cid,
            last_qty=Quantity.from_int(60),
            last_px=Price.from_str("101.00"),
            commission=Money(Decimal("1.00"), usd),
        )
        BaseCustomStrategy.on_order_filled(fake_strategy, ev2)  # type: ignore[arg-type]
        self.assertEqual(parent_ticket.order_state, OrderState.FILLED)
        fake_strategy.submit_order.assert_called_once_with(child_order)

    def test_update_mae_mfe_skips_closed_positions_even_with_position_id(self) -> None:
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        otm = OrderTicketManager(
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book={},
        )
        aapl = InstrumentId.from_str("AAPL.SIM")
        cid = ClientOrderId("O-1")
        ticket = OrderTicket(
            order_client_order_id=cid,
            instrument_id=aapl,
            order_role=OrderRole.PARENT,
            order_side=OrderSide.BUY,
            position_id=PositionId("P-1"),
            position_state=PositionState.OPENED,
            order_filled_price_qty=[(Decimal("100"), Decimal("10"))],
        )
        otm.register_ticket(cid, ticket)

        otm.update_mae_mfe([_make_bar("AAPL", o=100, h=105, l=97, c=101)])
        self.assertEqual(ticket.position_maximum_favorable_excursion, Decimal("50"))
        self.assertEqual(ticket.position_maximum_adverse_excursion, Decimal("-30"))

        # Mark position closed while keeping position_id intact.
        otm.update_on_position_closed(cid, datetime.datetime(2025, 1, 15, 15, 30))
        self.assertIsNotNone(ticket.position_id)
        self.assertEqual(ticket.position_state, PositionState.CLOSED)

        # Extreme bar after exit must NOT corrupt MAE/MFE.
        otm.update_mae_mfe([_make_bar("AAPL", o=100, h=200, l=10, c=100)])
        self.assertEqual(ticket.position_maximum_favorable_excursion, Decimal("50"))
        self.assertEqual(ticket.position_maximum_adverse_excursion, Decimal("-30"))

    def test_update_mae_mfe_skips_none_position_state(self) -> None:
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        otm = OrderTicketManager(
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book={},
        )
        aapl = InstrumentId.from_str("AAPL.SIM")
        cid = ClientOrderId("O-2")
        ticket = OrderTicket(
            order_client_order_id=cid,
            instrument_id=aapl,
            order_role=OrderRole.PARENT,
            order_side=OrderSide.BUY,
            position_id=PositionId("P-2"),
            position_state=None,
            order_filled_price_qty=[(Decimal("100"), Decimal("10"))],
        )
        otm.register_ticket(cid, ticket)
        otm.update_mae_mfe([_make_bar("AAPL", o=100, h=150, l=50, c=100)])
        self.assertIsNone(ticket.position_maximum_favorable_excursion)
        self.assertIsNone(ticket.position_maximum_adverse_excursion)


class TestSharedOrderHelpers(unittest.TestCase):
    def test_get_last_bar_guards_empty_bars_for_composer_and_validator(self) -> None:
        aapl = InstrumentId.from_str("AAPL.SIM")
        rule = _make_trading_rule()
        empty_cache = SimpleNamespace(bars=lambda _bt: [])

        self.assertIsNone(get_last_bar(empty_cache, rule, aapl))  # type: ignore[arg-type]

        composer = _make_composer(cache=empty_cache)
        self.assertIsNone(composer._get_last_bar(aapl))

        validator = ORBLongOrderValidator(
            trading_rule=rule,
            cache_info_provider=empty_cache,  # type: ignore[arg-type]
            clock_provider=_FakeClock(
                datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC)
            ),  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=_make_cal_service(),
        )
        self.assertIsNone(validator._get_last_bar(aapl))

    def test_intraday_profit_helpers_skip_missing_bars_and_filter_utc_date(self) -> None:
        aapl = InstrumentId.from_str("AAPL.SIM")
        rule = _make_trading_rule()
        usd = Currency.from_str("USD")
        ts_today = int(
            datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC).timestamp() * 1e9
        )
        ts_yesterday = int(
            datetime.datetime(2025, 1, 14, 15, 0, tzinfo=datetime.UTC).timestamp() * 1e9
        )

        pos_today_open = SimpleNamespace(
            instrument_id=aapl,
            ts_opened=ts_today,
            unrealized_pnl=lambda _px: Money(Decimal("25.00"), usd),
        )
        pos_today_closed = SimpleNamespace(
            ts_closed=ts_today,
            realized_pnl=Money(Decimal("100.00"), usd),
        )
        pos_yesterday_closed = SimpleNamespace(
            ts_closed=ts_yesterday,
            realized_pnl=Money(Decimal("999.00"), usd),
        )
        empty_cache = SimpleNamespace(
            bars=lambda _bt: [],
            positions_open=lambda side: [pos_today_open],
            positions_closed=lambda: [pos_today_closed, pos_yesterday_closed],
        )
        today = datetime.date(2025, 1, 15)
        self.assertEqual(get_intraday_realized_profit(empty_cache, today), Decimal("100.00"))  # type: ignore[arg-type]
        self.assertEqual(
            get_intraday_unrealized_profit(empty_cache, rule, PositionSide.LONG, today),  # type: ignore[arg-type]
            Decimal("0"),
        )


if __name__ == "__main__":
    unittest.main()
