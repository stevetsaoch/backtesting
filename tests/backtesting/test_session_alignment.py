from __future__ import annotations

import datetime
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

from nautilus_trader.model import Currency, InstrumentId, Venue

from market_data.provider import (
    TradingCalendarService,
    et_datetime_to_naive_utc,
    next_et_time_utc,
)
from market_data.schemas import MarketCalendarFields
from order.composer import ORBOrderTicketComposer
from order.validator import ORBLongOrderValidator
from position.evaluator import ORBPositionEvaluator
from trading_rule.schemas import (
    FeeModelInfo,
    OrderRule,
    PortfolioInfo,
    PositionRule,
    RiskRule,
    SessionRule,
    TradingRule,
)


class _FakeClock:
    def __init__(self, dt_utc: datetime.datetime) -> None:
        self._dt = dt_utc

    def utc_now(self) -> datetime.datetime:
        return self._dt

    def set_time(self, dt_utc: datetime.datetime) -> None:
        self._dt = dt_utc


class _FakeEventManager:
    def __init__(self) -> None:
        from event.schemas import EventRecordLevel

        self.events: list[dict[str, object]] = []
        self.references: dict[str, object] = {}
        self.record_level = EventRecordLevel.STANDARD

    def emit(self, **kwargs: object) -> dict[str, object]:
        self.events.append(kwargs)
        return kwargs

    def save_reference(self, name: str, data: object) -> str:
        self.references[name] = data
        return f"{name}.parquet"

    def buffer_signal_factors(self, trading_date: object, data: object) -> None:
        self.references[f"{trading_date}_signal_factors"] = data


class _FakeCalendarRepo:
    def __init__(self, rows: list[MarketCalendarFields]) -> None:
        self._rows = rows

    def get_range(self, start_date: datetime.date, end_date: datetime.date):
        return [r for r in self._rows if start_date <= r.date <= end_date]


def _make_trading_rule() -> TradingRule:
    return TradingRule(
        portfolio_info=PortfolioInfo(
            venue=Venue("SIM"),
            currency=Currency.from_str("USD"),
            balance=Decimal("100000"),
        ),
        fee_model_info=FeeModelInfo(
            fee_per_share=Decimal("0.005"),
            minimum_fee_per_order=Decimal("1.0"),
            maximum_fee_ratio_per_order=Decimal("0.01"),
        ),
        order_rule=OrderRule(
            trading_bar_type="1-MINUTE-LAST-EXTERNAL",
            stop_price_buffer=Decimal("0.02"),
            order_size_multiplier_ratio=Decimal("0.5"),
            order_size_multiplier_trigger_loss_ratio=Decimal("0.5"),
            order_value_maximum=Decimal("40000"),
            order_size_multiplier_trigger_minimum=Decimal("1000"),
        ),
        position_rule=PositionRule(open_position_maximum=Decimal("2")),
        risk_rule=RiskRule(
            tradable_balance_ratio=Decimal("0.8"),
            tradable_balance=Decimal("80000"),
            intraday_risk_ratio=Decimal("0.02"),
            intraday_loss_maximum=Decimal("2000"),
            target_profit_minimum=Decimal("10"),
            cost_estimated_per_trade=Decimal("2"),
            cost_ratio_maximum=Decimal("0.5"),
            cost_efficiency_value_minimum=Decimal("4"),
            risk_value_ratio_minimum=Decimal("0.0005"),
            risk_value_minimum=Decimal("50"),
            remaining_trade=Decimal("2"),
        ),
        session_rule=SessionRule(
            market_open_at=datetime.time(9, 30),
            market_close_at=datetime.time(16, 0),
            trading_start_at=datetime.time(10, 30),
            forced_close_at=datetime.time(15, 30),
        ),
    )


def _make_cal_service() -> TradingCalendarService:
    early = datetime.date(2025, 11, 28)  # 13:00 ET early close
    return TradingCalendarService(
        _FakeCalendarRepo(
            [
                MarketCalendarFields(
                    date=early,
                    open=datetime.datetime.combine(early, datetime.time(9, 30)),
                    close=datetime.datetime.combine(early, datetime.time(13, 0)),
                    open_utc=et_datetime_to_naive_utc(early, datetime.time(9, 30)),
                    close_utc=et_datetime_to_naive_utc(early, datetime.time(13, 0)),
                    settlement_date=early,
                )
            ]
        )
    )


class TestSessionAlignment(unittest.TestCase):
    def test_validator_session_est_edt_and_early_close(self) -> None:
        rule = _make_trading_rule()
        cal = _make_cal_service()
        iid = InstrumentId.from_str("AAPL.SIM")
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 16, 0, tzinfo=datetime.timezone.utc))  # 11:00 EST
        v = ORBLongOrderValidator(
            trading_rule=rule,
            cache_info_provider=SimpleNamespace(),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=cal,
        )
        # 11:00 EST -> valid session & kill switch not triggered
        self.assertTrue(v._validate_trading_session(iid))
        self.assertTrue(v._validate_kill_switch(iid))

        # 14:30 UTC in winter = 09:30 EST (< 10:30 trading_start_at) -> False
        clock.set_time(datetime.datetime(2025, 1, 15, 14, 30, tzinfo=datetime.timezone.utc))
        self.assertFalse(v._validate_trading_session(iid))

        # 15:00 UTC in summer (EDT) = 11:00 EDT -> True
        clock.set_time(datetime.datetime(2025, 7, 15, 15, 0, tzinfo=datetime.timezone.utc))
        self.assertTrue(v._validate_trading_session(iid))

        # Early close 2025-11-28: 18:05 UTC = 13:05 EST (> 13:00 early close) -> False
        clock.set_time(datetime.datetime(2025, 11, 28, 18, 5, tzinfo=datetime.timezone.utc))
        self.assertFalse(v._validate_trading_session(iid))
        self.assertFalse(v._validate_kill_switch(iid))

    def test_composer_expire_time_utc(self) -> None:
        rule = _make_trading_rule()
        cal = _make_cal_service()
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 16, 0, tzinfo=datetime.timezone.utc))
        c = ORBOrderTicketComposer(
            trading_rule=rule,
            info_provider=SimpleNamespace(),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_factory_method_provider=SimpleNamespace(),  # type: ignore[arg-type]
            cache_info_provider=SimpleNamespace(),  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=cal,
        )
        # 15:30 EST = 20:30 UTC
        self.assertEqual(
            c._resolve_forced_close_utc(),
            datetime.datetime(2025, 1, 15, 20, 30),
        )
        # 15:30 EDT = 19:30 UTC
        clock.set_time(datetime.datetime(2025, 7, 15, 15, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(
            c._resolve_forced_close_utc(),
            datetime.datetime(2025, 7, 15, 19, 30),
        )
        # Early close 2025-11-28 clamps 15:30 ET -> 13:00 ET = 18:00 UTC
        clock.set_time(datetime.datetime(2025, 11, 28, 16, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(
            c._resolve_forced_close_utc(),
            datetime.datetime(2025, 11, 28, 18, 0),
        )

    def test_evaluator_forced_close_and_get_signals(self) -> None:
        rule = _make_trading_rule()
        cal = _make_cal_service()
        iid = InstrumentId.from_str("AAPL.SIM")
        fake_sig = SimpleNamespace(signals=["sig_1"])
        sig_mgr = SimpleNamespace(
            entry_signal_map={iid: fake_sig},
            exit_signal_map={},
            signal_meta_set=[],
        )
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 16, 0, tzinfo=datetime.timezone.utc))
        ev = ORBPositionEvaluator(
            trading_rule=rule,
            signal_manager=sig_mgr,  # type: ignore[arg-type]
            cache_info_provider=SimpleNamespace(positions_open=lambda side: []),  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            event_manager=_FakeEventManager(),  # type: ignore[arg-type]
            calendar_service=cal,
        )
        # _get_signals bug fix (previously swallowed by `finally: return`)
        self.assertEqual(ev._get_signals(iid), ["sig_1"])
        # 11:00 EST -> not forced close
        self.assertFalse(ev._check_forced_close_time_trigger())
        # 20:30 UTC = 15:30 EST -> forced close!
        clock.set_time(datetime.datetime(2025, 1, 15, 20, 30, tzinfo=datetime.timezone.utc))
        self.assertTrue(ev._check_forced_close_time_trigger())
        # Early close 2025-11-28: 18:00 UTC = 13:00 EST -> forced close!
        clock.set_time(datetime.datetime(2025, 11, 28, 18, 0, tzinfo=datetime.timezone.utc))
        self.assertTrue(ev._check_forced_close_time_trigger())

    def test_actor_post_on_bar_converts_utc_to_et_for_snapshot_time(self) -> None:
        from actor.intraday import ConsolidationAndBreakoutIndicatorManageActor

        recorded_times: list[datetime.time] = []
        fake_wl = SimpleNamespace(update=lambda t: recorded_times.append(t))
        actor = ConsolidationAndBreakoutIndicatorManageActor.__new__(
            ConsolidationAndBreakoutIndicatorManageActor
        )
        actor._watchlist_manager = fake_wl  # type: ignore[assignment]

        # None session datetime is safely ignored
        actor._current_session_datetime = None
        actor._post_on_bar(None)
        self.assertEqual(recorded_times, [])

        # EST (UTC-5): 2025-01-15 14:30 UTC -> 09:30 ET, 15:30 UTC -> 10:30 ET
        actor._current_session_datetime = datetime.datetime(
            2025, 1, 15, 14, 30, tzinfo=datetime.timezone.utc
        )
        actor._post_on_bar(None)
        actor._current_session_datetime = datetime.datetime(
            2025, 1, 15, 15, 30, tzinfo=datetime.timezone.utc
        )
        actor._post_on_bar(None)

        # EDT (UTC-4): 2025-07-15 14:29 UTC -> 10:29 ET, 14:30 UTC -> 10:30 ET
        actor._current_session_datetime = datetime.datetime(
            2025, 7, 15, 14, 29, tzinfo=datetime.timezone.utc
        )
        actor._post_on_bar(None)
        actor._current_session_datetime = datetime.datetime(
            2025, 7, 15, 14, 30, tzinfo=datetime.timezone.utc
        )
        actor._post_on_bar(None)

        self.assertEqual(
            recorded_times,
            [
                datetime.time(9, 30),
                datetime.time(10, 30),
                datetime.time(10, 29),
                datetime.time(10, 30),
            ],
        )

    def test_next_et_time_utc_dst_and_boundaries(self) -> None:
        reset_et = datetime.time(23, 59, 59)

        # EST (UTC-5): 2025-01-15 09:30 EST -> 2025-01-15 23:59:59 EST = 2025-01-16 04:59:59 UTC
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 1, 15, 14, 30), reset_et),
            datetime.datetime(2025, 1, 16, 4, 59, 59),
        )
        # Aware UTC input returns naive UTC
        self.assertEqual(
            next_et_time_utc(
                datetime.datetime(2025, 7, 15, 13, 30, tzinfo=datetime.timezone.utc),
                reset_et,
            ),
            datetime.datetime(2025, 7, 16, 3, 59, 59),
        )
        # Exact boundary advances to next ET day
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 1, 16, 4, 59, 59), reset_et),
            datetime.datetime(2025, 1, 17, 4, 59, 59),
        )
        # Spring-forward DST (2025-03-08 EST -> 2025-03-09 EDT, 23h later)
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 3, 9, 4, 59, 59), reset_et),
            datetime.datetime(2025, 3, 10, 3, 59, 59),
        )
        # Fall-back DST (2025-11-01 EDT -> 2025-11-02 EST, 25h later)
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 11, 2, 3, 59, 59), reset_et),
            datetime.datetime(2025, 11, 3, 4, 59, 59),
        )
        # Pre-market reset time (04:00:00 ET)
        pre_market_et = datetime.time(4, 0, 0)
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 1, 15, 0, 0), pre_market_et),
            datetime.datetime(2025, 1, 15, 9, 0, 0),
        )
        self.assertEqual(
            next_et_time_utc(datetime.datetime(2025, 1, 15, 14, 30), pre_market_et),
            datetime.datetime(2025, 1, 16, 9, 0, 0),
        )

    def test_actor_daily_reset_schedules_and_reschedules_in_utc(self) -> None:
        from actor.intraday import ConsolidationAndBreakoutIndicatorManageActor

        scheduled: list[tuple[str, datetime.datetime, object]] = []

        class _RecordingClock(_FakeClock):
            def set_time_alert(
                self,
                *,
                name: str,
                alert_time: datetime.datetime,
                callback: object,
            ) -> None:
                scheduled.append((name, alert_time, callback))

        clock = _RecordingClock(
            datetime.datetime(2025, 3, 9, 4, 59, 59, tzinfo=datetime.timezone.utc)
        )
        callback_hits: list[str] = []
        actor = ConsolidationAndBreakoutIndicatorManageActor.__new__(
            ConsolidationAndBreakoutIndicatorManageActor
        )
        actor._daily_reset_at = datetime.time(23, 59, 59)
        actor._reset_callbacks = [lambda: callback_hits.append("reset")]
        actor._current_session_datetime = datetime.datetime(
            2025, 3, 8, 15, 0, tzinfo=datetime.timezone.utc
        )

        with patch.object(
            type(actor), "clock", new_callable=PropertyMock, return_value=clock
        ):
            # Initial schedule on 2025-03-08 (EST) -> 2025-03-09 04:59:59 UTC
            actor._schedule_next_daily_reset(datetime.datetime(2025, 3, 8, 14, 30))
            self.assertEqual(scheduled[-1][0], "daily_reset")
            self.assertEqual(
                scheduled[-1][1], datetime.datetime(2025, 3, 9, 4, 59, 59)
            )

            # Fire reset at 2025-03-09 04:59:59 UTC -> runs callbacks & reschedules across DST to EDT
            actor._on_daily_reset(None)
            self.assertEqual(callback_hits, ["reset"])
            self.assertIsNone(actor._current_session_datetime)
            self.assertEqual(
                scheduled[-1][1], datetime.datetime(2025, 3, 10, 3, 59, 59)
            )

    def test_strategy_daily_reset_schedules_and_reschedules_in_utc(self) -> None:
        from strategy.intraday import ConsolidationAndBreakout

        scheduled: list[tuple[str, datetime.datetime, object]] = []

        class _RecordingClock(_FakeClock):
            def set_time_alert(
                self,
                *,
                name: str,
                alert_time: datetime.datetime,
                callback: object,
            ) -> None:
                scheduled.append((name, alert_time, callback))

        rule = _make_trading_rule()
        rule.session_rule.daily_reset_at = datetime.time(20, 30, 0)
        clock = _RecordingClock(
            datetime.datetime(2025, 1, 16, 1, 30, 0, tzinfo=datetime.timezone.utc)
        )
        callback_hits: list[str] = []
        rule_updates: list[str] = []

        strategy = ConsolidationAndBreakout.__new__(ConsolidationAndBreakout)
        strategy._trading_rule = rule
        strategy._reset_callbacks = [lambda: callback_hits.append("reset")]
        fake_trm: object = SimpleNamespace(
            update=lambda: rule_updates.append("updated")
        )
        strategy._trading_rule_manager = fake_trm  # type: ignore[assignment]
        strategy._event_manager = _FakeEventManager()  # type: ignore[assignment]
        strategy._active_session_date_et = None
        strategy._session_trades_executed = 0
        strategy._session_realized_pnl = Decimal("0")
        strategy._current_session_datetime = datetime.datetime(2025, 1, 15, 16, 0)
        strategy._current_session_bars = []

        with patch.object(
            type(strategy), "clock", new_callable=PropertyMock, return_value=clock
        ):
            # 2025-01-15 14:30 UTC (09:30 EST) with daily_reset_at=20:30 ET -> 2025-01-16 01:30 UTC
            strategy._schedule_next_daily_reset(datetime.datetime(2025, 1, 15, 14, 30))
            self.assertEqual(scheduled[-1][0], "daily_reset")
            self.assertEqual(
                scheduled[-1][1], datetime.datetime(2025, 1, 16, 1, 30, 0)
            )

            # Fire reset at 2025-01-16 01:30 UTC -> runs callbacks, updates rule, reschedules next day
            strategy._daily_reset(None)
            self.assertEqual(callback_hits, ["reset"])
            self.assertEqual(rule_updates, ["updated"])
            self.assertIsNone(strategy._current_session_datetime)
            self.assertEqual(
                scheduled[-1][1], datetime.datetime(2025, 1, 17, 1, 30, 0)
            )

    def test_session_rule_daily_reset_default_and_builder_propagation(self) -> None:
        from mission.builder import MissionConfigBuilder
        from trading_rule.schemas import TradingRulePresetInbound

        default_rule = SessionRule(
            market_open_at=datetime.time(9, 30),
            market_close_at=datetime.time(16, 0),
            trading_start_at=datetime.time(10, 30),
            forced_close_at=datetime.time(15, 30),
        )
        self.assertEqual(default_rule.daily_reset_at, datetime.time(23, 59, 59))

        preset = TradingRulePresetInbound(
            venue="SIM",
            currency="USD",
            balance="100000",
            fee_per_share="0.005",
            minimum_fee_per_order="1.0",
            maximum_fee_ratio_per_order="0.01",
            open_position_maximum="2",
            trading_bar_type="1-MINUTE-LAST-EXTERNAL",
            stop_price_buffer="0.02",
            order_size_multiplier_ratio="0.5",
            order_size_multiplier_trigger_loss_ratio="0.5",
            tradable_balance_ratio="0.8",
            remaining_trade="2",
            intraday_risk_ratio="0.02",
            target_profit_minimum="10",
            cost_ratio_maximum="0.5",
            risk_value_ratio_minimum="0.0005",
            market_open_at=datetime.time(9, 30),
            market_close_at=datetime.time(16, 0),
            trading_start_at=datetime.time(10, 30),
            forced_close_at=datetime.time(15, 30),
            daily_reset_at=datetime.time(21, 0, 0),
        )
        built = MissionConfigBuilder()._build_trading_rule(preset)
        self.assertEqual(built.session_rule.daily_reset_at, datetime.time(21, 0, 0))


if __name__ == "__main__":
    unittest.main()
