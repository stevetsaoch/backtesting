from __future__ import annotations

import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pandas as pd
from nautilus_trader.model import Money
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from actor.intraday import ConsolidationAndBreakoutIndicatorManageActor
from market_data.provider import CatalogBarLoader, TradingCalendarService
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
)
from mission.builder import MissionConfigBuilder
from schemas import WarmupDataDatetimeDeltaPreset
from strategy.intraday import ConsolidationAndBreakout
from tests.backtesting.test_mission_refactor import _FakeCalendarRepo, make_test_preset
from tests.backtesting.test_session_alignment import _FakeClock, _make_trading_rule
from trading_rule.manager import ORBTradingRuleManager, compute_estimated_trade_cost


class _RecordingClock(_FakeClock):
    def __init__(self, dt_utc: datetime.datetime) -> None:
        super().__init__(dt_utc)
        self.alerts: list[tuple[str, datetime.datetime, object]] = []

    def set_time_alert(
        self,
        *,
        name: str,
        alert_time: datetime.datetime,
        callback: object,
    ) -> None:
        self.alerts.append((name, alert_time, callback))


class TestStrategyLifecycleFixes(unittest.TestCase):
    def test_daily_reset_restores_initial_remaining_trade_across_multiple_days(
        self,
    ) -> None:
        rule = _make_trading_rule()
        rule.position_rule.open_position_maximum = Decimal("2")
        rule.risk_rule.remaining_trade = Decimal("5")

        acct = SimpleNamespace(
            balance_total=lambda cur: Money(Decimal("120000"), cur)
        )
        trm = ORBTradingRuleManager(rule, acct)  # type: ignore[arg-type]

        # Day 1: consume 3 trades, then daily reset should restore 5 (not open_pos_max=2)
        trm.update_remaining_trade(1)
        trm.update_remaining_trade(2)
        self.assertEqual(rule.risk_rule.remaining_trade, Decimal("2"))
        trm.update()
        self.assertEqual(rule.risk_rule.remaining_trade, Decimal("5"))

        # Day 2: consume 4 trades, then daily reset should again restore 5
        trm.update_remaining_trade(4)
        self.assertEqual(rule.risk_rule.remaining_trade, Decimal("1"))
        trm.update()
        self.assertEqual(rule.risk_rule.remaining_trade, Decimal("5"))

        # Day 3: confirm balance-derived fields still update properly
        acct.balance_total = lambda cur: Money(Decimal("150000"), cur)
        trm.update()
        self.assertEqual(rule.portfolio_info.balance, Decimal("150000"))
        self.assertEqual(rule.risk_rule.remaining_trade, Decimal("5"))

    def test_actor_post_on_bar_alert_fires_before_strategy_regardless_of_order(
        self,
    ) -> None:
        bar_ts = datetime.datetime(2025, 1, 15, 15, 30, tzinfo=datetime.UTC)
        actor_clock = _RecordingClock(bar_ts)
        strategy_clock = _RecordingClock(bar_ts)

        actor = ConsolidationAndBreakoutIndicatorManageActor.__new__(
            ConsolidationAndBreakoutIndicatorManageActor
        )
        actor._current_session_datetime = None

        strategy = ConsolidationAndBreakout.__new__(ConsolidationAndBreakout)
        strategy._current_session_datetime = None
        strategy._current_session_bars = []
        strategy._ensure_session_started = lambda dt: None  # type: ignore[method-assign]

        fake_bar = MagicMock()
        with (
            patch.object(
                type(actor), "clock", new_callable=PropertyMock, return_value=actor_clock
            ),
            patch.object(
                type(strategy),
                "clock",
                new_callable=PropertyMock,
                return_value=strategy_clock,
            ),
        ):
            # Even if strategy receives the bar first, actor's alert is strictly earlier
            strategy.on_bar(fake_bar)
            actor.on_bar(fake_bar)

        self.assertEqual(len(actor_clock.alerts), 1)
        self.assertEqual(len(strategy_clock.alerts), 1)
        actor_name, actor_alert_time, _ = actor_clock.alerts[0]
        strat_name, strat_alert_time, _ = strategy_clock.alerts[0]
        self.assertEqual(actor_name, "post_on_bar")
        self.assertEqual(strat_name, "post_on_bar")
        self.assertLess(
            actor_alert_time.replace(tzinfo=None),
            strat_alert_time.replace(tzinfo=None),
        )

    def test_builder_loads_warmup_bars_and_clamps_positive_delta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_path = Path(tmp) / "catalog"
            bar_type, bar_step = build_bar_type("AAPL", "SIM", "1Min")
            instrument = build_equity_instrument("AAPL", "SIM")

            # Warmup bar on prior trading day (Friday 2025-01-03) + mission bar (Monday 2025-01-06)
            raw_df = pd.DataFrame(
                {
                    "timestamp": pd.to_datetime(
                        ["2025-01-03 15:00:00", "2025-01-06 14:30:00"]
                    ),
                    "open": [99.0, 100.0],
                    "high": [99.5, 100.5],
                    "low": [98.8, 99.9],
                    "close": [99.2, 100.4],
                    "volume": [500.0, 1000.0],
                }
            )
            CatalogDataTransformer(cat_path).transform_and_audit_month(
                raw_df,
                year=2025,
                month=1,
                bar_type=bar_type,
                instrument=instrument,
                bar_step=bar_step,
            )

            cal_service = TradingCalendarService(
                _FakeCalendarRepo(
                    [
                        datetime.date(2025, 1, 3),
                        datetime.date(2025, 1, 6),
                    ]
                )
            )
            builder = MissionConfigBuilder(
                catalog_loader=CatalogBarLoader(cat_path),
                calendar_service=cal_service,
            )
            preset = make_test_preset(cat_path)
            preset.catalog_preset.symbols = ["AAPL"]

            start_dt = datetime.datetime(2025, 1, 6, 14, 30)
            end_dt = datetime.datetime(2025, 1, 6, 21, 0)
            cfg = builder._build_catalog_config(
                preset.catalog_preset,
                venue_str="SIM",
                data_start_datetime=start_dt,
                data_end_datetime=end_dt,
            )
            self.assertEqual(
                cfg.warmup_data_start_datetime,
                datetime.datetime(2025, 1, 3, 14, 30),
            )
            self.assertEqual(len(cfg.bars or []), 2)

            # Positive warmup delta must not exclude mission window bars
            preset.catalog_preset.warmup_data_delta_preset = (
                WarmupDataDatetimeDeltaPreset(unit="day", value=1)
            )
            fake_loader = MagicMock()
            fake_loader.load.return_value = SimpleNamespace(
                catalog=ParquetDataCatalog(cat_path), instruments=[], bars=[]
            )
            builder_pos = MissionConfigBuilder(catalog_loader=fake_loader)
            builder_pos._build_catalog_config(
                preset.catalog_preset,
                venue_str="SIM",
                data_start_datetime=start_dt,
                data_end_datetime=end_dt,
            )
            self.assertEqual(fake_loader.load.call_args.kwargs["start"], start_dt)
            self.assertEqual(fake_loader.load.call_args.kwargs["end"], end_dt)

            # Builder delegates fee estimation to shared compute_estimated_trade_cost
            built_rule = builder._build_trading_rule(preset.trading_rule_preset)
            expected_cost = compute_estimated_trade_cost(
                order_value_maximum=built_rule.order_rule.order_value_maximum,
                target_profit_minimum=built_rule.risk_rule.target_profit_minimum,
                fee_per_share=built_rule.fee_model_info.fee_per_share,
                minimum_fee_per_order=built_rule.fee_model_info.minimum_fee_per_order,
                maximum_fee_ratio_per_order=built_rule.fee_model_info.maximum_fee_ratio_per_order,
            )
            self.assertEqual(
                built_rule.risk_rule.cost_estimated_per_trade, expected_cost
            )

    def _make_strategy_with_mocks(
        self,
        *,
        clock_utc: datetime.datetime,
        data_start_utc: datetime.datetime,
    ) -> tuple[ConsolidationAndBreakout, _RecordingClock, dict[str, MagicMock]]:
        clock = _RecordingClock(clock_utc)
        strategy = ConsolidationAndBreakout.__new__(ConsolidationAndBreakout)
        strategy._data_start_datetime = data_start_utc
        strategy._current_session_bars = [MagicMock()]

        mocks: dict[str, MagicMock] = {
            "signal_manager": MagicMock(),
            "order_ticket_manager": MagicMock(),
            "position_evaluator": MagicMock(),
            "watchlist_manager": MagicMock(),
            "candidate_manager": MagicMock(),
            "order_validator": MagicMock(),
            "order_composer": MagicMock(),
        }
        mocks["position_evaluator"].evaluate_forced_close_triggered.return_value = False
        mocks["position_evaluator"].evaluate_exit_signal_triggered.return_value = False
        mocks["watchlist_manager"].is_watchlist_ready = True
        mocks["watchlist_manager"].watchlist = [MagicMock()]
        mocks["candidate_manager"].rank_candidate.return_value = []

        strategy._signal_manager = mocks["signal_manager"]  # type: ignore[assignment]
        strategy._order_ticket_manager = mocks["order_ticket_manager"]  # type: ignore[assignment]
        strategy._position_evaluator = mocks["position_evaluator"]  # type: ignore[assignment]
        strategy._watchlist_manager = mocks["watchlist_manager"]  # type: ignore[assignment]
        strategy._candidate_manager = mocks["candidate_manager"]  # type: ignore[assignment]
        strategy._order_validator = mocks["order_validator"]  # type: ignore[assignment]
        strategy._order_composer = mocks["order_composer"]  # type: ignore[assignment]
        return strategy, clock, mocks

    def test_intraday_post_on_bar_skips_entries_during_warmup_and_resets_all(
        self,
    ) -> None:
        strategy, clock, mocks = self._make_strategy_with_mocks(
            clock_utc=datetime.datetime(2025, 1, 3, 15, 30, tzinfo=datetime.UTC),
            data_start_utc=datetime.datetime(2025, 1, 6, 14, 30),
        )
        with patch.object(
            type(strategy), "clock", new_callable=PropertyMock, return_value=clock
        ):
            strategy._post_on_bar(None)

        mocks["signal_manager"].update_signals.assert_called_once()
        mocks["order_ticket_manager"].update_mae_mfe.assert_called_once()
        mocks["position_evaluator"].evaluate_forced_close_triggered.assert_not_called()
        mocks["signal_manager"].register_entry_signal.assert_not_called()
        mocks["candidate_manager"].reset.assert_called_once()
        mocks["order_validator"].reset.assert_called_once()
        mocks["order_composer"].reset.assert_called_once()
        mocks["position_evaluator"].reset.assert_called_once()
        self.assertEqual(strategy._current_session_bars, [])

    def test_intraday_post_on_bar_forced_close_preserves_position_evaluator(
        self,
    ) -> None:
        for trigger in ("forced_close", "exit_signal"):
            with self.subTest(trigger=trigger):
                strategy, clock, mocks = self._make_strategy_with_mocks(
                    clock_utc=datetime.datetime(2025, 1, 6, 20, 30, tzinfo=datetime.UTC),
                    data_start_utc=datetime.datetime(2025, 1, 6, 14, 30),
                )
                if trigger == "forced_close":
                    mocks[
                        "position_evaluator"
                    ].evaluate_forced_close_triggered.return_value = True
                else:
                    mocks[
                        "position_evaluator"
                    ].evaluate_exit_signal_triggered.return_value = True

                with patch.object(
                    type(strategy),
                    "clock",
                    new_callable=PropertyMock,
                    return_value=clock,
                ):
                    strategy._post_on_bar(None)

                self.assertEqual(len(clock.alerts), 1)
                mocks["candidate_manager"].reset.assert_called_once()
                mocks["order_validator"].reset.assert_called_once()
                mocks["order_composer"].reset.assert_called_once()
                # Must NOT reset position_evaluator before _forced_close runs
                mocks["position_evaluator"].reset.assert_not_called()
                self.assertEqual(strategy._current_session_bars, [])

    def test_intraday_post_on_bar_resets_all_managers_on_early_returns_and_exception(
        self,
    ) -> None:
        scenarios = ("watchlist_not_ready", "no_ranked_candidates", "exception")
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                strategy, clock, mocks = self._make_strategy_with_mocks(
                    clock_utc=datetime.datetime(2025, 1, 6, 16, 0, tzinfo=datetime.UTC),
                    data_start_utc=datetime.datetime(2025, 1, 6, 14, 30),
                )
                if scenario == "watchlist_not_ready":
                    mocks["watchlist_manager"].is_watchlist_ready = False
                elif scenario == "exception":
                    mocks["candidate_manager"].rank_candidate.side_effect = RuntimeError(
                        "boom"
                    )

                with patch.object(
                    type(strategy),
                    "clock",
                    new_callable=PropertyMock,
                    return_value=clock,
                ):
                    if scenario == "exception":
                        with self.assertRaises(RuntimeError):
                            strategy._post_on_bar(None)
                    else:
                        strategy._post_on_bar(None)

                mocks["candidate_manager"].reset.assert_called_once()
                mocks["order_validator"].reset.assert_called_once()
                mocks["order_composer"].reset.assert_called_once()
                mocks["position_evaluator"].reset.assert_called_once()
                self.assertEqual(strategy._current_session_bars, [])


if __name__ == "__main__":
    unittest.main()
