from __future__ import annotations

import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nautilus_trader.persistence.catalog import ParquetDataCatalog

import main as cli_main
from market_data.provider import StaticUniverseProvider
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from mission.store import InMemoryMissionStore
from preset.registry import PresetRegistry
from preset.repository import expand_preset
from runner import BacktestingRunner
from schemas import SweepConfig
from tests.backtesting.test_mission_refactor import make_test_preset


class TestPresetRegistryAndExpander(unittest.TestCase):
    def test_expand_preset_cartesian_and_invalid_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            preset = make_test_preset(Path(tmp), with_sweep=True)
            expanded = expand_preset(preset)
            self.assertEqual(len(expanded), 2)
            self.assertEqual(
                [p.indicator_field_presets[0].threshold for p in expanded],
                [0.01, 0.02],
            )
            self.assertTrue(
                all(p.indicator_field_presets[0].sweep is None for p in expanded)
            )

            bad = make_test_preset(Path(tmp), with_sweep=False)
            bad.indicator_field_presets[0].sweep = SweepConfig(
                field_name="nonexistent_field", values=[1, 2]
            )
            with self.assertRaises(ValueError):
                expand_preset(bad)

            empty_sweep = make_test_preset(Path(tmp), with_sweep=False)
            empty_sweep.indicator_field_presets[0].sweep = SweepConfig(
                field_name="threshold", values=[]
            )
            with self.assertRaises(ValueError):
                expand_preset(empty_sweep)

    def test_registry_cleans_sys_modules_on_import_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = Path(tmp)
            broken = presets_dir / "broken_preset.py"
            broken.write_text("raise RuntimeError('boom')\n", encoding="utf-8")

            registry = PresetRegistry(presets_path=presets_dir)
            with self.assertRaises(ImportError):
                registry.load_all()

            self.assertNotIn("_preset_registry_dynamic.broken_preset", sys.modules)

    def test_registry_ignores_imported_preset_reexports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = Path(tmp)
            helper = presets_dir / "_helper.py"
            helper.write_text(
                "from pathlib import Path\n"
                "from tests.backtesting.test_mission_refactor import make_test_preset\n"
                "imported_preset = make_test_preset(Path('/tmp'))\n",
                encoding="utf-8",
            )
            consumer = presets_dir / "consumer_preset.py"
            consumer.write_text(
                "import sys\n"
                f"sys.path.insert(0, {str(presets_dir)!r})\n"
                "from _helper import imported_preset\n"
                "local_preset = imported_preset.model_copy(deep=True)\n",
                encoding="utf-8",
            )

            registry = PresetRegistry(presets_path=presets_dir)
            registry.load_all()
            # Only local_preset is registered, not imported_preset
            self.assertEqual(registry.list_names(), ["consumer_preset"])
            with self.assertRaises(KeyError):
                registry.get("missing")


class _StubEngine:
    def __init__(self, *, fail_on_run: bool = False) -> None:
        self.fail_on_run = fail_on_run
        self.run_called = 0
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
        self.run_called += 1
        if self.fail_on_run:
            raise RuntimeError("engine boom")

    def dispose(self) -> None:
        self.dispose_called += 1


class TestBacktestingRunnerAndCli(unittest.TestCase):
    def _make_runner_and_store(
        self, tmp: str
    ) -> tuple[BacktestingRunner, InMemoryMissionStore, Any, Any]:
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
        )
        return runner, store, mm, run_id

    def test_rounds_zero_runs_no_missions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, store, _, run_id = self._make_runner_and_store(tmp)
            stub_engine = _StubEngine()
            with patch.object(runner, "_build_engine", return_value=stub_engine):
                runner._run_missions([MagicMock(oos=False)], max_rounds=0)
            self.assertEqual(stub_engine.run_called, 0)
            self.assertEqual(store.list_pending_missions(run_id)[0].status, "pending")

    def test_revisit_same_mission_name_and_dispose_on_success_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, store, _, run_id = self._make_runner_and_store(tmp)
            pending = store.list_pending_missions(run_id)
            mission_inbound = pending[0].to_mission_inbound()

            fake_load_result = MagicMock()
            fake_load_result.catalog = ParquetDataCatalog(tmp)
            fake_load_result.instruments = []
            fake_load_result.bars = []
            fake_loader = MagicMock()
            fake_loader.load.return_value = fake_load_result

            builder = MissionConfigBuilder(catalog_loader=fake_loader)
            m1 = builder.build(mission_inbound)
            # Second item reuses exact same name & mission id (previously UnboundLocalError)
            m2 = builder.build(mission_inbound)

            engines = [_StubEngine(), _StubEngine()]
            with (
                patch.object(runner, "_build_engine", side_effect=engines),
                patch.object(runner, "_init_actor", return_value=MagicMock()),
                patch.object(runner, "_init_strategy", return_value=MagicMock()),
                patch.object(runner, "_save_report"),
            ):
                runner._run_missions([m1, m2], max_rounds=None)

            self.assertEqual([e.run_called for e in engines], [1, 1])
            self.assertEqual([e.dispose_called for e in engines], [1, 1])
            self.assertEqual(store.list_missions(run_id, kind="is")[0].status, "completed")
            run_rec = store.get_run(run_id)
            assert run_rec is not None
            self.assertEqual(run_rec.status, "completed")

            # Failure marks mission failed and still calls engine.dispose()
            failing_engine = _StubEngine(fail_on_run=True)
            with (
                patch.object(runner, "_build_engine", return_value=failing_engine),
                patch.object(runner, "_init_actor", return_value=MagicMock()),
                patch.object(runner, "_init_strategy", return_value=MagicMock()),
                patch.object(runner, "_save_report"),
            ):
                with self.assertRaises(RuntimeError):
                    runner._run_missions([m1], max_rounds=1)

            self.assertEqual(failing_engine.dispose_called, 1)
            failed_mission = store.list_missions(run_id, kind="is")[0]
            self.assertEqual(failed_mission.status, "failed")
            self.assertIn("engine boom", failed_mission.error_message or "")

    def test_cli_parser_supports_run_id_and_new_run(self) -> None:
        parser = cli_main.build_parser()
        uid = str(uuid4())
        args = parser.parse_args(["--preset", "my_preset", "--run-id", uid, "--rounds", "2"])
        self.assertEqual(args.preset, "my_preset")
        self.assertEqual(args.run_id, uid)
        self.assertFalse(args.new_run)
        self.assertEqual(args.rounds, 2)

        args_new = parser.parse_args(["--new-run"])
        self.assertTrue(args_new.new_run)
        self.assertIsNone(args_new.run_id)


if __name__ == "__main__":
    unittest.main()
