"""Unit tests for Phase 5 PresetSpec v2, TOML IO, integrity checks, and run_windows."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from mission.plan import MissionExecutionPlan, RunWindowRecord, make_window_id
from mission.store.memory import InMemoryMissionStore
from preset.io import (
    DEFAULT_PRESETS_DIR,
    dump_preset_toml,
    load_preset_spec,
    save_preset_spec,
    validate_preset_integrity,
)
from preset.schemas import PresetSpec, QuickTestSpec, SizingAndRiskSpec, WalkForwardSpec
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec


class TestPresetSpecAndIO(unittest.TestCase):
    def test_sizing_and_risk_native_decimal_coercion(self) -> None:
        cfg = SizingAndRiskSpec(
            starting_balance=50000,  # type: ignore[arg-type]
            fee_per_share=0.005,  # type: ignore[arg-type]
            minimum_fee_per_order="1.25",  # type: ignore[arg-type]
            stop_price_buffer=Decimal("0.03"),
        )
        self.assertEqual(cfg.starting_balance, Decimal("50000"))
        self.assertEqual(cfg.fee_per_share, Decimal("0.005"))
        self.assertEqual(cfg.minimum_fee_per_order, Decimal("1.25"))
        self.assertEqual(cfg.stop_price_buffer, Decimal("0.03"))
        with self.assertRaises(ValidationError):
            SizingAndRiskSpec(starting_balance=True)  # type: ignore[arg-type]

    def test_example_preset_loads_validates_and_roundtrips(self) -> None:
        example_path = DEFAULT_PRESETS_DIR / "consolidation_and_breakout_example.toml"
        spec = load_preset_spec(example_path)
        self.assertEqual(spec.schema_version, 2)
        self.assertIsInstance(spec.walk_forward, WalkForwardSpec)
        self.assertIsInstance(spec.walk_forward.quick_test, QuickTestSpec)
        validate_preset_integrity(spec)

        dumped = dump_preset_toml(spec)
        # Native unquoted numbers preserved
        self.assertIn("starting_balance = 100000", dumped)
        self.assertNotIn('starting_balance = "100000"', dumped)
        self.assertIn("fee_per_share = 0.005", dumped)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "roundtrip.toml"
            save_preset_spec(spec, out_path)
            reloaded = load_preset_spec(out_path)
            self.assertEqual(reloaded, spec)

    def test_schema_and_integrity_reject_invalid_configs(self) -> None:
        base = load_preset_spec(
            DEFAULT_PRESETS_DIR / "consolidation_and_breakout_example.toml"
        )
        # Unknown key rejected
        with self.assertRaises(ValidationError):
            PresetSpec.model_validate({**base.model_dump(), "unexpected_field": 123})

        # Empty signals rejected
        with self.assertRaises(ValidationError):
            PresetSpec.model_validate({**base.model_dump(), "signals": ()})

        # Duplicate indicator ID rejected
        with self.assertRaises(ValidationError):
            PresetSpec.model_validate(
                {**base.model_dump(), "indicators": (*base.indicators, base.indicators[0])}
            )

        # Misspelled indicator plugin
        bad_ind = base.model_copy(
            update={
                "indicators": (
                    base.indicators[0].model_copy(update={"plugin_name": "no_such_ind"}),
                    *base.indicators[1:],
                )
            }
        )
        with self.assertRaisesRegex(ValueError, "no_such_ind"):
            validate_preset_integrity(bad_ind)

        # Misspelled watchlist column
        bad_wl = base.model_copy(
            update={
                "watchlist": WatchlistSpec(
                    cadence=WatchlistCadenceSpec(mode="continuous"),
                    rules=(
                        WatchlistRule(
                            column="missing.value", operator="gt", threshold=0.0
                        ),
                    ),
                )
            }
        )
        with self.assertRaisesRegex(ValueError, "missing.value"):
            validate_preset_integrity(bad_wl)

        # Unknown scoring factor key
        bad_score = base.model_copy(
            update={
                "scoring": base.scoring.model_copy(
                    update={"weights": {"orb_entry.nonexistent": 1.0}}
                )
            }
        )
        with self.assertRaisesRegex(ValueError, "orb_entry.nonexistent"):
            validate_preset_integrity(bad_score)

        # Misspelled signal plugin
        bad_sig = base.model_copy(
            update={
                "signals": (
                    base.signals[0].model_copy(update={"plugin_name": "no_such_sig"}),
                )
            }
        )
        with self.assertRaisesRegex(ValueError, "no_such_sig"):
            validate_preset_integrity(bad_sig)


class TestMissionExecutionPlanAndRunWindows(unittest.TestCase):
    def test_init_sql_has_idempotent_run_windows_ddl(self) -> None:
        sql = Path("mission/sql/init.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS backtesting.run_windows", sql)
        self.assertIn("UNIQUE (run_id, cycle, kind, data_start_datetime, data_end_datetime)", sql)

    def test_in_memory_run_windows_and_plan(self) -> None:
        run_id = uuid4()
        start = datetime.datetime(2026, 1, 1, 0, 0)
        end = datetime.datetime(2026, 3, 1, 0, 0)
        wid_is = make_window_id("c1", "is", start, end)
        wid_oos = make_window_id("c1", "oos", end, datetime.datetime(2026, 4, 1, 0, 0))

        store = InMemoryMissionStore()
        win_is = RunWindowRecord(
            run_id=run_id,
            window_id=wid_is,
            cycle="c1",
            kind="is",
            data_start_datetime=start,
            data_end_datetime=end,
            symbols=("AAPL.SIM", "MSFT.SIM"),
        )
        win_oos = RunWindowRecord(
            run_id=run_id,
            window_id=wid_oos,
            cycle="c1",
            kind="oos",
            data_start_datetime=end,
            data_end_datetime=datetime.datetime(2026, 4, 1, 0, 0),
            symbols=("AAPL.SIM",),
        )
        store.save_run_windows(run_id, [win_is, win_oos])

        loaded = store.get_run_window(run_id, wid_is)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.symbols, ("AAPL.SIM", "MSFT.SIM"))
        self.assertEqual(len(store.list_run_windows(run_id)), 2)
        self.assertEqual(len(store.list_run_windows(run_id, kind="oos")), 1)

        spec = load_preset_spec(
            DEFAULT_PRESETS_DIR / "consolidation_and_breakout_example.toml"
        )
        plan = MissionExecutionPlan(
            run_id=run_id,
            mission_id="0",
            name="m0",
            cycle="c1",
            kind="is",
            window_id=wid_is,
            preset_index=0,
            preset_spec=spec,
            mode="quick",
            data_start_datetime=start,
            data_end_datetime=end,
        )
        self.assertEqual(plan.window_id, wid_is)
        self.assertNotIn("symbols", MissionExecutionPlan.model_fields)


if __name__ == "__main__":
    unittest.main()
