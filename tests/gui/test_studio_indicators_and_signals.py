"""Unit tests for Phase 9 Indicator & Signal Studio sandbox and pages."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from gui.components.plotly_chart import BG_COLOR
from gui.studio import (
    CatalogPreviewRequest,
    INDICATOR_TEMPLATE_SOURCE,
    SIGNAL_TEMPLATE_SOURCE,
    load_bars_from_parquet,
    load_catalog_preview_bars,
    register_indicator_studio_page,
    register_signal_studio_page,
    run_indicator_preview,
    run_signal_preview,
)
from gui.studio.indicator_drawer import (
    COMPOSITE_INDICATOR_TEMPLATE_SOURCE,
    INDICATOR_FIELD_TEMPLATE_SOURCE,
    IndicatorWorkbench,
    IndicatorWorkbenchCallbacks,
    IndicatorWorkbenchContext,
    available_upstream_output_refs,
    build_binding_from_workbench,
    group_indicator_summaries,
    list_indicator_plugin_sources,
)
from gui.studio.signal_drawer import (
    SignalWorkbench,
    SignalWorkbenchCallbacks,
    SignalWorkbenchContext,
    build_signal_binding_from_workbench,
    filter_signal_summaries,
    list_signal_plugin_sources,
)
from indicator.contract import unregister_indicator_plugin
from indicator.plugins.registry import list_indicator_plugin_metadata
from indicator.runtime import IndicatorBinding
from indicator.validator import save_and_reload_indicator_module
from trading_signal.contract import (
    SignalBindingSpec,
    list_signal_plugin_metadata,
    save_and_reload_signal_module,
    unregister_signal_plugin,
)
from trading_signal.plugins.registry import discover_signal_plugins


def _seed_bars_parquet(directory: Path) -> Path:
    start = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
    rows = []
    for i in range(10):
        px = 100.0 + i * 0.5
        rows.append(
            {
                "timestamp": start + datetime.timedelta(minutes=i),
                "open": px - 0.1,
                "high": px + 0.4,
                "low": px - 0.3,
                "close": px + 0.1,
                "volume": 1000.0,
            }
        )
    path = directory / "AAPL.SIM.parquet"
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


_ENTRY_EXIT_SIGNAL_SOURCE = '''
from decimal import Decimal
from nautilus_trader.model.data import Bar
from pydantic import BaseModel, ConfigDict
from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
    StopTargetSpec,
    register_signal,
)

class _PreviewSigParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

class _PreviewSigState:
    def __init__(self) -> None:
        self._i = 0

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        self._i += 1
        assert isinstance(ctx.event, Bar)
        close = ctx.event.close.as_double()
        entry = self._i == 2
        exit_ = self._i == 6
        st = (
            StopTargetSpec(
                stop_price=Decimal(str(round(close - 1.0, 2))),
                take_profit_price=Decimal(str(round(close + 2.0, 2))),
            )
            if entry
            else None
        )
        return SignalEvaluationResult(
            entry_triggered=entry,
            exit_triggered=exit_,
            factor_scores={"momentum": float(self._i)},
            stop_target=st,
        )

    def reset_session(self) -> None:
        self._i = 0

    def reset(self) -> None:
        self._i = 0

@register_signal
class _PreviewSigPlugin:
    name: str = "_studio_preview_sig"
    description: str = "Preview signal with entry, exit, stop/target, and factor."
    role: SignalRole = "both"
    params_model: type[_PreviewSigParams] = _PreviewSigParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ("momentum",)

    def create_state(self, params: _PreviewSigParams) -> SignalState:
        del params
        return _PreviewSigState()
'''


class TestStudioSandboxAndPages(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_indicator_plugin("custom_indicator")
        unregister_signal_plugin("custom_signal")
        unregister_signal_plugin("_studio_preview_sig")

    def test_indicator_preview_and_invalid_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pq_path = _seed_bars_parquet(Path(tmpdir))
            bars_df = load_bars_from_parquet(pq_path)
            self.assertEqual(len(bars_df), 10)

            res = run_indicator_preview(
                INDICATOR_TEMPLATE_SOURCE, bars_df, symbol="AAPL.SIM"
            )
            self.assertTrue(res.ok, res.diagnostics)
            self.assertEqual(res.bar_count, 10)
            self.assertIn("AAPL.SIM", res.trace_names)
            self.assertIn("custom_indicator.value", res.trace_names)
            self.assertIn("data", res.figure_dict)

            bad = run_indicator_preview("def broken(:", bars_df)
            self.assertFalse(bad.ok)
            self.assertEqual(bad.diagnostics[0].line, 1)

    def test_signal_preview_markers_stops_and_factor_pane(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pq_path = _seed_bars_parquet(Path(tmpdir))
            bars_df = load_bars_from_parquet(pq_path)

            res = run_signal_preview(
                _ENTRY_EXIT_SIGNAL_SOURCE, bars_df, symbol="AAPL.SIM"
            )
            self.assertTrue(res.ok, res.diagnostics)
            self.assertEqual(res.entry_count, 1)
            self.assertEqual(res.exit_count, 1)
            self.assertIn("Entry", res.trace_names)
            self.assertIn("Exit", res.trace_names)
            self.assertIn("Stop Price", res.trace_names)
            self.assertIn("Take Profit", res.trace_names)
            self.assertIn("factor.momentum", res.trace_names)

            bad = run_signal_preview("import subprocess\n", bars_df)
            self.assertFalse(bad.ok)
            self.assertEqual(bad.diagnostics[0].line, 1)

    def test_plugin_source_listing_and_atomic_save(self) -> None:
        self.assertTrue(
            all(not item["name"].startswith("_") for item in list_indicator_plugin_sources())
        )
        self.assertTrue(
            all(not item["name"].startswith("_") for item in list_signal_plugin_sources())
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            d = Path(tmpdir)
            r_ind = save_and_reload_indicator_module(
                INDICATOR_TEMPLATE_SOURCE, d / "custom_ind.py"
            )
            self.assertTrue(r_ind.ok, r_ind.diagnostics)
            r_sig = save_and_reload_signal_module(
                SIGNAL_TEMPLATE_SOURCE, d / "custom_sig.py"
            )
            self.assertTrue(r_sig.ok, r_sig.diagnostics)

            # Page registration helpers succeed without Postgres
            register_indicator_studio_page(plugins_dir=d)
            register_signal_studio_page(plugins_dir=d)

    def test_multi_plugin_selection_and_composite_dag_preview(self) -> None:
        intraday_src = Path("indicator/plugins/intraday.py").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmpdir:
            bars_df = load_bars_from_parquet(_seed_bars_parquet(Path(tmpdir)))

            # 1) Selecting "session_high" from multi-plugin file previews session_high
            sh_res = run_indicator_preview(
                intraday_src,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="session_high",
            )
            self.assertTrue(sh_res.ok, sh_res.diagnostics)
            self.assertEqual(sh_res.selected_plugin, "session_high")
            self.assertIn("session_high.value", sh_res.trace_names)
            self.assertNotIn("intraday_atr.value", sh_res.trace_names)
            self.assertEqual(sh_res.non_null_counts.get("value"), 10)
            self.assertIsNotNone(sh_res.latest_values.get("value"))
            self.assertEqual(
                sh_res.figure_dict["layout"]["paper_bgcolor"], BG_COLOR
            )

            # 2) Composite indicator session_amplitude with upstream IndicatorBindings
            amp_res = run_indicator_preview(
                intraday_src,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="session_amplitude",
                upstream_bindings=(
                    IndicatorBinding(id="so", plugin_name="session_open"),
                    IndicatorBinding(id="sh", plugin_name="session_high"),
                    IndicatorBinding(id="sl", plugin_name="session_low"),
                ),
                input_bindings={
                    "session_open": "so.value",
                    "session_high": "sh.value",
                    "session_low": "sl.value",
                },
            )
            self.assertTrue(amp_res.ok, amp_res.diagnostics)
            self.assertEqual(amp_res.selected_plugin, "session_amplitude")
            self.assertIn("session_amplitude.value", amp_res.trace_names)
            self.assertEqual(amp_res.non_null_counts.get("value"), 10)
            self.assertGreater(amp_res.latest_values["value"] or 0.0, 0.0)

            # Unknown plugin_name returns structured error
            missing = run_indicator_preview(
                intraday_src, bars_df, plugin_name="no_such_plugin"
            )
            self.assertFalse(missing.ok)
            self.assertTrue(len(missing.diagnostics) >= 1)

    def test_signal_preview_orb_breakout_with_indicator_bindings(self) -> None:
        sig_src = Path("trading_signal/plugins/intraday.py").read_text(encoding="utf-8")
        # Rising bars where close exceeds a fast SMA reference level
        start = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
        rows = [
            {
                "timestamp": start + datetime.timedelta(minutes=i),
                "open": 100.0 + i * 0.8,
                "high": 100.5 + i * 0.8,
                "low": 99.9 + i * 0.8,
                "close": 100.4 + i * 0.8,
                "volume": 1000.0,
            }
            for i in range(10)
        ]
        bars_df = pd.DataFrame(rows)

        res = run_signal_preview(
            sig_src,
            bars_df,
            symbol="AAPL.SIM",
            plugin_name="orb_breakout_entry",
            params_override={
                "session_high_key": "ref_high.value",
                "session_low_key": "session_low.value",
                "min_clv": 0.0,
            },
            indicator_bindings=(
                IndicatorBinding(
                    id="ref_high", plugin_name="sma", params={"period": 3}
                ),
                IndicatorBinding(id="session_low", plugin_name="session_low"),
            ),
        )
        self.assertTrue(res.ok, res.diagnostics)
        self.assertEqual(res.selected_plugin, "orb_breakout_entry")
        self.assertGreater(res.entry_count, 0)
        self.assertIn("Entry", res.trace_names)
        self.assertEqual(res.figure_dict["layout"]["paper_bgcolor"], BG_COLOR)

    def test_load_catalog_preview_bars_rth_and_eth(self) -> None:
        def _enc(vals: list[float], *, signed: bool) -> pa.Array:
            return pa.array(
                [int(round(v * 1e16)).to_bytes(16, "little", signed=signed) for v in vals],
                type=pa.binary(16),
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            catalog = Path(tmpdir)
            bar_type = "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            bar_dir = catalog / "data" / "bar" / bar_type
            bar_dir.mkdir(parents=True)
            # 08:30 ET (pre-market, 13:30 UTC) and 09:35 ET (RTH, 14:35 UTC)
            dts = [
                datetime.datetime(2026, 1, 5, 13, 30, tzinfo=datetime.timezone.utc),
                datetime.datetime(2026, 1, 5, 14, 35, tzinfo=datetime.timezone.utc),
            ]
            ts_ns = [int(dt.timestamp() * 1_000_000_000) for dt in dts]
            table = pa.table(
                {
                    "open": _enc([100.0, 101.0], signed=True),
                    "high": _enc([100.5, 101.5], signed=True),
                    "low": _enc([99.5, 100.5], signed=True),
                    "close": _enc([100.2, 101.2], signed=True),
                    "volume": _enc([500.0, 800.0], signed=False),
                    "ts_event": pa.array(ts_ns, type=pa.uint64()),
                    "ts_init": pa.array(ts_ns, type=pa.uint64()),
                }
            )
            pq.write_table(
                table,
                bar_dir / "2026-01-05T13-30-00_2026-01-05T14-35-00.parquet",
            )

            eth_df = load_catalog_preview_bars(
                CatalogPreviewRequest(
                    catalog_path=catalog,
                    bar_type_str=bar_type,
                    start_date="2026-01-05",
                    end_date="2026-01-05",
                    session="eth",
                )
            )
            rth_df = load_catalog_preview_bars(
                CatalogPreviewRequest(
                    catalog_path=catalog,
                    bar_type_str=bar_type,
                    start_date="2026-01-05",
                    end_date="2026-01-05",
                    session="rth",
                )
            )
            self.assertEqual(len(eth_df), 2)
            self.assertEqual(len(rth_df), 1)

            with self.assertRaises(ValueError):
                load_catalog_preview_bars(
                    CatalogPreviewRequest(
                        catalog_path=catalog,
                        bar_type_str="MISSING.SIM-1-MINUTE-LAST-EXTERNAL",
                    )
                )

    def test_indicator_workbench_templates_grouping_and_binding(self) -> None:
        summaries = list_indicator_plugin_metadata()
        grouped = group_indicator_summaries(summaries)
        self.assertTrue(len(grouped["builtins"]) >= 7)
        self.assertTrue(any(s.name == "bollinger_bands" for s in grouped["builtins"]))
        self.assertTrue(any(s.name == "session_open" for s in grouped["fields"]))
        self.assertTrue(any(s.name == "session_amplitude" for s in grouped["composites"]))

        filtered = group_indicator_summaries(summaries, query="amplitude")
        self.assertEqual([s.name for s in filtered["composites"]], ["session_amplitude"])
        self.assertEqual(filtered["builtins"], ())

        # Leaf and composite starter templates both validate and preview cleanly
        with tempfile.TemporaryDirectory() as tmpdir:
            bars_df = load_bars_from_parquet(_seed_bars_parquet(Path(tmpdir)))
            leaf_res = run_indicator_preview(
                INDICATOR_FIELD_TEMPLATE_SOURCE, bars_df, symbol="AAPL.SIM"
            )
            self.assertTrue(leaf_res.ok, leaf_res.diagnostics)
            self.assertEqual(leaf_res.selected_plugin, "custom_indicator")

            comp_res = run_indicator_preview(
                COMPOSITE_INDICATOR_TEMPLATE_SOURCE,
                bars_df,
                symbol="AAPL.SIM",
                upstream_bindings=(IndicatorBinding(id="base_sma", plugin_name="sma", params={"period": 2}),),
                input_bindings={"base": "base_sma.value"},
            )
            self.assertTrue(comp_res.ok, comp_res.diagnostics)
            self.assertEqual(comp_res.selected_plugin, "custom_composite")
            self.assertGreater(comp_res.non_null_counts.get("value", 0), 0)

        # Upstream output refs & binding builder
        active = (
            IndicatorBinding(id="so", plugin_name="session_open"),
            IndicatorBinding(id="sma20", plugin_name="sma", params={"period": 20}),
        )
        refs = available_upstream_output_refs(active)
        self.assertIn("so.value", refs)
        self.assertIn("sma20.value", refs)

        binding = build_binding_from_workbench(
            "custom_composite",
            '{"scale": 2.0}',
            {"base": "sma20.value", "empty": ""},
            alias="spread_2x",
        )
        self.assertEqual(binding.id, "spread_2x")
        self.assertEqual(binding.plugin_name, "custom_composite")
        self.assertEqual(binding.params, {"scale": 2.0})
        self.assertEqual(binding.input_bindings, {"base": "sma20.value"})

        with self.assertRaises(ValueError):
            build_binding_from_workbench("sma", "[]")

        # Workbench construction with callbacks and context
        captured: list[IndicatorBinding] = []
        wb = IndicatorWorkbench(
            callbacks=IndicatorWorkbenchCallbacks(on_add_to_preset=captured.append),
            context=IndicatorWorkbenchContext(active_bindings=active),
        )
        self.assertIsNotNone(wb)
        self.assertEqual(captured, [])

    def test_signal_workbench_multi_plugin_filtering_and_context_preview(self) -> None:
        discover_signal_plugins()
        summaries = list_signal_plugin_metadata()
        exits = filter_signal_summaries(summaries, query="exit")
        self.assertTrue(any(s.name == "stalled_high_exit" for s in exits))
        entries = filter_signal_summaries(summaries, query="orb_breakout")
        self.assertEqual([s.name for s in entries], ["orb_breakout_entry"])

        sig_src = Path("trading_signal/plugins/intraday.py").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmpdir:
            bars_df = load_bars_from_parquet(_seed_bars_parquet(Path(tmpdir)))

            ctx = SignalWorkbenchContext(
                indicator_bindings=(
                    IndicatorBinding(id="session_high", plugin_name="session_high"),
                    IndicatorBinding(id="session_low", plugin_name="session_low"),
                ),
            )
            entry_res = run_signal_preview(
                sig_src,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="orb_breakout_entry",
                indicator_bindings=ctx.indicator_bindings,
                watchlist_spec=ctx.watchlist_spec,
            )
            self.assertTrue(entry_res.ok, entry_res.diagnostics)
            self.assertEqual(entry_res.selected_plugin, "orb_breakout_entry")
            self.assertIn("factor.clv", entry_res.trace_names)

            exit_res = run_signal_preview(
                sig_src,
                bars_df,
                symbol="AAPL.SIM",
                plugin_name="stalled_high_exit",
                indicator_bindings=ctx.indicator_bindings,
                watchlist_spec=ctx.watchlist_spec,
            )
            self.assertTrue(exit_res.ok, exit_res.diagnostics)
            self.assertEqual(exit_res.selected_plugin, "stalled_high_exit")
            self.assertNotIn("factor.clv", exit_res.trace_names)

            missing = run_signal_preview(
                sig_src, bars_df, plugin_name="does_not_exist"
            )
            self.assertFalse(missing.ok)

        sig_binding = build_signal_binding_from_workbench(
            "orb_breakout_entry",
            '{"min_clv": 0.25}',
            alias="orb_main",
            indicator_bindings={"session_high": "sh.value", "empty": ""},
        )
        self.assertEqual(sig_binding.id, "orb_main")
        self.assertEqual(sig_binding.plugin_name, "orb_breakout_entry")
        self.assertEqual(sig_binding.params, {"min_clv": 0.25})
        self.assertEqual(sig_binding.indicator_bindings, {"session_high": "sh.value"})

        with self.assertRaises(ValueError):
            build_signal_binding_from_workbench("orb_breakout_entry", "[]")

        captured: list[SignalBindingSpec] = []
        swb = SignalWorkbench(
            callbacks=SignalWorkbenchCallbacks(on_add_to_preset=captured.append),
            context=ctx,
        )
        self.assertIsNotNone(swb)
        self.assertEqual(captured, [])


if __name__ == "__main__":
    unittest.main()
