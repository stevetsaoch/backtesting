"""Unit tests for Phase 4 SignalPlugin contract, plugins, and MultiFactorScorer."""

from __future__ import annotations

import datetime
import math
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from pydantic import ValidationError

from candidate.schemas import AggregationMethod, TieBreakingMethod
from candidate.scoring import MultiFactorScorer, MultiFactorScoringSpec
from indicator.contract import FloatRange
from indicator.runtime import IndicatorView
from trading_signal.contract import (
    PositionContext,
    SessionContext,
    SignalBindingSpec,
    SignalContext,
    SignalEvaluationResult,
    SignalPlugin,
    SignalState,
    StopTargetSpec,
    register_signal,
    save_and_reload_signal_module,
    unregister_signal_plugin,
    validate_signal_source,
)
from trading_signal.plugins import (
    discover_signal_plugins,
    get_signal_plugin,
    list_signal_plugins,
)
from trading_signal.plugins.intraday import (
    OrbBreakoutEntryPlugin,
    OrbBreakoutParams,
    StalledHighExitParams,
    StalledHighExitPlugin,
    TwoBarMomentumEntryPlugin,
    TwoBarMomentumParams,
)
from watchlist.engine import WatchlistSnapshotView

NY_TZ = ZoneInfo("America/New_York")
BAR_TYPE = BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL")


def _make_bar(
    ts_utc: datetime.datetime,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    volume: float = 100.0,
) -> Bar:
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    return Bar(
        bar_type=BAR_TYPE,
        open=Price.from_str(f"{open_px:.4f}"),
        high=Price.from_str(f"{high_px:.4f}"),
        low=Price.from_str(f"{low_px:.4f}"),
        close=Price.from_str(f"{close_px:.4f}"),
        volume=Quantity.from_str(f"{volume:.0f}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_ctx(
    bar: Bar,
    ts_utc: datetime.datetime,
    *,
    indicators: dict[str, float] | None = None,
    in_watchlist: bool = True,
    position: PositionContext | None = None,
) -> SignalContext:
    ind_map = indicators or {}
    return SignalContext(
        event=bar,
        timestamp_utc=ts_utc,
        local_dt=ts_utc.astimezone(NY_TZ),
        instrument_id="AAPL.SIM",
        indicators=IndicatorView(ind_map),
        watchlist=WatchlistSnapshotView(
            ranked_symbols=("AAPL.SIM",) if in_watchlist else (),
            snapshot_time_utc=ts_utc,
            rows={"AAPL.SIM": ind_map} if in_watchlist else {},
        ),
        session=SessionContext(trading_date_local=datetime.date(2026, 1, 5)),
        position=position,
    )


VALID_SIGNAL_SOURCE = """
from pydantic import BaseModel, ConfigDict, Field
from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
    register_signal,
)

class DummyParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    threshold: float = Field(default=1.0)

class _DummyState:
    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        del ctx
        return SignalEvaluationResult(entry_triggered=True, factor_scores={"s": 1.0})
    def reset_session(self) -> None:
        return
    def reset(self) -> None:
        return

@register_signal
class DummySignalPlugin:
    name: str = "_temp_dummy_signal_test"
    description: str = "Test signal."
    role: SignalRole = "entry"
    params_model: type[DummyParams] = DummyParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ("s",)

    def create_state(self, params: DummyParams) -> SignalState:
        del params
        return _DummyState()
"""


class TestSignalContractAndValidator(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_signal_plugin("_temp_dummy_signal_test")

    def test_protocol_and_validation(self) -> None:
        plugin = OrbBreakoutEntryPlugin()
        self.assertIsInstance(plugin, SignalPlugin)
        state = plugin.create_state(OrbBreakoutParams())
        self.assertIsInstance(state, SignalState)

        res = SignalEvaluationResult(
            entry_triggered=True,
            factor_scores={"clv": 0.75},
            stop_target=StopTargetSpec(
                stop_price=Decimal("99.0"), take_profit_price=Decimal("105.0")
            ),
        )
        self.assertTrue(res.entry_triggered)
        self.assertIsNotNone(res.stop_target)

        # Syntax error carries line number
        bad_syntax = validate_signal_source("def nope(:\n    pass\n")
        self.assertFalse(bad_syntax.ok)
        self.assertEqual(bad_syntax.diagnostics[0].line, 1)

        # Forbidden import caught
        bad_import = validate_signal_source("import subprocess\n")
        self.assertFalse(bad_import.ok)
        self.assertEqual(bad_import.diagnostics[0].line, 1)

        # Valid source does not pollute live registry
        before = {p.name for p in list_signal_plugins()}
        good = validate_signal_source(VALID_SIGNAL_SOURCE)
        after = {p.name for p in list_signal_plugins()}
        self.assertTrue(good.ok, good.diagnostics)
        self.assertEqual(good.plugin_names, ("_temp_dummy_signal_test",))
        self.assertEqual(before, after)

        # Missing default in params_model fails cleanly
        bad_params = validate_signal_source(
            VALID_SIGNAL_SOURCE.replace("default=1.0", "gt=0.0")
        )
        self.assertFalse(bad_params.ok)
        self.assertIn("params_model", bad_params.diagnostics[0].message)

    def test_save_and_reload_signal_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "dummy_signal.py"
            bad = save_and_reload_signal_module("def bad(:", target)
            self.assertFalse(bad.ok)
            self.assertFalse(target.exists())

            good = save_and_reload_signal_module(VALID_SIGNAL_SOURCE, target)
            self.assertTrue(good.ok, good.diagnostics)
            self.assertTrue(target.exists())
            self.assertEqual(
                get_signal_plugin("_temp_dummy_signal_test").name,
                "_temp_dummy_signal_test",
            )


class TestIntradaySignalPlugins(unittest.TestCase):
    def test_discovery_and_duplicate_rejection(self) -> None:
        discovered = discover_signal_plugins()
        self.assertFalse(
            any(m.rsplit(".", 1)[-1].startswith("_") for m in discovered)
        )
        for name in (
            "orb_breakout_entry",
            "two_bar_momentum_entry",
            "stalled_high_exit",
        ):
            self.assertEqual(get_signal_plugin(name).name, name)
        with self.assertRaises(KeyError):
            get_signal_plugin("example_signal")
        with self.assertRaises(ValueError):
            register_signal(OrbBreakoutEntryPlugin())

    def test_multiple_instances_orb_momentum_and_stalled_exit(self) -> None:
        # Distinct bindings share the same plugin class with independent params
        b_tight = SignalBindingSpec(
            id="orb_tight", plugin_name="orb_breakout_entry", params={"min_clv": 0.2}
        )
        b_loose = SignalBindingSpec(
            id="orb_loose", plugin_name="orb_breakout_entry", params={"min_clv": -0.5}
        )
        self.assertNotEqual(b_tight.id, b_loose.id)
        plugin = get_signal_plugin(b_tight.plugin_name)
        s_tight = plugin.create_state(plugin.params_model.model_validate(b_tight.params))
        s_loose = plugin.create_state(plugin.params_model.model_validate(b_loose.params))

        t0 = datetime.datetime(2026, 1, 5, 14, 45, tzinfo=datetime.timezone.utc)
        # close=102.0 > session_high=101.0, CLV = ((102-100)-(104-102))/4 = 0.0
        bar = _make_bar(t0, 100.5, 104.0, 100.0, 102.0)
        ctx = _make_ctx(bar, t0, indicators={"session_high": 101.0, "session_low": 99.0})
        res_tight = s_tight.evaluate(ctx)
        res_loose = s_loose.evaluate(ctx)
        self.assertFalse(res_tight.entry_triggered)
        self.assertTrue(res_loose.entry_triggered)
        self.assertAlmostEqual(res_loose.factor_scores["clv"], 0.0)
        self.assertIsNotNone(res_loose.stop_target)
        assert res_loose.stop_target is not None
        self.assertEqual(res_loose.stop_target.stop_price, Decimal("99.0"))
        self.assertEqual(res_loose.stop_target.take_profit_price, Decimal("108.0"))

        # Two-bar momentum entry
        mom = TwoBarMomentumEntryPlugin().create_state(
            TwoBarMomentumParams(min_spread=0.5)
        )
        self.assertFalse(mom.evaluate(_make_ctx(_make_bar(t0, 10, 11, 9, 10.0), t0)).entry_triggered)
        t1 = t0 + datetime.timedelta(minutes=1)
        res_mom = mom.evaluate(_make_ctx(_make_bar(t1, 10, 12, 10, 11.0), t1))
        self.assertTrue(res_mom.entry_triggered)
        self.assertAlmostEqual(res_mom.factor_scores["momentum_spread"], 1.0)
        mom.reset_session()
        self.assertFalse(mom.evaluate(_make_ctx(_make_bar(t1, 10, 16, 10, 15.0), t1)).entry_triggered)

        # Exit-only stalled_high_exit has zero factor/ranking boilerplate
        exit_plugin = StalledHighExitPlugin()
        self.assertEqual(exit_plugin.role, "exit")
        self.assertEqual(exit_plugin.factor_names, ())
        exit_state = exit_plugin.create_state(StalledHighExitParams(stall_minutes=30))
        pos = PositionContext(
            instrument_id="AAPL.SIM",
            side="long",
            quantity=Decimal("10"),
            avg_entry_price=Decimal("100.0"),
        )
        self.assertFalse(
            exit_state.evaluate(_make_ctx(_make_bar(t0, 100, 105, 100, 104), t0, position=pos)).exit_triggered
        )
        t_stalled = t0 + datetime.timedelta(minutes=30)
        res_exit = exit_state.evaluate(
            _make_ctx(_make_bar(t_stalled, 103, 104, 102, 103), t_stalled, position=pos)
        )
        self.assertTrue(res_exit.exit_triggered)
        assert res_exit.stop_target is not None
        self.assertEqual(res_exit.stop_target.exit_reason, "stalled_high")


class TestMultiFactorScorer(unittest.TestCase):
    def test_percentile_zscore_gating_and_legacy_alias(self) -> None:
        matrix = {
            "A": {"orb.clv": 0.2, "mom.spread": 1.0},
            "B": {"orb.clv": 0.8, "mom.spread": 3.0},
            "C": {"orb.clv": 0.5, "mom.spread": 2.0},
            "D": {"orb.clv": math.nan, "mom.spread": math.nan},
        }
        pct_spec = MultiFactorScoringSpec(
            normalization="percentile",
            tie_breaking=TieBreakingMethod.AVERAGE,
            aggregation="weighted_sum",
            weights={"orb.clv": 0.6, "mom.spread": 0.4},
            weight_sweeps={"orb.clv": FloatRange(low=0.1, high=1.0)},
            min_composite_score=0.5,
            max_candidates_per_bar=2,
        )
        ranked = MultiFactorScorer(pct_spec).score(matrix)
        self.assertEqual([c.instrument_id for c in ranked], ["B", "C"])
        self.assertEqual(ranked[0].rank, 1)
        self.assertAlmostEqual(ranked[0].composite_score, 1.0)

        # zscore + legacy AVGERAGE alias
        z_spec = MultiFactorScoringSpec(
            normalization="zscore",
            aggregation=AggregationMethod.AVGERAGE,  # type: ignore[arg-type]
            weights={"orb.clv": 1.0, "mom.spread": 1.0},
        )
        self.assertEqual(z_spec.aggregation, "average")
        z_ranked = MultiFactorScorer(z_spec).score(matrix)
        self.assertEqual([c.instrument_id for c in z_ranked], ["B", "C", "A"])
        self.assertGreater(z_ranked[0].composite_score, 0.0)
        self.assertAlmostEqual(z_ranked[1].composite_score, 0.0)

        # Invalid weight key / extra key rejected
        with self.assertRaises(ValidationError):
            MultiFactorScoringSpec(weights={"no_dot": 1.0})


if __name__ == "__main__":
    unittest.main()
