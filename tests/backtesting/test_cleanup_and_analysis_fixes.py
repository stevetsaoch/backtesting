from __future__ import annotations

import ast
import datetime
import inspect
import pathlib
import tomllib
import types
import unittest
from typing import Any
from unittest.mock import MagicMock

import duckdb
import numpy as np
import pandas as pd

import actor.base as actor_base
import indicator.indicator as indicator_mod
import market_data.provider.catalog_loader as catalog_loader_mod
import strategy.base as strategy_base
from analysis.filter_analysis import DayTradeFilterAnalysis
from market_data.transformer.repository import NautilusBarIndexRepository

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


class TestPyprojectCleanup(unittest.TestCase):
    def test_pyproject_parses_and_unused_deps_removed(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        with pyproject_path.open("rb") as f:
            data = tomllib.load(f)

        deps: list[str] = data["project"]["dependencies"]
        dep_names = {
            d.split(">=")[0].split("==")[0].split("[")[0].strip().lower()
            for d in deps
        }

        removed = {
            "dateutils",
            "devtools",
            "fastparquet",
            "ibapi",
            "path",
            "polars",
            "sortedcontainers",
            "streamlit",
            "watchdog",
        }
        for pkg in removed:
            self.assertNotIn(pkg, dep_names, f"Expected unused dep {pkg!r} to be removed")

        kept = {"duckdb", "ib-async"}
        for pkg in kept:
            self.assertIn(pkg, dep_names, f"Expected active dep {pkg!r} to remain")

        uv_sources = data.get("tool", {}).get("uv", {}).get("sources", {})
        self.assertNotIn("ibapi", uv_sources)


class TestFilterAnalysisFixes(unittest.TestCase):
    def _make_analysis(self) -> DayTradeFilterAnalysis:
        return DayTradeFilterAnalysis(
            data_root_dir="",
            file_name_pattern="",
            warmup_file_name_pattern="",
            filter_start_time=datetime.time(9, 30, 0),
            filter_end_time=datetime.time(10, 30, 0),
            warmup_data_start_date=datetime.date(2024, 1, 1),
            data_start_date=datetime.date(2024, 1, 2),
            data_end_date=datetime.date(2024, 1, 5),
            symbols=["AAPL"],
            trading_value_lower_limit=[np.float64(1000.0)],
            amplitude_upper_limit=[np.float64(0.5)],
            intraday_absolute_change_upper_limit=[np.float64(0.5)],
            gap_upper_limit=[np.float64(0.5)],
        )

    def test_intraday_analyses_guard_zero_open_and_align_traces(self) -> None:
        analysis = self._make_analysis()
        df = pd.DataFrame(
            [
                # 2024-01-02: valid bar
                {
                    "date": datetime.datetime(2024, 1, 2, 9, 35, 0),
                    "open": 100.0,
                    "high": 105.0,
                    "low": 99.0,
                    "close": 102.0,
                    "volume": 20.0,
                    "average": 100.0,
                },
                # 2024-01-04: open == 0 should not raise or produce inf/nan match
                {
                    "date": datetime.datetime(2024, 1, 4, 9, 35, 0),
                    "open": 0.0,
                    "high": 10.0,
                    "low": 0.0,
                    "close": 5.0,
                    "volume": 10.0,
                    "average": 5.0,
                },
            ]
        )
        analysis.data["AAPL"] = duckdb.from_df(df)

        for method, limits in [
            (analysis._trading_value_analysis, [np.float64(1000.0)]),
            (analysis._amplitude_analysis, [np.float64(0.5)]),
            (analysis._absolute_change_analysis, [np.float64(0.5)]),
        ]:
            _, fig = method(limits)
            self.assertEqual(len(fig.data), 1)
            trace = fig.data[0]
            x_vals = list(trace.x)  # type: ignore[union-attr]
            y_vals = list(trace.y)  # type: ignore[union-attr]
            self.assertEqual(len(x_vals), len(y_vals))
            self.assertEqual(x_vals, [datetime.date(2024, 1, 2)])
            self.assertEqual(y_vals, [1])

    def test_gap_analysis_guards_zero_open_and_aligns_traces(self) -> None:
        analysis = self._make_analysis()
        warmup_df = pd.DataFrame(
            [
                {"date": datetime.date(2024, 1, 1), "open": 98.0, "close": 100.0},
                {"date": datetime.date(2024, 1, 2), "open": 102.0, "close": 103.0},
                # open == 0 on 2024-01-03 must be ignored safely
                {"date": datetime.date(2024, 1, 3), "open": 0.0, "close": 100.0},
                {"date": datetime.date(2024, 1, 4), "open": 101.0, "close": 105.0},
            ]
        )
        analysis.warmup_data["AAPL"] = duckdb.from_df(warmup_df)

        _, fig = analysis._gap_analysis([np.float64(0.1)])
        traces: Any = fig.data
        self.assertEqual(len(traces), 1)
        trace = traces[0]
        x_vals = list(trace.x)
        y_vals = list(trace.y)
        self.assertEqual(len(x_vals), len(y_vals))
        self.assertEqual(x_vals, [datetime.date(2024, 1, 2), datetime.date(2024, 1, 4)])
        self.assertEqual(y_vals, [1, 1])


class TestDeadCodeAndTypingCleanups(unittest.TestCase):
    def test_indicator_update_data_preserves_behavior(self) -> None:
        f1 = MagicMock(value=1.5)
        f2 = MagicMock(value=2.5)
        fake_inst: Any = types.SimpleNamespace(fields={"a": f1, "b": f2}, _data={})
        indicator_mod.IntradayShortPeriodIndicator._update_data(fake_inst)
        self.assertEqual(fake_inst._data, {"a": 1.5, "b": 2.5})

    def test_catalog_loader_has_no_unused_constants_or_midfile_import(self) -> None:
        self.assertFalse(hasattr(catalog_loader_mod, "_FIXED_POINT_SCALE"))
        self.assertFalse(hasattr(catalog_loader_mod, "_TWO_POW_64"))
        self.assertTrue(callable(catalog_loader_mod._decode_fixed128_column))

        src = pathlib.Path(catalog_loader_mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        seen_non_import = False
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self.assertFalse(
                    seen_non_import,
                    "All imports in catalog_loader.py should be at top level",
                )
            elif not (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                seen_non_import = True

    def test_strategy_base_handlers_do_not_shadow_datetime(self) -> None:
        src = inspect.getsource(strategy_base.BaseCustomStrategy)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.assertNotEqual(
                            target.id,
                            "datetime",
                            "Local variable must not shadow imported datetime module",
                        )

    def test_actor_base_raises_value_error_with_indicator_name(self) -> None:
        indm = MagicMock()
        indm.indicator_name = "nonexistent_indicator_xyz"
        fake_actor: Any = types.SimpleNamespace(_indicator_meta_set=[indm])
        with self.assertRaises(ValueError) as ctx:
            actor_base.BaseCustomActor._register_indicator(fake_actor)
        self.assertIn("nonexistent_indicator_xyz", str(ctx.exception))

    def test_repository_row_to_record_valid_and_invalid_types(self) -> None:
        now = datetime.datetime(2024, 1, 2, 14, 30, 0, tzinfo=datetime.timezone.utc)
        row: dict[str, object] = {
            "symbol": "AAPL",
            "timeframe": "1m",
            "venue": "XNAS",
            "bar_type": "AAPL.XNAS-1-MINUTE-LAST-EXTERNAL",
            "year": 2024,
            "month": 1,
            "status": "transformed",
            "source_file_path": "/tmp/src.parquet",
            "source_audited_at": now,
            "catalog_file_path": "/tmp/cat.parquet",
            "raw_bar_count": 100,
            "raw_first_bar_at": now,
            "raw_last_bar_at": now,
            "catalog_bar_count": 100,
            "catalog_first_bar_at": now,
            "catalog_last_bar_at": now,
            "mismatch_reason": None,
            "error_message": None,
            "audited_at": None,
            "transformed_at": now,
            "updated_at": now,
        }
        rec = NautilusBarIndexRepository._row_to_record(row)
        self.assertEqual(rec.symbol, "AAPL")
        self.assertEqual(rec.year, 2024)
        self.assertEqual(rec.status, "transformed")
        self.assertEqual(rec.raw_bar_count, 100)
        self.assertIsNone(rec.audited_at)
        self.assertIsNone(rec.raw_first_bar_at.tzinfo)  # type: ignore[union-attr]

        bad_status = dict(row, status="not_a_real_status")
        with self.assertRaises(ValueError):
            NautilusBarIndexRepository._row_to_record(bad_status)

        bad_year = dict(row, year="2024")
        with self.assertRaises(TypeError):
            NautilusBarIndexRepository._row_to_record(bad_year)

        bad_count = dict(row, raw_bar_count=True)
        with self.assertRaises(TypeError):
            NautilusBarIndexRepository._row_to_record(bad_count)

        bad_dt = dict(row, updated_at="2024-01-02")
        with self.assertRaises(TypeError):
            NautilusBarIndexRepository._row_to_record(bad_dt)


if __name__ == "__main__":
    unittest.main()
