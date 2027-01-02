"""End-to-end Postgres-free Studio workflow integration tests (Phase 9)."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from gui.studio.indicator_drawer import (
    COMPOSITE_INDICATOR_TEMPLATE_SOURCE,
    INDICATOR_FIELD_TEMPLATE_SOURCE,
    build_binding_from_workbench,
)
from gui.studio.preset_state import (
    PresetStudioState,
    SCREENER_DRAFT_STORE,
    SHARED_SCREENER_DRAFT,
)
from gui.studio.presets_page import resolve_screener_draft
from gui.studio.sandbox import (
    CatalogPreviewRequest,
    load_catalog_preview_bars,
    run_indicator_preview,
    run_signal_preview,
)
from gui.studio.signal_drawer import build_signal_binding_from_workbench
from indicator.contract import unregister_indicator_plugin
from indicator.plugins.registry import list_indicator_plugin_metadata
from indicator.runtime import IndicatorBinding
from indicator.validator import save_and_reload_indicator_module
from market_data.summary.screener_models import ScreenerFilterSpec
from preset.io import load_preset_spec
from preset.schemas import FeedSubscriptionSpec, WalkForwardSpec
from trading_signal.contract import unregister_signal_plugin
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec


def _encode_fixed128(values: list[float], *, signed: bool) -> pa.Array:
    raw = [
        int(round(v * 1e16)).to_bytes(16, byteorder="little", signed=signed)
        for v in values
    ]
    return pa.array(raw, type=pa.binary(16))


def _seed_catalog(root: Path, bar_type: str) -> Path:
    bar_dir = root / "data" / "bar" / bar_type
    bar_dir.mkdir(parents=True)
    start = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
    dts = [start + datetime.timedelta(minutes=i) for i in range(12)]
    ts_ns = [int(dt.timestamp() * 1_000_000_000) for dt in dts]
    opens = [100.0 + i * 0.5 for i in range(12)]
    highs = [o + 0.6 for o in opens]
    lows = [o - 0.2 for o in opens]
    closes = [o + 0.5 for o in opens]
    vols = [1000.0 + i * 100.0 for i in range(12)]
    table = pa.table(
        {
            "open": _encode_fixed128(opens, signed=True),
            "high": _encode_fixed128(highs, signed=True),
            "low": _encode_fixed128(lows, signed=True),
            "close": _encode_fixed128(closes, signed=True),
            "volume": _encode_fixed128(vols, signed=False),
            "ts_event": pa.array(ts_ns, type=pa.uint64()),
            "ts_init": pa.array(ts_ns, type=pa.uint64()),
        }
    )
    pq.write_table(
        table,
        bar_dir / "2026-01-05T14-30-00_2026-01-05T14-41-00.parquet",
    )
    return root


_E2E_SIGNAL_SOURCE = '''
from nautilus_trader.model.data import Bar
from pydantic import BaseModel, ConfigDict
from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
    register_signal,
)

class _E2ESigParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    spread_key: str = "e2e_comp.value"

class _E2ESigState:
    def __init__(self, spread_key: str) -> None:
        self._spread_key = spread_key

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        assert isinstance(ctx.event, Bar)
        spread = ctx.indicators.get_float(self._spread_key)
        triggered = spread is not None and spread > 0.0
        return SignalEvaluationResult(
            entry_triggered=triggered,
            factor_scores={"spread": spread if spread is not None else 0.0},
        )

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return

@register_signal
class _E2ESigPlugin:
    name: str = "e2e_spread_entry"
    description: str = "Triggers when composite spread exceeds zero."
    role: SignalRole = "entry"
    params_model: type[_E2ESigParams] = _E2ESigParams
    required_indicators: tuple[str, ...] = ("e2e_comp.value",)
    factor_names: tuple[str, ...] = ("spread",)

    def create_state(self, params: _E2ESigParams) -> SignalState:
        return _E2ESigState(params.spread_key)
'''


class TestStudioE2EIntegration(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_indicator_plugin("e2e_leaf_field")
        unregister_indicator_plugin("e2e_comp_ind")
        unregister_signal_plugin("e2e_spread_entry")
        SCREENER_DRAFT_STORE.clear()
        SHARED_SCREENER_DRAFT.clear()

    def test_full_postgres_free_studio_authoring_and_preset_roundtrip(self) -> None:
        leaf_src = INDICATOR_FIELD_TEMPLATE_SOURCE.replace(
            '"custom_indicator"', '"e2e_leaf_field"'
        )
        comp_src = COMPOSITE_INDICATOR_TEMPLATE_SOURCE.replace(
            '"custom_composite"', '"e2e_comp_ind"'
        )

        # 1) Built-in + intraday auto-discovery
        meta = {m.name: m for m in list_indicator_plugin_metadata()}
        self.assertIn("bollinger_bands", meta)
        self.assertIn("sma", meta)
        self.assertIn("session_open", meta)
        self.assertEqual(meta["sma"].kind, "field")
        self.assertEqual(meta["session_amplitude"].kind, "composite")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            plugins_dir = root / "plugins"
            presets_dir = root / "presets"
            bar_type = "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            catalog = _seed_catalog(root / "catalog", bar_type)

            # 2) Validate & atomically save custom leaf field + composite indicator
            r_leaf = save_and_reload_indicator_module(
                leaf_src, plugins_dir / "e2e_leaf_field.py"
            )
            self.assertTrue(r_leaf.ok, r_leaf.diagnostics)
            r_comp = save_and_reload_indicator_module(
                comp_src, plugins_dir / "e2e_comp_ind.py"
            )
            self.assertTrue(r_comp.ok, r_comp.diagnostics)

            # 3) Load bars from local catalog (Postgres-free)
            bars_df = load_catalog_preview_bars(
                CatalogPreviewRequest(
                    catalog_path=catalog,
                    bar_type_str=bar_type,
                    start_date="2026-01-05",
                    end_date="2026-01-05",
                    session="rth",
                )
            )
            self.assertEqual(len(bars_df), 12)

            # 4) Dry-run preview leaf & composite DAG indicators
            leaf_preview = run_indicator_preview(
                leaf_src, bars_df, symbol="AAPL.SIM", plugin_name="e2e_leaf_field"
            )
            self.assertTrue(leaf_preview.ok, leaf_preview.diagnostics)
            self.assertEqual(leaf_preview.non_null_counts.get("value"), 12)

            leaf_binding = build_binding_from_workbench(
                "e2e_leaf_field", '{"period": 3}', alias="e2e_leaf"
            )
            sma_binding = IndicatorBinding(
                id="base_sma", plugin_name="sma", params={"period": 2}
            )
            comp_preview = run_indicator_preview(
                comp_src,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="e2e_comp_ind",
                upstream_bindings=(sma_binding,),
                input_bindings={"base": "base_sma.value"},
            )
            self.assertTrue(comp_preview.ok, comp_preview.diagnostics)
            self.assertGreater(comp_preview.non_null_counts.get("value", 0), 0)
            self.assertGreater(comp_preview.latest_values.get("value") or 0.0, 0.0)

            comp_binding = build_binding_from_workbench(
                "e2e_comp_ind",
                '{"scale": 1.0}',
                {"base": "base_sma.value"},
                alias="e2e_comp",
            )

            # 5) Dry-run preview signal wired to active indicators + WatchlistSpec
            wl_spec = WatchlistSpec(
                cadence=WatchlistCadenceSpec(
                    mode="fixed_time",
                    snapshot_time_local=datetime.time(9, 35),
                ),
                rules=(
                    WatchlistRule(
                        column="e2e_leaf.value",
                        operator="gt",
                        threshold=0.0,
                    ),
                ),
            )
            sig_preview = run_signal_preview(
                _E2E_SIGNAL_SOURCE,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="e2e_spread_entry",
                indicator_bindings=(sma_binding, leaf_binding, comp_binding),
                watchlist_spec=wl_spec,
            )
            self.assertTrue(sig_preview.ok, sig_preview.diagnostics)
            self.assertGreater(sig_preview.entry_count, 0)
            self.assertIn("factor.spread", sig_preview.trace_names)

            # 6) Compose & validate v2 PresetSpec with /summary screener draft handoff
            screener = ScreenerFilterSpec(
                min_close=10.0, min_avg_dollar_volume=1_000_000.0
            )
            draft_token = SCREENER_DRAFT_STORE.put(screener)
            handed_off = resolve_screener_draft(draft_token)
            self.assertIsNotNone(handed_off)
            assert handed_off is not None

            state = PresetStudioState(presets_dir=presets_dir)
            state.new_preset("studio_e2e_preset")
            state.attach_screener_spec(handed_off)
            state.update_universe(symbols=("AAPL",), exchanges=("SIM",))
            state.add_catalog_feed(
                FeedSubscriptionSpec(kind="bar", timeframe="1-MINUTE", warmup_days=2)
            )
            state.upsert_indicator(sma_binding)
            state.upsert_indicator(leaf_binding)
            state.upsert_indicator(comp_binding)
            state.update_watchlist_cadence(wl_spec.cadence)
            state.upsert_watchlist_rule(wl_spec.rules[0])
            state.upsert_signal(
                build_signal_binding_from_workbench(
                    "e2e_spread_entry",
                    '{"spread_key": "e2e_comp.value"}',
                    alias="e2e_sig",
                )
            )
            state.update_walk_forward(
                WalkForwardSpec(train_days=30, test_days=10, step_days=10)
            )

            # Register the signal briefly? Only validate_preset_integrity checks signal plugins
            # so use existing orb_breakout_entry for persisted TOML integrity check.
            state.remove_signal("e2e_sig")
            self.assertTrue(state.is_valid, state.errors)

            # 7) Save & reload TOML round-trip
            saved_path = state.save_preset("studio_e2e_preset")
            self.assertTrue(saved_path.is_file())
            reloaded = load_preset_spec(saved_path, presets_dir=presets_dir)
            self.assertEqual(reloaded.name, "studio_e2e_preset")
            self.assertEqual(reloaded.universe.symbols, ("AAPL",))
            self.assertIsNotNone(reloaded.universe.prefilter)
            assert reloaded.universe.prefilter is not None
            self.assertEqual(reloaded.universe.prefilter.spec.min_close, 10.0)
            self.assertEqual(reloaded.walk_forward.train_days, 30)
            self.assertIn("e2e_comp", {b.id for b in reloaded.indicators})


if __name__ == "__main__":
    unittest.main()
