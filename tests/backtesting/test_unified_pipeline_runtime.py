"""End-to-end and unit tests for Phase 6 unified Nautilus pipeline & lazy runner."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.objects import Currency, Money, Price, Quantity
from nautilus_trader.test_kit.providers import TestInstrumentProvider

import indicator.builtins  # noqa: F401 - register built-in indicators
from engine.pipeline_actor import BacktestPipelineActor, BacktestPipelineActorConfig
from engine.pipeline_strategy import (
    BacktestPipelineStrategy,
    BacktestPipelineStrategyConfig,
)
from event.manager import EventManager
from event.reader import EventReader
from event.schemas import EventRecordLevel, EventType, OpportunityDropStage
from event.store import ParquetEventStore
from indicator.runtime import IndicatorBinding
from mission.plan import MissionExecutionPlan
from order.composer import PipelineOrderComposer
from order.validator import PipelineOrderValidator
from preset.schemas import PresetSpec, SizingAndRiskSpec
from runner import BacktestingRunner
from trading_signal.contract import SignalBindingSpec
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec

VENUE = Venue("SIM")
USD = Currency.from_str("USD")
INSTRUMENT_ID = InstrumentId(Symbol("AAPL"), VENUE)
BAR_TYPE = BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL")


def _make_equity():
    return TestInstrumentProvider.equity(symbol="AAPL", venue="SIM")


def _make_bar(
    ts_utc: datetime.datetime,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    volume: float = 10_000.0,
) -> Bar:
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    return Bar(
        bar_type=BAR_TYPE,
        open=Price.from_str(f"{open_px:.2f}"),
        high=Price.from_str(f"{high_px:.2f}"),
        low=Price.from_str(f"{low_px:.2f}"),
        close=Price.from_str(f"{close_px:.2f}"),
        volume=Quantity.from_str(f"{volume:.0f}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _orb_spec(
    *,
    snapshot_time: datetime.time = datetime.time(10, 30),
    forced_close_at: datetime.time = datetime.time(15, 30),
) -> PresetSpec:
    return PresetSpec(
        name="phase6_orb_test",
        market_timezone="America/New_York",
        indicators=(
            IndicatorBinding(id="session_high", plugin_name="session_high"),
            IndicatorBinding(id="session_low", plugin_name="session_low"),
        ),
        watchlist=WatchlistSpec(
            cadence=WatchlistCadenceSpec(
                mode="fixed_time", snapshot_time_local=snapshot_time
            ),
            rules=(
                WatchlistRule(
                    column="session_high.value", operator="gt", threshold=0.0
                ),
            ),
        ),
        signals=(
            SignalBindingSpec(
                id="orb",
                plugin_name="orb_breakout_entry",
                params={
                    "session_high_key": "session_high.value",
                    "session_low_key": "session_low.value",
                    "min_clv": -1.0,
                    "risk_reward": 2.0,
                },
            ),
        ),
        sizing_and_risk=SizingAndRiskSpec(
            starting_balance=Decimal("100000"),
            trading_start_at=snapshot_time,
            forced_close_at=forced_close_at,
        ),
    )


class TestPipelineOrderComposerAndValidator(unittest.TestCase):
    def test_sizing_and_validation_drop_events(self) -> None:
        event_mgr = MagicMock()
        risk = SizingAndRiskSpec(
            starting_balance=Decimal("100000"),
            tradable_balance_ratio=Decimal("0.5"),
            intraday_risk_ratio=Decimal("0.01"),
            open_position_maximum=1,
            max_trades_per_session=1,
        )
        composer = PipelineOrderComposer(
            sizing_and_risk=risk,
            order_factory_method_provider=MagicMock(),
            event_manager=event_mgr,
        )
        # Risk budget = 1000, risk/share = 2 => 500 shares; capital = 50000/100 = 500
        qty = composer.calculate_quantity(
            entry_price=Decimal("100"),
            stop_price=Decimal("98"),
            account_balance=Decimal("100000"),
            remaining_capital=Decimal("100000"),
        )
        self.assertEqual(qty, Decimal("500"))

        validator = PipelineOrderValidator(
            sizing_and_risk=risk, event_manager=event_mgr
        )
        ts = datetime.datetime(2026, 1, 5, 15, 30)
        passed, failed = validator.validate_entry(
            instrument_id=INSTRUMENT_ID,
            timestamp_utc=ts,
            entry_price=Decimal("100"),
            stop_price=Decimal("98"),
            quantity=Decimal("0"),
            open_positions_count=0,
            trades_taken_today=0,
            has_open_order_or_position=False,
        )
        self.assertFalse(passed)
        self.assertIn("quantity_positive", failed)
        dropped_call = event_mgr.emit.call_args_list[-1].kwargs
        self.assertEqual(dropped_call["event_type"], EventType.OPPORTUNITY_DROPPED)
        self.assertEqual(dropped_call["payload"].stage, OpportunityDropStage.SIZING_ZERO)


class TestUnifiedPipelineRuntime(unittest.TestCase):
    def test_same_bar_1030_watchlist_activation_and_eod_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            store = ParquetEventStore(out_dir)
            run_id = str(uuid4())
            event_mgr = EventManager(
                run_id=run_id,
                mission_id="m0",
                store=store,
                record_level=EventRecordLevel.STANDARD,
            )
            spec = _orb_spec()
            engine = BacktestEngine(
                config=BacktestEngineConfig(
                    logging=LoggingConfig(log_level="ERROR", bypass_logging=True)
                )
            )
            engine.add_venue(
                venue=VENUE,
                oms_type=OmsType.NETTING,
                account_type=AccountType.MARGIN,
                starting_balances=[Money(100_000, USD)],
                base_currency=USD,
            )
            engine.add_instrument(_make_equity())

            # Winter EST (UTC-5): 15:29 UTC = 10:29 ET, 15:30 UTC = 10:30 ET, 20:30 UTC = 15:30 ET
            bars = [
                _make_bar(
                    datetime.datetime(2026, 1, 5, 15, 29, tzinfo=datetime.timezone.utc),
                    100.0,
                    101.0,
                    99.0,
                    100.5,
                ),
                # On exact 10:30 bar, close=101.0 > session_high=101.0? Use close=102.0 with prev high=101.0
                # Note session_high updates on this bar too; verify watchlist fires synchronously at 10:30.
                _make_bar(
                    datetime.datetime(2026, 1, 5, 15, 30, tzinfo=datetime.timezone.utc),
                    100.5,
                    102.0,
                    100.0,
                    101.5,
                ),
                _make_bar(
                    datetime.datetime(2026, 1, 5, 20, 30, tzinfo=datetime.timezone.utc),
                    102.0,
                    103.0,
                    101.0,
                    102.5,
                ),
            ]
            engine.add_data(bars)

            actor = BacktestPipelineActor(
                config=BacktestPipelineActorConfig(),
                preset_spec=spec,
                event_manager=event_mgr,
                bar_types=[BAR_TYPE],
            )
            strategy = BacktestPipelineStrategy(
                config=BacktestPipelineStrategyConfig(),
                preset_spec=spec,
                pipeline_actor=actor,
                event_manager=event_mgr,
            )
            seen_on_1030: list[tuple[str, bool]] = []
            actor.register_tick_callback(
                lambda iid, _ev, _ts, local_dt, _iv, wl, wl_upd: seen_on_1030.append(
                    (local_dt.strftime("%H:%M"), iid in wl and wl_upd)
                )
            )
            engine.add_actor(actor)
            engine.add_strategy(strategy)
            engine.run()
            event_mgr.flush()
            engine.dispose()

            # Crucial regression assertion: symbol is ACTIVE on the EXACT 10:30 bar!
            self.assertIn(("10:30", True), seen_on_1030)

            reader = EventReader(store, run_id, "m0")
            events = reader.load_events()
            self.assertTrue(
                any(ev.event_type == EventType.WATCHLIST_CREATED for ev in events)
            )

    def test_runner_run_plan_lazy_loading(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            run_id = uuid4()
            spec = _orb_spec()
            store = ParquetEventStore(out_dir)
            runner = BacktestingRunner(
                run_id=run_id,
                output_dir=out_dir,
                mission_manager=MagicMock(),
                event_store=store,
                trader_id="TEST-001",
                log_level="INFO",
                time_bars_timestamp_on_close=True,
                time_bars_build_with_no_updates=False,
                time_bars_skip_first_non_full_bar=False,
            )
            plans = [
                MissionExecutionPlan(
                    run_id=run_id,
                    mission_id=f"m{i}",
                    name="phase6_orb_test",
                    cycle="c1",
                    kind="is",
                    window_id=f"w{i}",
                    preset_index=i,
                    preset_spec=spec,
                    mode="quick",
                    data_start_datetime=datetime.datetime(2026, 1, 5, 14, 30),
                    data_end_datetime=datetime.datetime(2026, 1, 5, 21, 0),
                )
                for i in range(2)
            ]
            load_order: list[str] = []

            def _lazy_loader(plan: MissionExecutionPlan):
                load_order.append(plan.mission_id)
                bar = _make_bar(
                    datetime.datetime(2026, 1, 5, 15, 30, tzinfo=datetime.timezone.utc),
                    100.0,
                    101.0,
                    99.0,
                    100.5,
                )
                return [_make_equity()], [bar]

            results = runner.run_plan(
                plans, data_loader=_lazy_loader, save_report=False
            )
            self.assertEqual(load_order, ["m0", "m1"])
            self.assertEqual([r["status"] for r in results], ["completed", "completed"])

            for mid in ("m0", "m1"):
                reader = EventReader(store, str(run_id), mid)
                evs = reader.load_events()
                types = {ev.event_type for ev in evs}
                self.assertIn(EventType.MISSION_STARTED, types)
                self.assertIn(EventType.MISSION_ENDED, types)


if __name__ == "__main__":
    unittest.main()
