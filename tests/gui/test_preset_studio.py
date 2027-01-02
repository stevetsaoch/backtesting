"""Unit tests for Phase 10 PresetStudioState, SharedScreenerDraft, and /studio/presets."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from candidate.scoring import MultiFactorScoringSpec
from gui.studio.preset_state import (
    PresetStudioState,
    PresetValidationSummary,
    SCREENER_DRAFT_STORE,
    SHARED_SCREENER_DRAFT,
    ScreenerDraftStore,
    SharedScreenerDraft,
)
from gui.studio.presets_page import (
    register_preset_studio_page,
    resolve_screener_draft,
)
from indicator.contract import IntRange
from indicator.runtime import IndicatorBinding
from market_data.summary.screener_models import ScreenerFilterSpec
from preset.schemas import (
    FeedSubscriptionSpec,
    OptimizationSpec,
    SizingAndRiskSpec,
    WalkForwardSpec,
)
from trading_signal.contract import SignalBindingSpec
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule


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

    def test_indicator_and_composite_crud_updates_keys_and_integrity(self) -> None:
        state = PresetStudioState()
        self.assertTrue(state.is_valid, state.errors)

        # Upsert leaf field + composite DAG indicator
        state.upsert_indicator(
            IndicatorBinding(id="so", plugin_name="session_open")
        )
        state.upsert_indicator(
            IndicatorBinding(
                id="amp",
                plugin_name="session_amplitude",
                input_bindings={
                    "session_open": "so.value",
                    "session_high": "session_high.value",
                    "session_low": "session_low.value",
                },
            )
        )
        self.assertTrue(state.is_valid, state.errors)
        out_keys = state.available_output_keys()
        self.assertIn("so.value", out_keys)
        self.assertIn("amp.value", out_keys)
        self.assertIn("session_amplitude", state.toml_text)

        # Removing an indicator referenced by a watchlist rule flags integrity error
        state.remove_indicator("session_high")
        self.assertFalse(state.is_valid)
        self.assertTrue(len(state.errors) >= 1)

        summary = state.validation_summary()
        self.assertIsInstance(summary, PresetValidationSummary)
        self.assertFalse(summary.is_valid)
        self.assertNotIn("session_high.value", summary.output_keys)

    def test_watchlist_signals_scoring_feeds_and_universe_roundtrip(self) -> None:
        import datetime

        state = PresetStudioState()
        state.update_universe(symbols=("AAPL", "MSFT"), exchanges=("NASDAQ",))
        state.add_catalog_feed(
            FeedSubscriptionSpec(kind="bar", timeframe="5-MINUTE", warmup_days=10)
        )
        self.assertEqual(len(state.spec.catalog_feeds), 2)
        state.remove_catalog_feed(1)
        self.assertEqual(len(state.spec.catalog_feeds), 1)

        state.update_watchlist_cadence(
            WatchlistCadenceSpec(
                mode="fixed_time",
                snapshot_time_local=datetime.time(10, 0),
            )
        )
        state.upsert_watchlist_rule(
            WatchlistRule(column="session_low.value", operator="gt", threshold=1.0)
        )
        self.assertEqual(len(state.spec.watchlist.rules), 2)
        state.remove_watchlist_rule(1)
        self.assertEqual(len(state.spec.watchlist.rules), 1)
        state.update_watchlist_hook("custom_hook", {"top_k": 5})
        self.assertEqual(state.spec.watchlist.custom_hook, "custom_hook")
        state.update_watchlist_hook(None)
        self.assertIsNone(state.spec.watchlist.custom_hook)

        state.upsert_signal(
            SignalBindingSpec(
                id="exit_sig",
                plugin_name="stalled_high_exit",
                params={},
            )
        )
        self.assertIn("orb_entry.clv", state.available_factor_keys())
        state.remove_signal("exit_sig")

        state.update_scoring(
            MultiFactorScoringSpec(
                normalization="zscore",
                aggregation="weighted_sum",
                weights={"orb_entry.clv": 1.0},
            )
        )
        state.update_walk_forward(WalkForwardSpec(train_days=45, test_days=15, step_days=15))
        state.update_optimization(OptimizationSpec(enabled=True, n_trials=12))
        self.assertTrue(state.is_valid, state.errors)

        reloaded = PresetStudioState()
        self.assertTrue(reloaded.apply_toml_text(state.toml_text), reloaded.errors)
        self.assertEqual(reloaded.spec.universe.symbols, ("AAPL", "MSFT"))
        self.assertEqual(reloaded.spec.walk_forward.train_days, 45)
        self.assertEqual(reloaded.spec.optimization.n_trials, 12)

    def test_screener_draft_store_isolates_tokens_and_expires_stale(self) -> None:
        now = {"t": 100.0}
        store = ScreenerDraftStore(
            ttl_seconds=60.0,
            max_entries=2,
            clock=lambda: now["t"],
        )
        s1 = ScreenerFilterSpec(min_close=5.0)
        s2 = ScreenerFilterSpec(min_close=25.0)
        t1 = store.put(s1)
        t2 = store.put(s2)
        self.assertNotEqual(t1, t2)

        got1 = store.get(t1)
        got2 = store.pop(t2)
        self.assertIsNotNone(got1)
        self.assertIsNotNone(got2)
        assert got1 is not None and got2 is not None
        self.assertEqual(got1.min_close, 5.0)
        self.assertEqual(got2.min_close, 25.0)
        self.assertIsNone(store.get(t2))

        # Expire stale draft deterministically without sleep
        now["t"] = 200.0
        self.assertIsNone(store.get(t1))

        # Bounded max_entries evicts oldest
        ta = store.put(ScreenerFilterSpec(min_close=1.0))
        tb = store.put(ScreenerFilterSpec(min_close=2.0))
        tc = store.put(ScreenerFilterSpec(min_close=3.0))
        self.assertIsNone(store.get(ta))
        self.assertIsNotNone(store.get(tb))
        self.assertIsNotNone(store.get(tc))

    def test_resolve_screener_draft_and_example_preset_load(self) -> None:
        SHARED_SCREENER_DRAFT.clear()
        SCREENER_DRAFT_STORE.clear()
        self.assertIsNone(resolve_screener_draft(None))

        token_spec = ScreenerFilterSpec(min_close=42.0)
        legacy_spec = ScreenerFilterSpec(min_close=7.0)
        tok = SCREENER_DRAFT_STORE.put(token_spec)
        SHARED_SCREENER_DRAFT.set(legacy_spec)

        # Token takes precedence and pops cleanly
        resolved = resolve_screener_draft(tok)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.min_close, 42.0)

        # Fallback pops legacy singleton when draft_id missing or expired
        fallback = resolve_screener_draft("nonexistent-token")
        self.assertIsNotNone(fallback)
        assert fallback is not None
        self.assertEqual(fallback.min_close, 7.0)
        self.assertIsNone(resolve_screener_draft(None))

        # Example preset reloads validly with all 6 sections populated
        state = PresetStudioState()
        state.load_preset("consolidation_and_breakout_example")
        self.assertTrue(state.is_valid, state.errors)
        self.assertGreaterEqual(len(state.spec.indicators), 1)
        self.assertGreaterEqual(len(state.spec.watchlist.rules), 1)
        self.assertGreaterEqual(len(state.spec.signals), 1)
        self.assertTrue(len(state.available_output_keys()) >= 1)
        self.assertTrue(len(state.available_factor_keys()) >= 1)


if __name__ == "__main__":
    unittest.main()
