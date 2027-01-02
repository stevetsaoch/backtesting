"""Unit tests for Phase 10 PresetStudioState, SharedScreenerDraft, and /studio/presets."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from gui.studio.preset_state import (
    PresetStudioState,
    SharedScreenerDraft,
)
from gui.studio.presets_page import register_preset_studio_page
from indicator.contract import IntRange
from market_data.summary.screener_models import ScreenerFilterSpec
from preset.schemas import OptimizationSpec, SizingAndRiskSpec


class TestPresetStudioState(unittest.TestCase):
    def test_crud_and_bidirectional_toml_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            presets_dir = Path(tmpdir)
            state = PresetStudioState(presets_dir=presets_dir)
            self.assertTrue(state.is_valid, state.errors)

            # New -> Save -> List
            state.new_preset("alpha")
            saved_path = state.save_preset()
            self.assertTrue(saved_path.is_file())
            self.assertEqual(state.list_presets(), ["alpha"])

            # Structured mutation -> TOML -> re-parse
            updated_risk = SizingAndRiskSpec.model_validate(
                {
                    **state.spec.sizing_and_risk.model_dump(),
                    "starting_balance": 250000,
                }
            )
            state.update_spec(state.spec.model_copy(update={"sizing_and_risk": updated_risk}))
            self.assertIn("starting_balance = 250000", state.toml_text)

            reloaded_ok = state.apply_toml_text(state.toml_text)
            self.assertTrue(reloaded_ok, state.errors)
            self.assertEqual(state.spec.sizing_and_risk.starting_balance, Decimal("250000"))

            # Broken reference surfaces error, preserves last valid spec, blocks save
            bad_toml = state.toml_text.replace("orb_breakout_entry", "nonexistent_signal")
            self.assertFalse(state.apply_toml_text(bad_toml))
            self.assertFalse(state.is_valid)
            self.assertEqual(state.spec.signals[0].plugin_name, "orb_breakout_entry")
            with self.assertRaises(ValueError):
                state.save_preset("should_not_exist")
            self.assertFalse((presets_dir / "should_not_exist.toml").exists())

            # Clone -> Load -> Delete
            state.load_preset("alpha")
            self.assertTrue(state.is_valid)
            state.clone_preset("alpha_clone")
            state.save_preset()
            self.assertEqual(state.list_presets(), ["alpha", "alpha_clone"])
            self.assertTrue(state.delete_preset("alpha_clone"))
            self.assertEqual(state.list_presets(), ["alpha"])

    def test_shared_screener_draft_and_trial_estimation(self) -> None:
        draft = SharedScreenerDraft()
        screener = ScreenerFilterSpec(min_close=10.0, min_avg_dollar_volume=5_000_000.0)
        draft.set(screener)
        popped = draft.pop()
        self.assertIsNotNone(popped)
        self.assertIsNone(draft.get())
        assert popped is not None

        state = PresetStudioState()
        state.attach_screener_spec(popped)
        self.assertIsNotNone(state.spec.universe.prefilter)
        assert state.spec.universe.prefilter is not None
        self.assertTrue(state.spec.universe.prefilter.enabled)
        self.assertEqual(state.spec.universe.prefilter.spec.min_close, 10.0)

        # Grid trial count estimation
        state.update_spec(
            state.spec.model_copy(
                update={
                    "optimization": OptimizationSpec(
                        enabled=True,
                        sampler="grid",
                        parameter_overrides={
                            "sizing_and_risk.open_position_maximum": IntRange(
                                low=1, high=4, step=1
                            )
                        },
                    )
                }
            )
        )
        self.assertEqual(state.estimate_trial_count(), 4)

        # Non-grid sampler returns n_trials
        state.update_spec(
            state.spec.model_copy(
                update={
                    "optimization": OptimizationSpec(
                        enabled=True,
                        sampler="optuna_tpe",
                        n_trials=25,
                    )
                }
            )
        )
        self.assertEqual(state.estimate_trial_count(), 25)

    def test_register_preset_studio_page(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            register_preset_studio_page(presets_dir=Path(tmpdir))


if __name__ == "__main__":
    unittest.main()
