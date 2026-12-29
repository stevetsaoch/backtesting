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
from nautilus_trader.model.enums import BarAggregation, OrderSide

from fee.fee import IbkrTieredFeeConfig, IbkrTieredFeeModel
from indicator.field import (
    IntradayAmplitudeField,
    IntradayHighField,
    IntradayHighUpdatedAtField,
    IntradayLowField,
    IntradayLowUpdatedAtField,
    IntradayOpenField,
)
from order.order import OrderRole, OrderTicket, OrderTicketManager, PositionState
from order.validator import ORBLongOrderValidator
from position.evaluator import ORBPositionEvaluator
from schemas import Operator
from tests.backtesting.test_session_alignment import (
    _FakeClock,
    _FakeEventManager,
    _make_cal_service,
    _make_trading_rule,
)
from trading_rule.manager import ORBTradingRuleManager, compute_estimated_trade_cost
from trading_signal.factor import (
    CLVFactor,
    OneHourNoNewHigh,
    TwoBarHigherCloseFactor,
)
from trading_signal.manager import ORBSignalManager
from candidate.schemas import (
    PercentileRankingConfig,
    TieBreakingMethod,
    ZScoreRankingConfig,
)
from trading_signal.schemas import (
    AggregationMethod,
    FactorConfig,
    FactorRankingConfigs,
    SignalMeta,
)
from trading_signal.signal import ORBEntrySignal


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


def _dummy_ranking() -> FactorRankingConfigs:
    return FactorRankingConfigs(
        percentile=PercentileRankingConfig(
            tie_breaking_method=TieBreakingMethod.MINIMUM, ascending=True
        ),
        zscore=ZScoreRankingConfig(ascending=True),
    )


class TestTradingEngineFixes(unittest.TestCase):
    def test_signal_manager_routes_exit_signals_to_matching_instrument(self) -> None:
        meta = SignalMeta(
            name="orb_exit_signal",
            factor_configs=[
                FactorConfig(
                    name="one_hour_no_new_high",
                    operator=Operator.GT,
                    threshold=0.0,
                    bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
                    ascending=True,
                    ranking_config=_dummy_ranking(),
                    bar_buffer_size=1,
                )
            ],
            internal_aggregation_method=AggregationMethod.MINIMUM,
            is_entry_signal=False,
            is_exit_signal=True,
        )
        mgr = ORBSignalManager([meta])
        aapl = InstrumentId.from_str("AAPL.SIM")
        cid = ClientOrderId("O-1")
        t0 = datetime.datetime(2025, 1, 15, 15, 0)
        mgr.register_exit_signal(cid, aapl, established_at=t0)

        # Bar for MSFT must NOT update AAPL's exit signal
        mgr.update_signals(
            [_make_bar("MSFT", o=10, h=11, l=9, c=10, ts_utc=datetime.datetime(2025, 1, 15, 17, 0, tzinfo=datetime.UTC))]
        )
        self.assertFalse(mgr.exit_signal_map[cid].signals[0].signal)

        # Bar for AAPL >1h later with no new high triggers exit signal (naive vs aware UTC works!)
        mgr.update_signals(
            [_make_bar("AAPL", o=10, h=10.5, l=9.5, c=10, ts_utc=datetime.datetime(2025, 1, 15, 15, 1, tzinfo=datetime.UTC))]
        )
        mgr.update_signals(
            [_make_bar("AAPL", o=10, h=10.2, l=9.5, c=10, ts_utc=datetime.datetime(2025, 1, 15, 16, 5, tzinfo=datetime.UTC))]
        )
        self.assertTrue(mgr.exit_signal_map[cid].signals[0].signal)

    def test_factors_and_orb_entry_signal_condition(self) -> None:
        clv = CLVFactor(
            "clv",
            operator=Operator.GT,
            threshold=0.5,
            bar_buffer_size=1,
            bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
            established_at=datetime.datetime(2025, 1, 15, 15, 0),
        )
        # Flat bar high == low does not raise ZeroDivisionError
        clv.update(_make_bar("AAPL", o=10, h=10, l=10, c=10))
        self.assertEqual(clv.value, 0.0)
        # Close at high -> CLV = +1.0 (uses latest bar, not bar[0])
        clv.update(_make_bar("AAPL", o=10, h=12, l=10, c=12))
        self.assertAlmostEqual(clv.value, 1.0)
        self.assertTrue(clv.signal)

        tbhc = TwoBarHigherCloseFactor(
            "two_bar_higher_close",
            operator=Operator.GT,
            threshold=0.0,
            bar_buffer_size=2,
            bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
            established_at=datetime.datetime(2025, 1, 15, 15, 0),
        )
        tbhc.update(_make_bar("AAPL", o=10, h=11, l=9, c=10))
        self.assertFalse(tbhc.signal)
        tbhc.update(_make_bar("AAPL", o=10, h=12, l=10, c=11))
        self.assertTrue(tbhc.signal)

        # OneHourNoNewHigh.value before any update does not crash on None
        nh = OneHourNoNewHigh(
            "one_hour_no_new_high",
            operator=Operator.GT,
            threshold=0.0,
            bar_buffer_size=1,
            bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
            established_at=datetime.datetime(2025, 1, 15, 15, 0),
        )
        self.assertIsNone(nh.value["current_datetime"])

        # ORBEntrySignal.condition returns populated dict
        sig = ORBEntrySignal(
            name="orb_entry_signal",
            factor_configs=[
                FactorConfig(
                    name="clv",
                    operator=Operator.GT,
                    threshold=0.7,
                    bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
                    ascending=True,
                    ranking_config=_dummy_ranking(),
                    bar_buffer_size=1,
                )
            ],
            is_entry_signal=True,
            is_exit_signal=False,
            established_at=datetime.datetime(2025, 1, 15, 15, 0),
        )
        self.assertIn("clv", sig.condition)

    def test_order_ticket_manager_reset_mae_mfe_and_cost(self) -> None:
        shared_book: dict[ClientOrderId, OrderTicket] = {}
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        otm = OrderTicketManager(
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book=shared_book,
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

        # Bar for MSFT followed by bar for AAPL: unmatched MSFT must continue, not return!
        # AAPL bar has high=105 (+50 MFE) AND low=97 (-30 MAE) -> both must update!
        otm.update_mae_mfe(
            [
                _make_bar("MSFT", o=50, h=51, l=49, c=50),
                _make_bar("AAPL", o=100, h=105, l=97, c=101),
            ]
        )
        self.assertEqual(ticket.position_maximum_favorable_excursion, Decimal("50"))
        self.assertEqual(ticket.position_maximum_adverse_excursion, Decimal("-30"))

        # update_cost stores Decimal
        otm.update_cost(cid, Money(Decimal("1.50"), Currency.from_str("USD")))
        self.assertEqual(ticket.cost, Decimal("1.50"))

        # reset preserves shared_book dict identity
        otm.reset()
        self.assertIs(otm.get_tickets(), shared_book)
        self.assertEqual(len(shared_book), 0)

    def test_validator_allows_large_profit_and_blocks_large_loss(self) -> None:
        rule = _make_trading_rule()  # intraday_loss_maximum = 2000
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 16, 0, tzinfo=datetime.UTC))
        iid = InstrumentId.from_str("AAPL.SIM")
        usd = Currency.from_str("USD")
        ts_closed = int(datetime.datetime(2025, 1, 15, 15, 30, tzinfo=datetime.UTC).timestamp() * 1e9)

        # Large profit (+5000) must PASS validation
        pos_profit = SimpleNamespace(ts_closed=ts_closed, realized_pnl=Money(Decimal("5000"), usd))
        cache_profit = SimpleNamespace(
            positions_closed=lambda: [pos_profit],
            positions_open=lambda **kw: [],
        )
        v_profit = ORBLongOrderValidator(
            trading_rule=rule,
            cache_info_provider=cache_profit,  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=_make_cal_service(),
        )
        self.assertTrue(v_profit._validate_intraday_profit_and_loss(iid))

        # Large loss (-2500) must FAIL validation
        pos_loss = SimpleNamespace(ts_closed=ts_closed, realized_pnl=Money(Decimal("-2500"), usd))
        cache_loss = SimpleNamespace(
            positions_closed=lambda: [pos_loss],
            positions_open=lambda **kw: [],
        )
        v_loss = ORBLongOrderValidator(
            trading_rule=rule,
            cache_info_provider=cache_loss,  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=_make_cal_service(),
        )
        self.assertFalse(v_loss._validate_intraday_profit_and_loss(iid))

        # Empty instrument_ids list does not raise IndexError
        v_loss.pre_order_validate([])

    def test_fee_model_and_trading_rule_manager_cost(self) -> None:
        model = IbkrTieredFeeModel(IbkrTieredFeeConfig())
        inst = SimpleNamespace(quote_currency=Currency.from_str("USD"))
        # Tiny $50 order -> 1% cap ($0.50) overrides $1.00 min
        fee_tiny = model.get_commission(None, Quantity.from_int(5), Price.from_str("10.00"), inst)
        self.assertEqual(fee_tiny.as_decimal(), Decimal("0.50"))
        # Medium 500 shares @ $50 ($25k) -> $2.50 share fee (between $1 min and $250 cap)
        fee_med = model.get_commission(None, Quantity.from_int(500), Price.from_str("50.00"), inst)
        self.assertEqual(fee_med.as_decimal(), Decimal("2.50"))

        # TradingRuleManager.update uses corrected fee formula & updates trigger_minimum
        rule = _make_trading_rule()
        acct = SimpleNamespace(balance_total=lambda cur: Money(Decimal("200000"), cur))
        trm = ORBTradingRuleManager(rule, acct)  # type: ignore[arg-type]
        trm.update()
        expected_cost = compute_estimated_trade_cost(
            order_value_maximum=rule.order_rule.order_value_maximum,
            target_profit_minimum=rule.risk_rule.target_profit_minimum,
            fee_per_share=rule.fee_model_info.fee_per_share,
            minimum_fee_per_order=rule.fee_model_info.minimum_fee_per_order,
            maximum_fee_ratio_per_order=rule.fee_model_info.maximum_fee_ratio_per_order,
        )
        self.assertEqual(rule.risk_rule.cost_estimated_per_trade, expected_cost)
        self.assertEqual(
            rule.order_rule.order_size_multiplier_trigger_minimum,
            rule.risk_rule.intraday_loss_maximum
            * rule.order_rule.order_size_multiplier_trigger_loss_ratio,
        )

    def test_indicator_fields_reset_and_zero_guard(self) -> None:
        hi = IntradayHighField(f"1-{BarAggregation.MINUTE}", None)
        lo = IntradayLowField(f"1-{BarAggregation.MINUTE}", None)
        op = IntradayOpenField(f"1-{BarAggregation.MINUTE}", None)
        hi_at = IntradayHighUpdatedAtField(hi, f"1-{BarAggregation.MINUTE}", None)
        lo_at = IntradayLowUpdatedAtField(lo, f"1-{BarAggregation.MINUTE}", None)
        amp = IntradayAmplitudeField(hi, op, lo, f"1-{BarAggregation.MINUTE}", None)

        # Before open is set, amplitude safely returns None without ZeroDivisionError
        bar1 = _make_bar("AAPL", o=100, h=105, l=98, c=102)
        self.assertIsNone(amp.update(bar1))
        op.update(bar1)
        hi.update(bar1)
        lo.update(bar1)
        hi_at.update(bar1)
        lo_at.update(bar1)
        self.assertAlmostEqual(amp.update(bar1) or 0.0, 0.07)

        # Reset clears _last_value so identical price next day still updates timestamp
        hi_at.reset()
        lo_at.reset()
        self.assertIsNone(hi_at.value)
        self.assertIsNone(lo_at.value)
        self.assertIsNotNone(hi_at.update(bar1))
        self.assertIsNotNone(lo_at.update(bar1))

    def test_position_evaluator_continues_past_none_exit_signals(self) -> None:
        rule = _make_trading_rule()
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 16, 0, tzinfo=datetime.UTC))
        c1 = ClientOrderId("O-1")
        c2 = ClientOrderId("O-2")
        p1 = SimpleNamespace(
            opening_order_id=c1,
            instrument_id=InstrumentId.from_str("MSFT.SIM"),
            id=PositionId("P-1"),
        )
        p2 = SimpleNamespace(
            opening_order_id=c2,
            instrument_id=InstrumentId.from_str("AAPL.SIM"),
            id=PositionId("P-2"),
        )
        triggered_sig = MagicMock(is_exit_signal=True, signal=True, metric={"x": 1})
        triggered_sig.name = "one_hour_no_new_high"
        sig_mgr = SimpleNamespace(
            entry_signal_map={},
            exit_signal_map={c2: SimpleNamespace(signals=[triggered_sig])},
            signal_meta_set=[],
        )
        fake_em = _FakeEventManager()
        ev = ORBPositionEvaluator(
            trading_rule=rule,
            signal_manager=sig_mgr,  # type: ignore[arg-type]
            cache_info_provider=SimpleNamespace(positions_open=lambda side: [p1, p2]),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=fake_em,  # type: ignore[arg-type]
            calendar_service=_make_cal_service(),
        )
        # p1 has None signals -> must continue and still trigger p2!
        self.assertTrue(ev.evaluate_exit_signal_triggered())
        self.assertEqual(ev.client_order_ids, [c2])
        self.assertEqual(len(fake_em.events), 1)
        self.assertEqual(fake_em.events[0]["symbol"], "AAPL.SIM")
        self.assertEqual(fake_em.events[0]["position_id"], "P-2")

    def test_watchlist_created_event_filters_arrow_string_column_with_instrument_ids(
        self,
    ) -> None:
        import pandas as pd
        from event.manager import EventManager
        from event.store import InMemoryEventStore
        from watchlist.manager import ORBWatchListManager

        store = InMemoryEventStore()
        em = EventManager(run_id="r1", mission_id="m1", store=store)
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 14, 40, tzinfo=datetime.UTC))
        iid_a = InstrumentId.from_str("A.SIM")
        iid_b = InstrumentId.from_str("B.SIM")
        wl_mgr = ORBWatchListManager(
            indicator_meta_set=[],
            snapshot_time=datetime.time(9, 40),
            indicator_instrument_map={"ind": {iid_a: MagicMock(), iid_b: MagicMock()}},
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=em,
        )
        df = pd.DataFrame(
            {
                "instrument_id": pd.Series(["A.SIM", "B.SIM"], dtype="string"),
                "intraday_high": [10.0, 20.0],
            }
        )
        wl_mgr._emit_watchlist_created_event(df, [iid_a])
        em.save_and_reset()

        ref_df = store.read_reference("r1", "m1", "2025-01-15_watchlist")
        self.assertEqual(ref_df["instrument_id"].tolist(), ["A.SIM"])


if __name__ == "__main__":
    unittest.main()
