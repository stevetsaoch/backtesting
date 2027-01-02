"""Unit tests for Phase 9 Indicator & Signal Studio sandbox and pages."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from gui.studio import (
    INDICATOR_TEMPLATE_SOURCE,
    SIGNAL_TEMPLATE_SOURCE,
    load_bars_from_parquet,
    register_indicator_studio_page,
    register_signal_studio_page,
    run_indicator_preview,
    run_signal_preview,
)
from gui.studio.indicators_page import list_indicator_plugin_sources
from gui.studio.signals_page import list_signal_plugin_sources
from indicator.contract import unregister_indicator_plugin
from indicator.validator import save_and_reload_indicator_module
from trading_signal.contract import (
    save_and_reload_signal_module,
    unregister_signal_plugin,
)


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


if __name__ == "__main__":
    unittest.main()
