from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pandas as pd

import main as main_cli
from event.schemas import (
    EventEnvelope,
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
    PositionClosedPayload,
    SessionEndedPayload,
)
from event.store import InMemoryEventStore
from market_data.provider.universe import StaticUniverseProvider
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from mission.schemas import MissionRecord
from mission.store import InMemoryMissionStore
from oos.metrics import (
    attach_deflated_sharpe_ratios,
    compute_preset_metrics,
    compute_wfe,
)
from oos.orchestrator import OOSOrchestrator
from oos.schemas import OOSRunSummary, OOSSelectionConfig, PresetMetrics
from oos.selector import (
    SELECTOR_REGISTRY,
    infer_sweep_coordinates,
)
from preset.expander import expand_preset
from preset.loader import load_preset
from preset.schemas import Preset
from schemas import NautilusConfig, VenueEnvConfig

EXAMPLE_TOML = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "examples"
    / "consolidation_and_breakout_example.toml"
)


def _venue_defaults() -> VenueEnvConfig:
    return VenueEnvConfig(
        name="SIM",
        oms_type="NETTING",
        account_type="MARGIN",
        base_currency="USD",
        starting_balances=100_000.0,
        prob_fill_on_limit=0.8,
        prob_slippage=0.25,
        random_seed=42,
        fee_model_path="fee.fee:IbkrTieredFeeModel",
        fee_model_config_path="fee.fee:IbkrTieredFeeConfig",
        base_latency_nanos=0,
    )


def _nautilus_defaults() -> NautilusConfig:
    return NautilusConfig(
        catalog_path="/tmp/test_catalog",
        record_path="/tmp/test_record",
    )


def _load_example_preset() -> Preset:
    return load_preset(
        EXAMPLE_TOML,
        presets_dir=EXAMPLE_TOML.parent,
        venue_defaults=_venue_defaults(),
        nautilus_defaults=_nautilus_defaults(),
    )


def _append_mission_events(
    store: InMemoryEventStore,
    *,
    run_id: UUID,
    mission_id: str,
    starting_balance: Decimal,
    daily_balances: list[tuple[datetime.date, Decimal]],
    trade_pnls: list[Decimal],
) -> None:
    run_id_str = str(run_id)
    seq = 0
    envelopes: list[EventEnvelope] = []
    start_dt = datetime.datetime.combine(
        daily_balances[0][0] if daily_balances else datetime.date(2020, 1, 2),
        datetime.time(14, 30),
    )
    envelopes.append(
        EventEnvelope(
            seq=seq,
            run_id=run_id_str,
            mission_id=mission_id,
            event_type=EventType.MISSION_STARTED,
            timestamp_utc=start_dt,
            payload=MissionStartedPayload(
                preset_name=f"m_{mission_id}",
                universe_size=1,
                starting_balance=starting_balance,
            ),
        )
    )
    seq += 1

    prev_bal = starting_balance
    for day, bal in daily_balances:
        envelopes.append(
            EventEnvelope(
                seq=seq,
                run_id=run_id_str,
                mission_id=mission_id,
                event_type=EventType.SESSION_ENDED,
                timestamp_utc=datetime.datetime.combine(day, datetime.time(21, 0)),
                payload=SessionEndedPayload(
                    trading_date_et=day,
                    ending_balance=bal,
                    realized_pnl=bal - prev_bal,
                    trades_executed=1,
                ),
            )
        )
        prev_bal = bal
        seq += 1

    for idx, pnl in enumerate(trade_pnls):
        envelopes.append(
            EventEnvelope(
                seq=seq,
                run_id=run_id_str,
                mission_id=mission_id,
                event_type=EventType.POSITION_CLOSED,
                timestamp_utc=start_dt + datetime.timedelta(minutes=idx + 1),
                symbol="AAPL.SIM",
                trade_id=f"t-{mission_id}-{idx}",
                payload=PositionClosedPayload(
                    opening_order_id=f"o-{mission_id}-{idx}",
                    realized_pnl=pnl,
                ),
            )
        )
        seq += 1

    envelopes.append(
        EventEnvelope(
            seq=seq,
            run_id=run_id_str,
            mission_id=mission_id,
            event_type=EventType.MISSION_ENDED,
            timestamp_utc=start_dt + datetime.timedelta(days=max(1, len(daily_balances))),
            payload=MissionEndedPayload(
                status="completed",
                ending_balance=prev_bal,
                total_trades=len(trade_pnls),
            ),
        )
    )
    store.append_events(run_id_str, mission_id, envelopes)


class _DummyCatalogLoader:
    def load(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("Not used in unit tests")


class _FakeOOSRunner:
    """Marks pending OOS missions completed and emits synthetic OOS events."""

    def __init__(
        self,
        *,
        run_id: UUID,
        manager: MissionManager,
        event_store: InMemoryEventStore,
        oos_daily_returns_by_preset: dict[int, list[Decimal]],
    ) -> None:
        self._run_id = run_id
        self._manager = manager
        self._event_store = event_store
        self._returns = oos_daily_returns_by_preset
        self.executed_mission_ids: list[str] = []

    def oos_run(self, *, symbol_size: int | None = None) -> None:
        pending = self._manager._store.list_pending_missions(self._run_id, kind="oos")
        for m in pending:
            assert m.preset_index is not None
            assert m.config is not None
            self.executed_mission_ids.append(m.mission_id)
            prior = self._manager.get_last_completed_balance(self._run_id, m.name)
            start_bal = (
                prior
                if prior is not None
                else Decimal(str(m.config.trading_rule_preset.balance))
            )
            deltas = self._returns.get(m.preset_index, [Decimal("500"), Decimal("400")])
            bal = start_bal
            daily: list[tuple[datetime.date, Decimal]] = []
            base_date = m.data_start_datetime.date()
            for i, d in enumerate(deltas):
                bal += d
                daily.append((base_date + datetime.timedelta(days=i), bal))
            _append_mission_events(
                self._event_store,
                run_id=self._run_id,
                mission_id=m.mission_id,
                starting_balance=start_bal,
                daily_balances=daily,
                trade_pnls=deltas,
            )
            self._manager.mark_completed(
                self._run_id, m.mission_id, ending_balance=bal
            )


class TestOOSMetrics(unittest.TestCase):
    def test_stitched_multi_mission_metrics_and_wfe(self) -> None:
        run_id = uuid4()
        store = InMemoryEventStore()
        preset = expand_preset(_load_example_preset())[0]

        m1 = MissionRecord(
            run_id=run_id,
            mission_id="1",
            name="c|1|is|prest|1",
            cycle="1",
            kind="is",
            preset_index=1,
            data_start_datetime=datetime.datetime(2020, 1, 2, 14, 30),
            data_end_datetime=datetime.datetime(2020, 1, 31, 21, 0),
            config=preset,
            status="completed",
            ending_balance=Decimal("102000"),
        )
        m2 = MissionRecord(
            run_id=run_id,
            mission_id="2",
            name="c|1|is|prest|1",
            cycle="1",
            kind="is",
            preset_index=1,
            data_start_datetime=datetime.datetime(2020, 2, 3, 14, 30),
            data_end_datetime=datetime.datetime(2020, 2, 28, 21, 0),
            config=preset,
            status="completed",
            ending_balance=Decimal("105000"),
        )
        _append_mission_events(
            store,
            run_id=run_id,
            mission_id="1",
            starting_balance=Decimal("100000"),
            daily_balances=[
                (datetime.date(2020, 1, 2), Decimal("101500")),
                (datetime.date(2020, 1, 3), Decimal("100500")),
                (datetime.date(2020, 1, 6), Decimal("102000")),
            ],
            trade_pnls=[Decimal("1500"), Decimal("-1000"), Decimal("1500")],
        )
        _append_mission_events(
            store,
            run_id=run_id,
            mission_id="2",
            starting_balance=Decimal("102000"),
            daily_balances=[
                (datetime.date(2020, 2, 3), Decimal("103500")),
                (datetime.date(2020, 2, 4), Decimal("105000")),
            ],
            trade_pnls=[Decimal("1500"), Decimal("1500")],
        )

        metrics = compute_preset_metrics(
            run_id=run_id,
            cycle="1",
            kind="is",
            preset_index=1,
            missions=[m2, m1],  # intentionally unsorted
            event_store=store,
        )
        self.assertEqual(metrics.mission_ids, ["1", "2"])
        self.assertEqual(metrics.starting_balance, Decimal("100000"))
        self.assertEqual(metrics.ending_balance, Decimal("105000"))
        self.assertAlmostEqual(metrics.total_return, 0.05, places=6)
        self.assertEqual(metrics.trading_days, 5)
        self.assertEqual(metrics.trade_count, 5)
        self.assertEqual(metrics.win_count, 4)
        self.assertEqual(metrics.loss_count, 1)
        self.assertAlmostEqual(metrics.win_rate, 0.8, places=6)
        self.assertAlmostEqual(metrics.profit_factor, 6.0, places=6)
        self.assertGreater(metrics.sharpe_ratio, 0.0)
        self.assertGreater(metrics.max_drawdown, 0.0)
        self.assertLess(metrics.max_drawdown, 0.02)

        # WFE ratio
        oos_m = metrics.model_copy(
            update={
                "kind": "oos",
                "annualized_return": metrics.annualized_return * 0.6,
                "sharpe_ratio": metrics.sharpe_ratio * 0.7,
            }
        )
        wfe_ret, wfe_sr = compute_wfe(metrics, oos_m)
        self.assertIsNotNone(wfe_ret)
        self.assertIsNotNone(wfe_sr)
        assert wfe_ret is not None and wfe_sr is not None
        self.assertAlmostEqual(wfe_ret, 0.6, places=6)
        self.assertAlmostEqual(wfe_sr, 0.7, places=6)

        # Non-positive IS denominator returns None
        neg_is = metrics.model_copy(update={"annualized_return": -0.1, "sharpe_ratio": -0.5})
        self.assertEqual(compute_wfe(neg_is, oos_m), (None, None))

    def test_deflated_sharpe_ratio_penalizes_more_trials(self) -> None:
        run_id = uuid4()
        base = PresetMetrics(
            run_id=run_id,
            cycle="1",
            kind="is",
            preset_index=1,
            starting_balance=Decimal("100000"),
            ending_balance=Decimal("110000"),
            total_return=0.10,
            annualized_return=0.20,
            sharpe_ratio=1.5,
            sortino_ratio=2.0,
            calmar_ratio=2.0,
            max_drawdown=0.05,
            volatility=0.12,
            trade_count=30,
            win_count=18,
            loss_count=12,
            win_rate=0.6,
            profit_factor=1.8,
            expectancy=333.3,
            return_skewness=0.0,
            return_kurtosis=3.0,
            trading_days=60,
        )
        few = attach_deflated_sharpe_ratios(
            [
                base,
                base.model_copy(update={"preset_index": 2, "sharpe_ratio": 0.5}),
            ]
        )
        many = attach_deflated_sharpe_ratios(
            [base]
            + [
                base.model_copy(
                    update={"preset_index": i, "sharpe_ratio": 0.5 + (i % 3) * 0.2}
                )
                for i in range(2, 25)
            ]
        )
        assert few[0].deflated_sharpe_ratio is not None
        assert many[0].deflated_sharpe_ratio is not None
        self.assertGreater(few[0].deflated_sharpe_ratio, many[0].deflated_sharpe_ratio)


class TestOOSSelectors(unittest.TestCase):
    def test_infer_sweep_coordinates_from_example_toml(self) -> None:
        expanded = expand_preset(_load_example_preset())
        indexed = {idx: p for idx, p in enumerate(expanded, start=1)}
        coords = infer_sweep_coordinates(indexed)
        self.assertEqual(len(coords), 4)
        # 2x2 sweep -> 2 varying axes, all 4 distinct coordinate pairs
        coord_tuples = {tuple(sorted(c.items())) for c in coords.values()}
        self.assertEqual(len(coord_tuples), 4)
        for c in coords.values():
            self.assertEqual(len(c), 2)

    def test_plateau_selector_prefers_stable_plateau_over_isolated_spike(self) -> None:
        run_id = uuid4()

        def _mk(idx: int, sharpe: float, calmar: float) -> PresetMetrics:
            return PresetMetrics(
                run_id=run_id,
                cycle="1",
                kind="is",
                preset_index=idx,
                starting_balance=Decimal("100000"),
                ending_balance=Decimal("110000"),
                total_return=0.10,
                annualized_return=0.20,
                sharpe_ratio=sharpe,
                sortino_ratio=sharpe,
                calmar_ratio=calmar,
                max_drawdown=0.08,
                volatility=0.10,
                trade_count=25,
                win_count=15,
                loss_count=10,
                win_rate=0.6,
                profit_factor=1.6,
                expectancy=200.0,
                trading_days=60,
                deflated_sharpe_ratio=0.8,
            )

        # 1D grid x in {0, 1, 2, 3, 4}:
        # x=0 (idx=1): isolated spike (Sharpe 2.2), neighbor x=1 is terrible (-0.5)
        # x=2,3,4 (idx=3,4,5): broad plateau around Sharpe 1.8 -> x=3 (idx=4) is plateau center
        metrics = [
            _mk(1, 2.2, 2.2),
            _mk(2, -0.5, -0.5),
            _mk(3, 1.8, 1.8),
            _mk(4, 1.9, 1.9),
            _mk(5, 1.8, 1.8),
        ]
        coords = {1: {"x": 0}, 2: {"x": 1}, 3: {"x": 2}, 4: {"x": 3}, 5: {"x": 4}}
        cfg = OOSSelectionConfig(selector="plateau_risk", top_k=1, plateau_weight=0.4)

        plateau_evals = SELECTOR_REGISTRY["plateau_risk"].select(
            metrics, sweep_coords=coords, config=cfg
        )
        selected_plateau = [e.metrics.preset_index for e in plateau_evals if e.selected]
        self.assertEqual(selected_plateau, [4])

        # Pure Sharpe selector picks the isolated spike (idx=1)
        sharpe_evals = SELECTOR_REGISTRY["sharpe"].select(
            metrics,
            sweep_coords=coords,
            config=cfg.model_copy(update={"selector": "sharpe"}),
        )
        selected_sharpe = [e.metrics.preset_index for e in sharpe_evals if e.selected]
        self.assertEqual(selected_sharpe, [1])

    def test_quality_gates_and_fallback_behavior(self) -> None:
        run_id = uuid4()
        weak = PresetMetrics(
            run_id=run_id,
            cycle="1",
            kind="is",
            preset_index=1,
            starting_balance=Decimal("100000"),
            ending_balance=Decimal("101000"),
            total_return=0.01,
            annualized_return=0.04,
            sharpe_ratio=1.2,
            sortino_ratio=1.5,
            calmar_ratio=0.5,
            max_drawdown=0.35,  # violates max_drawdown=0.25
            volatility=0.10,
            trade_count=3,  # violates min_trades=10
            win_count=2,
            loss_count=1,
            win_rate=0.66,
            profit_factor=1.5,
            expectancy=100.0,
            trading_days=20,
        )
        cfg_strict = OOSSelectionConfig(min_trades=10, max_drawdown=0.25, allow_fallback=False)
        evals_strict = SELECTOR_REGISTRY["plateau_risk"].select(
            [weak], sweep_coords={1: {}}, config=cfg_strict
        )
        self.assertFalse(evals_strict[0].passed_gates)
        self.assertFalse(evals_strict[0].selected)
        self.assertGreaterEqual(len(evals_strict[0].failed_gate_reasons), 2)

        cfg_fallback = cfg_strict.model_copy(update={"allow_fallback": True})
        evals_fb = SELECTOR_REGISTRY["plateau_risk"].select(
            [weak], sweep_coords={1: {}}, config=cfg_fallback
        )
        self.assertTrue(evals_fb[0].selected)
        self.assertTrue(evals_fb[0].is_fallback)
        self.assertEqual(evals_fb[0].rank, 1)


class TestOOSMaterializationAndOrchestrator(unittest.TestCase):
    def _build_manager(
        self,
        store: InMemoryMissionStore,
        *,
        cycle: int = 1,
        embargo_days: int = 0,
    ) -> MissionManager:
        builder = MissionConfigBuilder(catalog_loader=_DummyCatalogLoader())  # type: ignore[arg-type]
        return MissionManager(
            store=store,
            builder=builder,
            preset_name="consolidation_and_breakout_example",
            window_size=1,
            window_unit="month",
            is_window_size=1,
            oos_window_size=1,
            cycle=cycle,
            start_date=datetime.date(2020, 1, 1),
            universe_provider=StaticUniverseProvider(["AAPL", "MSFT"]),
            embargo_days=embargo_days,
        )

    def test_embargo_days_shifts_oos_start(self) -> None:
        store = InMemoryMissionStore()
        manager = self._build_manager(store, cycle=1, embargo_days=5)
        run_id = manager.prepare_run(_load_example_preset(), new_run=True)

        is_missions = store.list_missions(run_id, kind="is")
        oos_missions = store.list_missions(run_id, kind="oos")
        self.assertEqual(is_missions[0].data_start_datetime.date(), datetime.date(2020, 1, 1))
        self.assertEqual(is_missions[0].data_end_datetime.date(), datetime.date(2020, 1, 31))
        # Without embargo OOS starts 2020-02-01; with 5 calendar days fallback -> 2020-02-06
        self.assertEqual(oos_missions[0].data_start_datetime.date(), datetime.date(2020, 2, 6))
        self.assertEqual(oos_missions[0].data_end_datetime.date(), datetime.date(2020, 2, 29))

        # Excessive embargo fails fast
        bad_manager = self._build_manager(InMemoryMissionStore(), cycle=1, embargo_days=40)
        with self.assertRaises(ValueError):
            bad_manager.prepare_run(_load_example_preset(), new_run=True)

    def test_materialize_oos_top_k_and_idempotency(self) -> None:
        store = InMemoryMissionStore()
        manager = self._build_manager(store, cycle=1)
        run_id = manager.prepare_run(_load_example_preset(), new_run=True)

        # Before materialization, pending OOS list is empty (placeholder has config=None)
        self.assertEqual(store.list_pending_missions(run_id, kind="oos"), [])

        mat = manager.materialize_oos_missions(run_id, "1", [2, 4])
        self.assertEqual(len(mat), 2)
        self.assertEqual(mat[0].name, "c|1|oos|r|1|prest|2")
        self.assertEqual(mat[1].name, "c|1|oos|r|2|prest|4")
        self.assertEqual(len(store.list_pending_missions(run_id, kind="oos")), 2)

        # Idempotent re-call does not duplicate rows
        mat_again = manager.materialize_oos_missions(run_id, "1", [2, 4])
        self.assertEqual(len(mat_again), 2)
        self.assertEqual(len(store.list_missions(run_id, kind="oos")), 2)

    def test_end_to_end_orchestrator_and_artifacts(self) -> None:
        store = InMemoryMissionStore()
        event_store = InMemoryEventStore()
        manager = self._build_manager(store, cycle=1)
        run_id = manager.prepare_run(_load_example_preset(), new_run=True)

        # Complete all 4 IS missions (2x2 sweep) with preset 3 clearly winning
        is_missions = store.list_missions(run_id, kind="is")
        self.assertEqual(len(is_missions), 4)
        daily_gains = {
            1: [Decimal("100"), Decimal("-50"), Decimal("100"), Decimal("50")],
            2: [Decimal("200"), Decimal("-50"), Decimal("200"), Decimal("150")],
            3: [Decimal("400"), Decimal("410"), Decimal("390"), Decimal("400")],
            4: [Decimal("300"), Decimal("100"), Decimal("400"), Decimal("200")],
        }
        for m in is_missions:
            assert m.preset_index is not None
            bal = Decimal("100000")
            daily: list[tuple[datetime.date, Decimal]] = []
            gains = daily_gains[m.preset_index]
            for i, g in enumerate(gains):
                bal += g
                daily.append((datetime.date(2020, 1, 2 + i), bal))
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
                3: [Decimal("300"), Decimal("200"), Decimal("350"), Decimal("250")],
            },
        )
        cfg = OOSSelectionConfig(
            selector="plateau_risk",
            top_k=1,
            min_trades=2,
            max_drawdown=0.25,
            min_profit_factor=1.0,
        )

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
            summary = orchestrator.run()

            self.assertEqual(summary.oos_status, "completed")
            self.assertEqual(len(summary.cycles), 1)
            c1 = summary.cycles[0]
            self.assertEqual(c1.status, "completed")
            self.assertEqual(c1.selected_preset_indices, [3])
            self.assertEqual(len(fake_runner.executed_mission_ids), 1)
            self.assertIn(3, c1.wfe_return_ratio)
            self.assertIsNotNone(c1.wfe_return_ratio[3])

            # Check run & store state
            run_rec = store.get_run(run_id)
            assert run_rec is not None
            self.assertEqual(run_rec.status, "completed")
            self.assertEqual(run_rec.oos_status, "completed")
            self.assertEqual(len(store.list_oos_selections(run_id)), 1)
            self.assertEqual(len(store.list_preset_evaluations(run_id, kind="is")), 4)
            self.assertEqual(len(store.list_preset_evaluations(run_id, kind="oos")), 1)

            # Check disk artifacts for GUI consumption
            summary_json = out_dir / "oos_summary.json"
            evals_parquet = out_dir / "preset_evaluations.parquet"
            self.assertTrue(summary_json.is_file())
            self.assertTrue(evals_parquet.is_file())
            parsed = OOSRunSummary.model_validate(
                json.loads(summary_json.read_text(encoding="utf-8"))
            )
            self.assertEqual(parsed.run_id, run_id)
            df = pd.read_parquet(evals_parquet)
            self.assertEqual(len(df), 5)  # 4 IS + 1 OOS

    def test_skip_oos_lifecycle_and_cli_parser(self) -> None:
        store = InMemoryMissionStore()
        manager = self._build_manager(store, cycle=1)
        run_id = manager.prepare_run(_load_example_preset(), new_run=True)

        for m in store.list_missions(run_id, kind="is"):
            manager.mark_completed(run_id, m.mission_id, ending_balance=Decimal("100000"))

        # With require_oos=True, run stays active until OOS finishes or is skipped
        self.assertFalse(manager.finalize_run_if_done(run_id, require_oos=True))
        rec = store.get_run(run_id)
        assert rec is not None
        self.assertEqual(rec.status, "active")

        # Marking OOS skipped completes the run
        self.assertTrue(manager.finalize_run_if_done(run_id, mark_oos_skipped=True))
        rec2 = store.get_run(run_id)
        assert rec2 is not None
        self.assertEqual(rec2.status, "completed")
        self.assertEqual(rec2.oos_status, "skipped")

        # CLI flags parse cleanly
        parser = main_cli.build_parser()
        args = parser.parse_args(
            [
                "--run-id",
                str(run_id),
                "--oos-only",
                "--oos-selector",
                "composite",
                "--oos-top-k",
                "2",
                "--oos-min-trades",
                "5",
                "--oos-max-drawdown",
                "0.2",
                "--oos-plateau-weight",
                "0.4",
                "--embargo-days",
                "3",
                "--allow-fallback",
            ]
        )
        self.assertTrue(args.oos_only)
        self.assertEqual(args.oos_selector, "composite")
        self.assertEqual(args.oos_top_k, 2)
        self.assertEqual(args.embargo_days, 3)
        self.assertTrue(args.allow_fallback)


if __name__ == "__main__":
    unittest.main()
