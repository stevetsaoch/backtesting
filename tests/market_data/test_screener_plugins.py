"""Unit tests for Phase 3: custom metric and custom screener plugin system."""

from __future__ import annotations

import datetime
import math
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

import market_data.summary.screeners as screeners_pkg
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA
from market_data.summary.screener import (
    aggregate_screener_date_range,
    apply_screener_filters,
    clear_summary_caches,
    export_screener_rows_csv,
    run_screener,
)
from market_data.summary.screener_models import (
    FilterRule,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
)
from market_data.summary.screeners.protocol import (
    ScreenerContext,
    ScreenerMetricFormatKind,
)
from market_data.summary.screeners.registry import (
    discover_screener_plugins,
    get_custom_metric,
    get_screener,
    list_custom_metrics,
    list_screeners,
    register_metric,
    register_screener,
    reset_screener_plugin_registry,
    unregister_custom_metric,
    unregister_custom_screener,
)


def _make_summary_row(
    *,
    symbol: str,
    day: datetime.date,
    o: float = 100.0,
    h: float = 105.0,
    l: float = 98.0,
    c: float = 102.0,
    volume: float = 10_000.0,
    vwap: float = 101.0,
    trade_count: int = 100,
    bar_count: int = 390,
) -> dict[str, object]:
    start_et = datetime.datetime(day.year, day.month, day.day, 9, 30)
    end_et = datetime.datetime(day.year, day.month, day.day, 16, 0)
    return {
        "symbol": symbol,
        "date": day,
        "started_at_local": start_et,
        "ended_at_local": end_et,
        "started_at_utc": start_et + datetime.timedelta(hours=5),
        "ended_at_utc": end_et + datetime.timedelta(hours=5),
        "session": "rth",
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": volume,
        "vwap": vwap,
        "dollar_volume": vwap * volume,
        "trade_count": trade_count,
        "bar_count": bar_count,
    }


def _write_summary_parquet(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA)
    pq.write_table(table, path)


class TestScreenerPluginRegistryAndDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_auto_discovery_skips_underscore_template_and_loads_plugin_modules(self) -> None:
        # Default discovery must skip _example_template.py
        discovered = discover_screener_plugins(force=True)
        self.assertFalse(any("_example_template" in mod for mod in discovered))
        self.assertEqual(list_custom_metrics(), ())
        self.assertEqual(list_screeners(), ())

        # Create a temporary drop-in plugin module and an underscore-ignored module
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "_ignored_draft.py").write_text(
                "raise RuntimeError('Underscore files must never be imported!')\n",
                encoding="utf-8",
            )
            plugin_mod_name = "market_data.summary.screeners.zz_temp_auto_plugin"
            (tmp_dir / "zz_temp_auto_plugin.py").write_text(
                "from collections.abc import Sequence\n"
                "from market_data.summary.screener_models import ScreenerSymbolRow\n"
                "from market_data.summary.screeners.protocol import ScreenerMetricFormatKind\n"
                "from market_data.summary.screeners.registry import register_metric\n\n"
                "@register_metric\n"
                "class _TempAutoMetric:\n"
                "    key: str = 'temp_auto_metric'\n"
                "    label: str = 'Temp Auto'\n"
                "    unit: str = ''\n"
                "    format_kind: ScreenerMetricFormatKind = 'float'\n"
                "    def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:\n"
                "        return {r.symbol: 42.0 for r in rows}\n",
                encoding="utf-8",
            )
            orig_path = list(screeners_pkg.__path__)
            screeners_pkg.__path__.append(str(tmp_dir))
            try:
                reset_screener_plugin_registry()
                found = discover_screener_plugins(force=True)
                self.assertIn(plugin_mod_name, found)
                metric = get_custom_metric("temp_auto_metric")
                self.assertEqual(metric.label, "Temp Auto")
            finally:
                screeners_pkg.__path__[:] = orig_path
                sys.modules.pop(plugin_mod_name, None)

    def test_duplicate_and_builtin_collisions_raise_value_error(self) -> None:
        @register_metric
        class _MetricOne:
            key: str = "alpha_ratio"
            label: str = "Alpha Ratio"
            unit: str = ""
            format_kind: ScreenerMetricFormatKind = "float"

            def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                return {r.symbol: 1.0 for r in rows}

        # Duplicate custom metric key
        with self.assertRaises(ValueError):
            @register_metric
            class _MetricDup:
                key: str = "alpha_ratio"
                label: str = "Dup"
                unit: str = ""
                format_kind: ScreenerMetricFormatKind = "float"

                def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                    return {}

        # Collision with built-in metric key
        with self.assertRaises(ValueError):
            @register_metric
            class _MetricBuiltinCollision:
                key: str = "last_close"
                label: str = "Bad"
                unit: str = "$"
                format_kind: ScreenerMetricFormatKind = "price"

                def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                    return {}

        @register_screener
        class _ScreenerOne:
            name: str = "custom_alpha"
            description: str = "Test"
            default_params: dict[str, Any] = {}

            def screen(
                self, context: ScreenerContext, params: dict[str, Any]
            ) -> ScreenerResult:
                _ = params
                return ScreenerResult(
                    spec=context.spec,
                    total_symbols=len(context.rows),
                    passed_symbols=len(context.rows),
                    rows=list(context.rows),
                )

        # Duplicate custom screener name
        with self.assertRaises(ValueError):
            @register_screener
            class _ScreenerDup:
                name: str = "custom_alpha"
                description: str = "Dup"
                default_params: dict[str, Any] = {}

                def screen(
                    self, context: ScreenerContext, params: dict[str, Any]
                ) -> ScreenerResult:
                    _ = params
                    return ScreenerResult(
                        spec=context.spec,
                        total_symbols=0,
                        passed_symbols=0,
                    )

        # Unknown lookups raise KeyError
        with self.assertRaises(KeyError):
            get_custom_metric("nonexistent_metric")
        with self.assertRaises(KeyError):
            get_screener("nonexistent_screener")

        unregister_custom_metric("alpha_ratio")
        unregister_custom_screener("custom_alpha")


class TestCustomMetricAndCustomScreenerExecution(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_custom_metric_populates_extra_metrics_filters_and_csv_and_handles_non_finite(
        self,
    ) -> None:
        @register_metric
        class _LiquidityPerTradeMetric:
            key: str = "dv_per_trade"
            label: str = "$ Vol / Trade"
            unit: str = "$"
            format_kind: ScreenerMetricFormatKind = "currency"

            def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                out: dict[str, float] = {}
                for r in rows:
                    if r.symbol == "NAN_SYM":
                        out[r.symbol] = math.nan
                    elif r.symbol == "INF_SYM":
                        out[r.symbol] = math.inf
                    else:
                        out[r.symbol] = r.avg_daily_dollar_volume / max(
                            r.avg_trade_count, 1.0
                        )
                return out

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = datetime.date(2024, 1, 15)
            rows_data = [
                _make_summary_row(
                    symbol="GOOD", day=day, c=100.0, vwap=100.0, volume=50_000.0, trade_count=100
                ),  # dv_per_trade = 50_000
                _make_summary_row(
                    symbol="LOW", day=day, c=100.0, vwap=100.0, volume=500.0, trade_count=100
                ),  # dv_per_trade = 500
                _make_summary_row(
                    symbol="NAN_SYM", day=day, c=100.0, vwap=100.0, volume=50_000.0, trade_count=100
                ),
                _make_summary_row(
                    symbol="INF_SYM", day=day, c=100.0, vwap=100.0, volume=50_000.0, trade_count=100
                ),
            ]
            _write_summary_parquet(root / "1Day" / "2024-01.parquet", rows_data)

            rows, extra_metrics = aggregate_screener_date_range(
                root,
                "1Day",
                day,
                day,
                ["rth"],
            )
            self.assertIn("dv_per_trade", extra_metrics)
            by_sym = {r.symbol: r for r in rows}
            self.assertAlmostEqual(by_sym["GOOD"].extra_metrics["dv_per_trade"], 50_000.0)
            self.assertAlmostEqual(by_sym["LOW"].extra_metrics["dv_per_trade"], 500.0)
            # Non-finite values must not be merged into extra_metrics
            self.assertNotIn("dv_per_trade", by_sym["NAN_SYM"].extra_metrics)
            self.assertNotIn("dv_per_trade", by_sym["INF_SYM"].extra_metrics)

            spec = ScreenerFilterSpec(
                timeframe="1Day",
                sessions=["rth"],
                extra_rules=[
                    FilterRule(field="dv_per_trade", operator=">=", threshold=10_000.0)
                ],
            )
            result = apply_screener_filters(
                rows, spec, available_extra_metrics=extra_metrics
            )
            self.assertEqual(result.total_symbols, 4)
            self.assertEqual(result.passed_symbols, 1)
            self.assertEqual([r.symbol for r in result.rows if r.passed], ["GOOD"])

            csv_text = export_screener_rows_csv(result.rows, passed_only=True)
            lines = csv_text.splitlines()
            self.assertIn("dv_per_trade", lines[0])
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[1].startswith("GOOD,True,"))

    def test_custom_named_screener_runs_via_run_screener_with_params(self) -> None:
        @register_screener
        class _TopKReturnScreener:
            name: str = "top_k_return"
            description: str = "Select top-K symbols by period return_pct."
            default_params: dict[str, Any] = {"top_k": 1, "min_return_pct": 0.0}

            def screen(
                self, context: ScreenerContext, params: dict[str, Any]
            ) -> ScreenerResult:
                top_k = int(params["top_k"])
                min_ret = float(params["min_return_pct"])
                total = len(context.rows)
                eligible = [r for r in context.rows if r.return_pct >= min_ret]
                eligible.sort(key=lambda r: (-r.return_pct, r.symbol))
                winners = {r.symbol for r in eligible[:top_k]}
                evaluated = [
                    r.model_copy(update={"passed": r.symbol in winners})
                    for r in context.rows
                ]
                evaluated.sort(key=lambda r: (0 if r.passed else 1, -r.return_pct, r.symbol))
                funnel = [
                    ScreenerFunnelStage(label="Universe", remaining=total, eliminated=0),
                    ScreenerFunnelStage(
                        label=f"Return >= {min_ret:g}%",
                        remaining=len(eligible),
                        eliminated=total - len(eligible),
                    ),
                    ScreenerFunnelStage(
                        label=f"Top {top_k} Return",
                        remaining=len(winners),
                        eliminated=len(eligible) - len(winners),
                    ),
                ]
                return ScreenerResult(
                    spec=context.spec,
                    total_symbols=total,
                    passed_symbols=len(winners),
                    rows=evaluated,
                    funnel=funnel,
                    available_extra_metrics=list(context.available_extra_metrics),
                )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = datetime.date(2024, 1, 15)
            rows_data = [
                _make_summary_row(symbol="AAA", day=day, o=100.0, c=120.0),  # +20%
                _make_summary_row(symbol="BBB", day=day, o=100.0, c=110.0),  # +10%
                _make_summary_row(symbol="CCC", day=day, o=100.0, c=95.0),   # -5%
            ]
            _write_summary_parquet(root / "1Day" / "2024-01.parquet", rows_data)

            # Default params: top_k=1 -> AAA only
            spec_default = ScreenerFilterSpec(
                timeframe="1Day",
                sessions=["rth"],
                screener_name="top_k_return",
            )
            res_default = run_screener(
                root, spec_default, start_date=day, end_date=day
            )
            self.assertEqual(res_default.passed_symbols, 1)
            self.assertEqual(
                [r.symbol for r in res_default.rows if r.passed], ["AAA"]
            )
            self.assertEqual(len(res_default.funnel), 3)

            # Overridden screener_params: top_k=2 -> AAA, BBB
            spec_top2 = ScreenerFilterSpec(
                timeframe="1Day",
                sessions=["rth"],
                screener_name="top_k_return",
                screener_params={"top_k": 2, "min_return_pct": 5.0},
            )
            res_top2 = run_screener(root, spec_top2, start_date=day, end_date=day)
            self.assertEqual(res_top2.passed_symbols, 2)
            self.assertEqual(
                [r.symbol for r in res_top2.rows if r.passed], ["AAA", "BBB"]
            )


if __name__ == "__main__":
    unittest.main()
