"""Unit tests for Phase 7 three-mode optimization engine."""

from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from candidate.scoring import MultiFactorScoringSpec
from indicator.contract import FloatRange, IntRange
from indicator.runtime import IndicatorBinding
from optimization.orchestrator import OptimizationOrchestrator
from optimization.search_space import (
    bind_trial_preset,
    extract_search_axes,
    sample_trial_vectors,
)
from optimization.vectorized_screener import VectorizedTrialScreener
from preset.schemas import OptimizationSpec, PresetSpec
from trading_signal.contract import SignalBindingSpec
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec


def _make_base_preset() -> PresetSpec:
    return PresetSpec(
        name="opt_test",
        market_timezone="America/New_York",
        indicators=(
            IndicatorBinding(id="atr_ind", plugin_name="intraday_atr", params={"period": 5}),
            IndicatorBinding(id="sma_fast", plugin_name="sma", params={"period": 3}),
        ),
        watchlist=WatchlistSpec(
            cadence=WatchlistCadenceSpec(mode="continuous"),
            rules=(
                WatchlistRule(
                    column="sma_fast.value",
                    operator="gt",
                    threshold=9.0,
                    search_space=FloatRange(low=8.0, high=12.0, step=0.5),
                ),
            ),
        ),
        signals=(
            SignalBindingSpec(id="orb_a", plugin_name="orb_breakout_entry"),
            SignalBindingSpec(id="mom_b", plugin_name="two_bar_momentum_entry"),
            SignalBindingSpec(id="exit_s", plugin_name="stalled_high_exit"),
        ),
        scoring=MultiFactorScoringSpec(
            weights={"orb_a.clv": 0.5, "mom_b.momentum_spread": 0.5},
            weight_sweeps={
                "orb_a.clv": FloatRange(low=0.1, high=0.9, step=0.2),
                "mom_b.momentum_spread": FloatRange(low=0.1, high=0.9, step=0.2),
            },
        ),
        optimization=OptimizationSpec(
            enabled=True,
            sampler="random",
            n_trials=10,
            seed=7,
            use_vectorized_prescreen=True,
            prescreen_top_m=3,
            objective_metric="sharpe",
            parameter_overrides={
                "sizing_and_risk.intraday_risk_ratio": FloatRange(low=0.01, high=0.03, step=0.01),
                "indicators.sma_fast.params.period": IntRange(low=2, high=5, step=1),
            },
        ),
    )


def _make_panel_df(n_bars: int = 30) -> pd.DataFrame:
    start = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
    rows: list[dict[str, object]] = []
    for sym, offset in (("AAPL", 0.0), ("MSFT", 5.0)):
        for i in range(n_bars):
            px = 10.0 + offset + i * 0.2
            rows.append(
                {
                    "timestamp": start + datetime.timedelta(minutes=i),
                    "instrument_id": sym,
                    "open": px - 0.1,
                    "high": px + 0.3,
                    "low": px - 0.3,
                    "close": px,
                    "volume": 1000.0,
                }
            )
    return pd.DataFrame(rows)


class TestSearchSpaceAndSamplers(unittest.TestCase):
    def test_extract_bind_and_seeded_samplers(self) -> None:
        base = _make_base_preset()
        axes = extract_search_axes(base)
        sections = {a.section for a in axes}
        self.assertTrue({"indicator", "watchlist", "scoring", "risk"}.issubset(sections))

        # Bind produces immutable validated copy
        bound = bind_trial_preset(
            base,
            {
                "indicators.sma_fast.params.period": 4,
                "watchlist.rules.0.threshold": 10.5,
                "scoring.weights.orb_a.clv": 0.8,
                "sizing_and_risk.intraday_risk_ratio": 0.025,
            },
        )
        self.assertEqual(base.indicators[1].params["period"], 3)
        self.assertEqual(bound.indicators[1].params["period"], 4)
        self.assertEqual(bound.watchlist.rules[0].threshold, 10.5)
        self.assertAlmostEqual(bound.scoring.weights["orb_a.clv"], 0.8)

        # Identical sequences for fixed seed across all 3 samplers
        for kind in ("optuna_tpe", "random", "grid"):
            a = sample_trial_vectors(axes, sampler=kind, n_trials=5, seed=123)
            b = sample_trial_vectors(axes, sampler=kind, n_trials=5, seed=123)
            self.assertEqual(a, b)
            self.assertEqual(len(a), 5)


class TestVectorizedScreener(unittest.TestCase):
    def test_screens_200_trials_with_shared_indicator_cache(self) -> None:
        base = _make_base_preset()
        panel = _make_panel_df()
        screener = VectorizedTrialScreener(base, panel)

        # 200 trials varying only watchlist threshold -> shared indicators cached!
        trial_params = [
            {"watchlist.rules.0.threshold": 9.0 + (i * 0.02)} for i in range(200)
        ]
        top_5 = screener.screen(trial_params, top_m=5, objective_metric="sharpe")
        self.assertEqual(len(top_5), 5)
        self.assertEqual([r.rank for r in top_5], [1, 2, 3, 4, 5])
        self.assertGreaterEqual(screener.cache_hits, 390)
        self.assertLessEqual(screener.cache_misses, 4)


class TestOptimizationOrchestrator(unittest.TestCase):
    def test_modes_1_2_3_and_dsr_trials_count(self) -> None:
        base = _make_base_preset()
        panel = _make_panel_df()
        stage2_calls: list[int] = []

        def _fake_eval(trial_idx: int, preset: PresetSpec) -> dict[str, float]:
            del preset
            stage2_calls.append(trial_idx)
            return {"sharpe": float(trial_idx) * 0.1, "dsr": 0.5}

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # Mode 1: optuna/random
            r1 = OptimizationOrchestrator(
                base, root / "m1", trial_evaluator=_fake_eval
            ).run(mode="optuna", n_trials=4, seed=1)
            self.assertEqual(r1.trials_count, 4)
            self.assertEqual(r1.promoted_count, 4)
            self.assertTrue(r1.trials_parquet_path.is_file())
            self.assertTrue(r1.evaluations_parquet_path.is_file())
            self.assertTrue(r1.oos_summary_path.is_file())

            # Mode 2: prescreen (DSR trials_count MUST reflect full 12 pre-screen trials)
            stage2_calls.clear()
            r2 = OptimizationOrchestrator(
                base, root / "m2", panel_df=panel, trial_evaluator=_fake_eval
            ).run(mode="prescreen", n_trials=12, prescreen_top_m=3, seed=2)
            self.assertEqual(r2.trials_count, 12)
            self.assertEqual(r2.promoted_count, 3)
            self.assertEqual(len(stage2_calls), 3)
            summary2 = json.loads(r2.oos_summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary2["trials_count"], 12)
            self.assertEqual(summary2["promoted_count"], 3)

            # Mode 3: multi-factor weight optimization across 2 entry factors
            r3 = OptimizationOrchestrator(
                base, root / "m3", trial_evaluator=_fake_eval
            ).run(mode="weights", n_trials=5, seed=3)
            self.assertEqual(r3.trials_count, 5)
            self.assertTrue(r3.oos_summary_path.is_file())
            trials_df = pd.read_parquet(r3.trials_parquet_path)
            self.assertEqual(len(trials_df), 5)


if __name__ == "__main__":
    unittest.main()
