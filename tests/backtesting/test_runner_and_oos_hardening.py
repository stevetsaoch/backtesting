from __future__ import annotations

import datetime
import math
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from nautilus_trader.model import (
    ClientOrderId,
    InstrumentId,
    PositionId,
    Quantity,
)
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from event.schemas import EventType, MissionEndedPayload
from event.store import InMemoryEventStore
from market_data.provider import StaticUniverseProvider
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from mission.schemas import MissionRecord
from mission.store import InMemoryMissionStore
from oos.metrics import _MAX_ANNUALIZED_RETURN, _compute_annualized_return, compute_preset_metrics
from oos.orchestrator import OOSOrchestrator
from oos.schemas import OOSSelectionConfig, PresetEvaluation
from order.order import OrderRole, OrderTicket, OrderTicketManager, PositionState
from preset.expander import expand_preset
from runner import BacktestingRunner
from tests.backtesting.test_mission_refactor import make_test_preset
from tests.backtesting.test_oos_selection_and_execution import (
    _DummyCatalogLoader,
    _FakeOOSRunner,
    _append_mission_events,
    _load_example_preset,
)
from tests.backtesting.test_session_alignment import _FakeClock, _FakeEventManager


class _StubEngine:
    def __init__(self, *, exc: BaseException | None = None) -> None:
        self._exc = exc
        self.dispose_called = 0

    def add_venue(self, **kwargs: Any) -> None:
        return

    def add_instrument(self, ins: Any) -> None:
        return

    def add_data(self, bars: Any) -> None:
        return

    def add_actor(self, actor: Any) -> None:
        return

    def add_strategy(self, strategy: Any) -> None:
        return

    def run(self) -> None:
        if self._exc is not None:
            raise self._exc

    def dispose(self) -> None:
        self.dispose_called += 1


class TestRunnerExceptionFlushGuard(unittest.TestCase):
    def _make_runner_and_mission(
        self, tmp: str
    ) -> tuple[BacktestingRunner, InMemoryMissionStore, UUID, Any]:
        store = InMemoryMissionStore()
        builder = MissionConfigBuilder()
        mm = MissionManager(
            store=store,
            builder=builder,
            preset_name="p1",
            window_size=1,
            window_unit="day",
            is_window_size=1,
            oos_window_size=1,
            cycle=1,
            start_date=datetime.date(2025, 1, 6),
            universe_provider=StaticUniverseProvider(["AAPL"]),
        )
        run_id = mm.prepare_run(make_test_preset(Path(tmp)))
        pending = store.list_pending_missions(run_id)
        mission_inbound = pending[0].to_mission_inbound()

        fake_load_result = MagicMock()
        fake_load_result.catalog = ParquetDataCatalog(tmp)
        fake_load_result.instruments = []
        fake_load_result.bars = []
        fake_loader = MagicMock()
        fake_loader.load.return_value = fake_load_result

        mission_outbound = MissionConfigBuilder(catalog_loader=fake_loader).build(
            mission_inbound
        )
        event_store = InMemoryEventStore()
        runner = BacktestingRunner(
            run_id=run_id,
            output_dir=Path(tmp) / "out",
            mission_manager=mm,
            trader_id="trader-test",
            log_level="INFO",
            time_bars_timestamp_on_close=True,
            time_bars_build_with_no_updates=True,
            time_bars_skip_first_non_full_bar=True,
            actor_name="consolidation_and_breakout",
            strategy_name="consolidation_and_breakout",
            event_store=event_store,
        )
        return runner, store, run_id, mission_outbound

    def test_flush_error_does_not_mask_runtime_error_or_skip_mark_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, store, run_id, mission = self._make_runner_and_mission(tmp)
            engine = _StubEngine(exc=RuntimeError("original engine failure"))
            with (
                patch.object(runner, "_build_engine", return_value=engine),
                patch.object(runner, "_init_actor", return_value=MagicMock()),
                patch.object(runner, "_init_strategy", return_value=MagicMock()),
                patch(
                    "runner.EventManager.save_and_reset",
                    side_effect=OSError("disk full"),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "original engine failure"):
                    runner._run_missions([mission], max_rounds=1)

            self.assertEqual(engine.dispose_called, 1)
            m = store.list_missions(run_id, kind="is")[0]
            self.assertEqual(m.status, "failed")
            self.assertIn("original engine failure", m.error_message or "")

    def test_flush_error_does_not_mask_keyboard_interrupt_or_skip_mark_pending(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, store, run_id, mission = self._make_runner_and_mission(tmp)
            engine = _StubEngine(exc=KeyboardInterrupt())
            with (
                patch.object(runner, "_build_engine", return_value=engine),
                patch.object(runner, "_init_actor", return_value=MagicMock()),
                patch.object(runner, "_init_strategy", return_value=MagicMock()),
                patch(
                    "runner.EventManager.save_and_reset",
                    side_effect=OSError("disk full"),
                ),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    runner._run_missions([mission], max_rounds=1)

            self.assertEqual(engine.dispose_called, 1)
            m = store.list_missions(run_id, kind="is")[0]
            self.assertEqual(m.status, "pending")


class TestTotalTradesTracking(unittest.TestCase):
    def test_closed_position_count_persists_across_reset_and_ignores_non_closed(
        self,
    ) -> None:
        clock = _FakeClock(datetime.datetime(2025, 1, 15, 15, 0, tzinfo=datetime.UTC))
        fake_em = _FakeEventManager()
        book: dict[ClientOrderId, OrderTicket] = {}
        otm = OrderTicketManager(
            event_manager=fake_em,  # type: ignore[arg-type]
            clock_provider=clock,  # type: ignore[arg-type]
            order_ticket_book=book,
        )
        aapl = InstrumentId.from_str("AAPL.SIM")

        # Day 1: register parent, child, rejected, and forced-close tickets.
        p1 = ClientOrderId("O-P1")
        c1 = ClientOrderId("O-C1")
        r1 = ClientOrderId("O-R1")
        fc1 = ClientOrderId("O-FC1")
        otm.register_ticket(
            p1,
            OrderTicket(
                order_client_order_id=p1,
                instrument_id=aapl,
                order_role=OrderRole.PARENT,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_int(10),
            ),
        )
        otm.register_ticket(
            c1,
            OrderTicket(
                order_client_order_id=c1,
                instrument_id=aapl,
                order_role=OrderRole.CHILD,
                order_side=OrderSide.SELL,
                quantity=Quantity.from_int(10),
            ),
        )
        otm.register_ticket(
            r1,
            OrderTicket(
                order_client_order_id=r1,
                instrument_id=aapl,
                order_role=OrderRole.PARENT,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_int(10),
            ),
        )
        otm.register_ticket(
            fc1,
            OrderTicket(
                order_client_order_id=fc1,
                instrument_id=aapl,
                order_role=OrderRole.FORCED_CLOSE,
                order_side=OrderSide.SELL,
                is_forced_close_order=True,
                quantity=Quantity.from_int(10),
            ),
        )
        otm.update_on_order_rejected(r1, datetime.datetime(2025, 1, 15, 15, 5))
        otm.update_on_position_opened(p1, PositionId("P-1"), datetime.datetime(2025, 1, 15, 15, 6))
        otm.update_on_position_closed(p1, datetime.datetime(2025, 1, 15, 15, 30))
        # Calling close again on the same ticket must not double-count.
        otm.update_on_position_closed(p1, datetime.datetime(2025, 1, 15, 15, 31))
        self.assertEqual(otm.closed_position_count, 1)

        # Daily reset clears _books but preserves closed_position_count.
        otm.reset()
        self.assertEqual(len(book), 0)
        self.assertEqual(otm.closed_position_count, 1)

        # Day 2: one more closed position increments count to 2.
        p2 = ClientOrderId("O-P2")
        otm.register_ticket(
            p2,
            OrderTicket(
                order_client_order_id=p2,
                instrument_id=aapl,
                order_role=OrderRole.PARENT,
                order_side=OrderSide.BUY,
                quantity=Quantity.from_int(5),
                position_state=PositionState.OPENED,
            ),
        )
        otm.update_on_position_closed(p2, datetime.datetime(2025, 1, 16, 15, 30))
        self.assertEqual(otm.closed_position_count, 2)

    def test_runner_emits_total_trades_from_order_ticket_manager(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = InMemoryMissionStore()
            mm = MissionManager(
                store=store,
                builder=MissionConfigBuilder(),
                preset_name="p1",
                window_size=1,
                window_unit="day",
                is_window_size=1,
                oos_window_size=1,
                cycle=1,
                start_date=datetime.date(2025, 1, 6),
                universe_provider=StaticUniverseProvider(["AAPL"]),
            )
            run_id = mm.prepare_run(make_test_preset(Path(tmp)))
            mission_inbound = store.list_pending_missions(run_id)[0].to_mission_inbound()

            fake_load_result = MagicMock()
            fake_load_result.catalog = ParquetDataCatalog(tmp)
            fake_load_result.instruments = []
            fake_load_result.bars = []
            fake_loader = MagicMock()
            fake_loader.load.return_value = fake_load_result
            mission = MissionConfigBuilder(catalog_loader=fake_loader).build(
                mission_inbound
            )

            event_store = InMemoryEventStore()
            runner = BacktestingRunner(
                run_id=run_id,
                output_dir=Path(tmp) / "out",
                mission_manager=mm,
                trader_id="trader-test",
                log_level="INFO",
                time_bars_timestamp_on_close=True,
                time_bars_build_with_no_updates=True,
                time_bars_skip_first_non_full_bar=True,
                actor_name="consolidation_and_breakout",
                strategy_name="consolidation_and_breakout",
                event_store=event_store,
            )

            # Simulate strategy where order_ticket_book was cleared by daily reset
            # (len == 0), while OrderTicketManager tracked 3 closed positions.
            fake_strategy = SimpleNamespace(
                _order_ticket_manager=SimpleNamespace(closed_position_count=3)
            )
            engine = _StubEngine()
            with (
                patch.object(runner, "_build_engine", return_value=engine),
                patch.object(runner, "_init_actor", return_value=MagicMock()),
                patch.object(runner, "_init_strategy", return_value=fake_strategy),
                patch.object(runner, "_save_report"),
            ):
                runner._run_missions([mission], max_rounds=1)

            ended_events = event_store.read_events(
                str(run_id),
                mission.mission,
                event_types=[EventType.MISSION_ENDED],
            )
            self.assertEqual(len(ended_events), 1)
            payload = ended_events[0].payload
            assert isinstance(payload, MissionEndedPayload)
            self.assertEqual(payload.status, "completed")
            self.assertEqual(payload.total_trades, 3)


class TestOOSOrchestratorIncrementalWrites(unittest.TestCase):
    def test_oos_evaluations_saved_incrementally_per_cycle(self) -> None:
        store = InMemoryMissionStore()
        event_store = InMemoryEventStore()
        builder = MissionConfigBuilder(catalog_loader=_DummyCatalogLoader())  # type: ignore[arg-type]
        manager = MissionManager(
            store=store,
            builder=builder,
            preset_name="consolidation_and_breakout_example",
            window_size=1,
            window_unit="month",
            is_window_size=1,
            oos_window_size=1,
            cycle=3,
            start_date=datetime.date(2020, 1, 1),
            universe_provider=StaticUniverseProvider(["AAPL", "MSFT"]),
        )
        run_id = manager.prepare_run(_load_example_preset(), new_run=True)

        # Complete all IS missions across all 3 cycles
        for m in store.list_missions(run_id, kind="is"):
            assert m.preset_index is not None
            base_date = m.data_start_datetime.date()
            bal = Decimal("100000")
            gains = (
                [Decimal("400"), Decimal("410"), Decimal("390")]
                if m.preset_index == 3
                else [Decimal("100"), Decimal("-50"), Decimal("100")]
            )
            daily: list[tuple[datetime.date, Decimal]] = []
            for i, g in enumerate(gains):
                bal += g
                daily.append((base_date + datetime.timedelta(days=i), bal))
            _append_mission_events(
                event_store,
                run_id=run_id,
                mission_id=m.mission_id,
                starting_balance=Decimal("100000"),
                daily_balances=daily,
                trade_pnls=gains,
            )
            manager.mark_completed(run_id, m.mission_id, ending_balance=bal)

        fake_runner = _FakeOOSRunner(
            run_id=run_id,
            manager=manager,
            event_store=event_store,
            oos_daily_returns_by_preset={
                3: [Decimal("300"), Decimal("200"), Decimal("250")],
            },
        )
        cfg = OOSSelectionConfig(
            selector="plateau_risk",
            top_k=1,
            min_trades=2,
            max_drawdown=0.25,
            min_profit_factor=1.0,
        )

        oos_write_batches: list[list[str]] = []
        orig_save = manager.save_preset_evaluations

        def _spy_save(rid: UUID, evals: list[PresetEvaluation]) -> None:
            oos_cycles = [ev.metrics.cycle for ev in evals if ev.metrics.kind == "oos"]
            if oos_cycles:
                oos_write_batches.append(oos_cycles)
            orig_save(rid, evals)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / str(run_id)
            orchestrator = OOSOrchestrator(
                run_id=run_id,
                mission_manager=manager,
                runner=fake_runner,
                event_store=event_store,
                output_dir=out_dir,
                config=cfg,
            )
            with patch.object(manager, "save_preset_evaluations", side_effect=_spy_save):
                summary = orchestrator.run()

        self.assertEqual(len(summary.cycles), 3)
        # Exactly 1 OOS evaluation written per cycle (3 total, NOT 1+2+3=6).
        self.assertEqual(oos_write_batches, [["1"], ["2"], ["3"]])
        self.assertEqual(len(store.list_preset_evaluations(run_id, kind="oos")), 3)


class TestOOSMetricsReconciliationAndAnnualization(unittest.TestCase):
    def test_ending_balance_override_reconciles_equity_curve(self) -> None:
        run_id = uuid4()
        store = InMemoryEventStore()
        preset = expand_preset(_load_example_preset())[0]
        mission = MissionRecord(
            run_id=run_id,
            mission_id="1",
            name="c|1|is|prest|1",
            cycle="1",
            kind="is",
            preset_index=1,
            data_start_datetime=datetime.datetime(2020, 1, 2, 14, 30),
            data_end_datetime=datetime.datetime(2020, 1, 4, 21, 0),
            config=preset,
            status="completed",
            # Override differs from last SESSION_ENDED balance (102000).
            ending_balance=Decimal("105000"),
        )
        _append_mission_events(
            store,
            run_id=run_id,
            mission_id="1",
            starting_balance=Decimal("100000"),
            daily_balances=[
                (datetime.date(2020, 1, 2), Decimal("101000")),
                (datetime.date(2020, 1, 3), Decimal("102000")),
            ],
            trade_pnls=[Decimal("1000"), Decimal("4000")],
        )

        metrics = compute_preset_metrics(
            run_id=run_id,
            cycle="1",
            kind="is",
            preset_index=1,
            missions=[mission],
            event_store=store,
        )
        self.assertEqual(metrics.ending_balance, Decimal("105000"))
        self.assertAlmostEqual(metrics.total_return, 0.05, places=9)
        self.assertEqual(metrics.trading_days, 2)
        # With reconciled curve [100000, 101000, 105000], daily returns are
        # [+0.01, +4000/101000], whose sample volatility is strictly positive.
        # Unreconciled [100000, 101000, 102000] had near-zero volatility (~0.001).
        r1 = 1000.0 / 100000.0
        r2 = 4000.0 / 101000.0
        mean_r = (r1 + r2) / 2.0
        expected_vol = math.sqrt(((r1 - mean_r) ** 2 + (r2 - mean_r) ** 2)) * math.sqrt(252)
        self.assertAlmostEqual(metrics.volatility, expected_vol, places=6)

    def test_short_window_and_overflow_annualization_guards(self) -> None:
        self.assertEqual(_compute_annualized_return(0.10, 0, 252), 0.0)
        self.assertEqual(_compute_annualized_return(0.10, 10, 0), 0.0)
        self.assertEqual(_compute_annualized_return(-1.0, 5, 252), -1.0)
        self.assertEqual(_compute_annualized_return(-1.5, 5, 252), -1.0)
        # +10% in 1 day would be 2.69e10 without cap; capped cleanly.
        self.assertEqual(
            _compute_annualized_return(0.10, 1, 252), _MAX_ANNUALIZED_RETURN
        )
        # +2000% in 1 day would raise OverflowError without log-space guard.
        self.assertEqual(
            _compute_annualized_return(20.0, 1, 252), _MAX_ANNUALIZED_RETURN
        )
        # Normal full-year return is preserved accurately.
        self.assertAlmostEqual(
            _compute_annualized_return(0.15, 252, 252), 0.15, places=9
        )


if __name__ == "__main__":
    unittest.main()
