"""Unit tests for the /summary GUI loader, indicators, screener, charts, and settings."""

from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import plotly.graph_objects as go
import pyarrow as pa
import pyarrow.parquet as pq

from gui.app import resolve_symbol_query_param
from gui.components.summary_charts import (
    build_coverage_heatmap_figure,
    build_screener_funnel_figure,
    build_screener_scatter_figure,
    build_symbol_summary_figure,
)
from gui.models import (
    BarTypeRef,
    FilterRule,
    IndicatorSeries,
    ScreenerFilterSpec,
)
from gui.settings import DEFAULT_SUMMARY_DIR, load_settings
from gui.summary_indicators import (
    SUMMARY_INDICATOR_REGISTRY,
    IndicatorRequest,
    parse_periods,
    register_summary_indicator,
)
from gui.summary_loader import (
    aggregate_screener_universe,
    apply_screener_filters,
    clear_summary_caches,
    combine_daily_sessions_df,
    discover_summary_months,
    export_screener_rows_csv,
    export_screener_spec_json,
    inspect_summary_month,
    list_symbols_for_months,
    load_symbol_summary,
)
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA


def _make_summary_row(
    *,
    symbol: str,
    day: datetime.date,
    session: str = "rth",
    start_hour: int = 9,
    start_minute: int = 30,
    end_hour: int = 16,
    end_minute: int = 0,
    o: float = 100.0,
    h: float = 105.0,
    l: float = 98.0,
    c: float = 102.0,
    volume: float = 1000.0,
    vwap: float | None = 101.5,
    trade_count: int = 50,
    bar_count: int = 60,
) -> dict[str, object]:
    start_et = datetime.datetime(
        day.year, day.month, day.day, start_hour, start_minute
    )
    end_et = datetime.datetime(day.year, day.month, day.day, end_hour, end_minute)
    # EST (+5h) for deterministic unit test timestamps
    start_utc = start_et + datetime.timedelta(hours=5)
    end_utc = end_et + datetime.timedelta(hours=5)
    dv = (vwap if vwap is not None else c) * volume
    return {
        "symbol": symbol,
        "date": day,
        "started_at_local": start_et,
        "ended_at_local": end_et,
        "started_at_utc": start_utc,
        "ended_at_utc": end_utc,
        "session": session,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": volume,
        "vwap": vwap,
        "dollar_volume": dv,
        "trade_count": trade_count,
        "bar_count": bar_count,
    }


def _write_summary_parquet(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA)
    pq.write_table(table, path)


class TestSummarySettings(unittest.TestCase):
    def test_summary_dir_resolution_and_override(self) -> None:
        s_missing = load_settings(env_path=Path("/nonexistent/config.toml"))
        self.assertEqual(s_missing.summary_dir, DEFAULT_SUMMARY_DIR)

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Derived from [market-data].root_directory parent
            env1 = Path(tmp) / "c1.toml"
            env1.write_text('[market-data]\nroot_directory = "/data/raw"\n')
            s1 = load_settings(env_path=env1)
            self.assertEqual(s1.summary_dir, Path("/data/summary"))

            # 2. Explicit [market-data].summary_directory wins over root_directory
            env2 = Path(tmp) / "c2.toml"
            env2.write_text(
                '[market-data]\n'
                'root_directory = "/data/raw"\n'
                'summary_directory = "/custom/summaries"\n'
            )
            s2 = load_settings(env_path=env2)
            self.assertEqual(s2.summary_dir, Path("/custom/summaries"))

            # 3. CLI override wins over TOML
            s3 = load_settings(
                summary_dir_override="/cli/override", env_path=env2
            )
            self.assertEqual(s3.summary_dir, Path("/cli/override"))


class TestSummaryCoverageAndDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_discover_and_inspect_months(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows_jan = [
                _make_summary_row(symbol="A", day=datetime.date(2016, 1, 4), session="pre", start_hour=4, start_minute=0, end_hour=9, end_minute=30),
                _make_summary_row(symbol="A", day=datetime.date(2016, 1, 4), session="rth"),
                _make_summary_row(symbol="AA", day=datetime.date(2016, 1, 4), session="rth"),
            ]
            _write_summary_parquet(root / "1Day" / "2016-01.parquet", rows_jan)
            _write_summary_parquet(root / "1Hour" / "2016-01.parquet", rows_jan)
            # Non-matching filename should be ignored cleanly
            (root / "1Day" / "notes.parquet").write_bytes(b"not-a-month")

            metas = discover_summary_months(root)
            self.assertEqual(len(metas), 2)
            day_meta = [m for m in metas if m.timeframe == "1Day"][0]
            self.assertEqual(day_meta.month_key, "2016-01")
            self.assertEqual(day_meta.row_count, 3)

            detail = inspect_summary_month(day_meta)
            self.assertEqual(detail.unique_symbols, 2)
            self.assertEqual(detail.session_counts["rth"], 2)
            self.assertEqual(detail.session_counts["pre"], 1)
            self.assertEqual(detail.session_counts["post"], 0)
            self.assertEqual(detail.date_min, "2016-01-04")
            self.assertEqual(detail.date_max, "2016-01-04")

            syms = list_symbols_for_months([day_meta])
            self.assertEqual(syms, ["A", "AA"])


class TestScreenerAndSidecarExpandability(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_streaming_screener_filters_funnel_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Month 1 (2016-01): liquid A ($50, $10M/day), penny B ($2, $10K/day)
            jan_rows = [
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 1, 4),
                    o=50.0, h=52.0, l=49.0, c=51.0, volume=200_000.0, vwap=50.5, trade_count=500, bar_count=390,
                ),
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 1, 5),
                    o=51.0, h=55.0, l=50.5, c=54.0, volume=250_000.0, vwap=53.0, trade_count=600, bar_count=390,
                ),
                _make_summary_row(
                    symbol="B", day=datetime.date(2016, 1, 4),
                    o=2.0, h=2.1, l=1.9, c=2.0, volume=5_000.0, vwap=2.0, trade_count=10, bar_count=20,
                ),
            ]
            # Month 2 (2016-02): A rises to 60.0
            feb_rows = [
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 2, 1),
                    o=54.0, h=61.0, l=53.5, c=60.0, volume=300_000.0, vwap=58.0, trade_count=700, bar_count=390,
                ),
                _make_summary_row(
                    symbol="B", day=datetime.date(2016, 2, 1),
                    o=2.0, h=2.05, l=1.95, c=1.95, volume=4_000.0, vwap=2.0, trade_count=8, bar_count=15,
                ),
            ]
            _write_summary_parquet(root / "1Day" / "2016-01.parquet", jan_rows)
            _write_summary_parquet(root / "1Day" / "2016-02.parquet", feb_rows)
            # Also test 1Hour screening works identically
            _write_summary_parquet(root / "1Hour" / "2016-01.parquet", jan_rows)

            # Sidecar indicator file for 2016-01 & 2016-02 (expandability hook!)
            sidecar_dir = root / "indicators_1Day"
            sidecar_dir.mkdir(parents=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["A", "A", "B"],
                        "date": pa.array(
                            [datetime.date(2016, 1, 4), datetime.date(2016, 1, 5), datetime.date(2016, 1, 4)],
                            type=pa.date32(),
                        ),
                        "session": ["rth", "rth", "rth"],
                        "rs_score": [85.0, 90.0, 20.0],
                    }
                ),
                sidecar_dir / "2016-01.parquet",
            )

            rows, extra_metrics = aggregate_screener_universe(
                root, "1Day", "2016-01", "2016-02", ["rth"]
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual(extra_metrics, ["rs_score"])

            row_a = next(r for r in rows if r.symbol == "A")
            self.assertEqual(row_a.active_days, 3)
            self.assertAlmostEqual(row_a.return_pct, 20.0, places=4)  # (60 - 50) / 50 * 100
            self.assertAlmostEqual(row_a.extra_metrics["rs_score"], 87.5, places=4)

            spec = ScreenerFilterSpec(
                timeframe="1Day",
                start_month="2016-01",
                end_month="2016-02",
                sessions=["rth"],
                min_close=10.0,
                min_avg_dollar_volume=1_000_000.0,
                extra_rules=[FilterRule(field="rs_score", operator=">=", threshold=80.0)],
            )
            result = apply_screener_filters(rows, spec, available_extra_metrics=extra_metrics)
            self.assertEqual(result.total_symbols, 2)
            self.assertEqual(result.passed_symbols, 1)
            self.assertEqual([r.symbol for r in result.rows if r.passed], ["A"])
            self.assertEqual(result.funnel[0].remaining, 2)
            self.assertEqual(result.funnel[-1].remaining, 1)

            # JSON & CSV exports
            json_str = export_screener_spec_json(spec)
            parsed = json.loads(json_str)
            self.assertEqual(parsed["schema_version"], 1)
            self.assertEqual(parsed["min_close"], 10.0)
            self.assertEqual(parsed["extra_rules"][0]["field"], "rs_score")

            csv_str = export_screener_rows_csv(result.rows, passed_only=True)
            self.assertIn("rs_score", csv_str.splitlines()[0])
            self.assertEqual(len(csv_str.splitlines()), 2)  # header + A only

            # 1Hour screening smoke test
            hr_rows, _ = aggregate_screener_universe(root, "1Hour", "2016-01", "2016-01", ["rth"])
            self.assertEqual(len(hr_rows), 2)


class TestSymbolInspectorAndIndicators(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_parse_periods_sanitization(self) -> None:
        self.assertEqual(parse_periods("20, 50, 20, abc, 1, 999, 9"), [20, 50, 9])
        self.assertEqual(parse_periods(""), [])

    def test_warmup_lookback_and_combined_daily_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 2016-01: 4 trading days (warm-up data for SMA(5))
            jan_rows = [
                _make_summary_row(symbol="A", day=datetime.date(2016, 1, d), c=float(100 + d), o=float(99 + d))
                for d in (25, 26, 27, 28)
            ]
            # 2016-02: 2 trading days, day 1 has pre + rth to test Combined Daily rollup
            feb_rows = [
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 2, 1), session="pre",
                    start_hour=4, start_minute=0, end_hour=9, end_minute=30,
                    o=129.0, h=131.0, l=128.0, c=130.0, volume=100.0, vwap=129.5, trade_count=5, bar_count=10,
                ),
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 2, 1), session="rth",
                    o=130.0, h=135.0, l=129.5, c=134.0, volume=900.0, vwap=132.0, trade_count=95, bar_count=390,
                ),
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 2, 2), session="rth",
                    o=134.0, h=138.0, l=133.0, c=136.0, volume=1000.0, vwap=135.0, trade_count=100, bar_count=390,
                ),
            ]
            _write_summary_parquet(root / "1Day" / "2016-01.parquet", jan_rows)
            _write_summary_parquet(root / "1Day" / "2016-02.parquet", feb_rows)

            res = load_symbol_summary(
                root,
                "A",
                "1Day",
                "2016-02",
                "2016-02",
                ["pre", "rth"],
                combine_daily=True,
                indicator_requests=[
                    IndicatorRequest(name="vwap"),
                    IndicatorRequest(name="sma", params={"periods": [5]}),
                    IndicatorRequest(name="ema", params={"periods": [3]}),
                ],
            )
            self.assertTrue(res.combined_daily)
            self.assertEqual(res.loaded_months, ("2016-02",))
            self.assertEqual(res.warmup_months, ("2016-01",))
            # Display trimmed strictly to Feb (2 combined trading days)
            self.assertEqual(len(res.display_df), 2)
            # Combined day 1 check: open from pre (129), high from rth (135), low from pre (128), close from rth (134)
            day1 = res.display_df.iloc[0]
            self.assertEqual(day1["session"], "pre+rth")
            self.assertAlmostEqual(float(day1["open"]), 129.0)
            self.assertAlmostEqual(float(day1["high"]), 135.0)
            self.assertAlmostEqual(float(day1["low"]), 128.0)
            self.assertAlmostEqual(float(day1["close"]), 134.0)
            self.assertAlmostEqual(float(day1["volume"]), 1000.0)

            # SMA(5) must ALREADY have a value on Feb 1 thanks to Jan warm-up (125, 126, 127, 128, 134 -> avg 128.0)
            sma5 = next(ov for ov in res.overlays if ov.name == "sma_5")
            self.assertEqual(len(sma5.values), 2)
            self.assertAlmostEqual(sma5.values[0], (125 + 126 + 127 + 128 + 134) / 5.0, places=6)

            # Per-session mode (combine_daily=False) keeps 3 rows in Feb
            res_per_sess = load_symbol_summary(
                root, "A", "1Day", "2016-02", "2016-02", ["pre", "rth"], combine_daily=False
            )
            self.assertFalse(res_per_sess.combined_daily)
            self.assertEqual(len(res_per_sess.display_df), 3)

    def test_custom_subpane_indicator_plugin_extensibility(self) -> None:
        class _DummySubPlugin:
            name: str = "_test_dummy_sub"
            label: str = "Dummy Sub"
            pane: Literal["main", "sub"] = "sub"
            default_color: str = "#ab47bc"
            unit: str = ""

            def warmup_bars(self, params: dict[str, Any]) -> int:
                _ = params
                return 0

            def compute(
                self, df: pd.DataFrame, params: dict[str, Any]
            ) -> list[IndicatorSeries]:
                _ = params
                ts_vals: list[datetime.datetime] = []
                for v in df["timestamp"]:
                    dt = pd.Timestamp(v).to_pydatetime()
                    if isinstance(dt, datetime.datetime):
                        ts_vals.append(dt)
                return [
                    IndicatorSeries(
                        name=self.name,
                        label=self.label,
                        pane="sub",
                        timestamps=ts_vals,
                        values=[1.0] * len(ts_vals),
                        color=self.default_color,
                    )
                ]

        register_summary_indicator(_DummySubPlugin())
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                rows = [
                    _make_summary_row(symbol="A", day=datetime.date(2016, 1, 4)),
                    _make_summary_row(symbol="A", day=datetime.date(2016, 1, 5)),
                ]
                _write_summary_parquet(root / "1Day" / "2016-01.parquet", rows)
                res = load_symbol_summary(
                    root,
                    "A",
                    "1Day",
                    "2016-01",
                    "2016-01",
                    ["rth"],
                    indicator_requests=[IndicatorRequest(name="_test_dummy_sub")],
                )
                self.assertEqual(len(res.sub_indicators), 1)
                fig = build_symbol_summary_figure(
                    res.display_df,
                    timeframe="1Day",
                    combined_daily=False,
                    sub_indicators=res.sub_indicators,
                )
                self.assertIsInstance(fig, go.Figure)
                # Main candlestick + Volume sub-pane + custom sub indicator = 3 traces
                self.assertGreaterEqual(len(tuple(fig.data)), 3)
        finally:
            SUMMARY_INDICATOR_REGISTRY.pop("_test_dummy_sub", None)

    def test_non_contiguous_prior_months_not_used_as_warmup_and_no_single_dot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Distant 2016 data (~$40) must NOT warm up 2024-03 (~$145) when 2024-02 is missing
            old_rows = [
                _make_summary_row(
                    symbol="A", day=datetime.date(2016, 3, d), o=39.0, h=41.0, l=38.5, c=40.0
                )
                for d in range(1, 21)
            ]
            # Exactly 20 bars in 2024-03: SMA(50) has 0 points, SMA(20) has only 1 point (cannot form a line)
            mar_2024_rows = [
                _make_summary_row(
                    symbol="A", day=datetime.date(2024, 3, d), o=144.0, h=146.0, l=143.0, c=145.0
                )
                for d in range(1, 21)
            ]
            _write_summary_parquet(root / "1Day" / "2016-03.parquet", old_rows)
            _write_summary_parquet(root / "1Day" / "2024-03.parquet", mar_2024_rows)

            res = load_symbol_summary(
                root,
                "A",
                "1Day",
                "2024-03",
                "2024-03",
                ["rth"],
                combine_daily=True,
                indicator_requests=[
                    IndicatorRequest(name="sma", params={"periods": [20, 50]}),
                    IndicatorRequest(name="ema", params={"periods": [20, 50]}),
                ],
            )
            self.assertEqual(res.warmup_months, ())
            self.assertEqual(res.overlays, [])

            # Chart builder also drops any 1-point line overlay so no stray dot is drawn
            one_pt_overlay = IndicatorSeries(
                name="sma_20",
                label="SMA 20",
                pane="main",
                timestamps=[datetime.datetime(2024, 3, 20)],
                values=[145.0],
                color="#5dade2",
            )
            fig = build_symbol_summary_figure(
                res.display_df,
                timeframe="1Day",
                combined_daily=False,
                overlays=[one_pt_overlay],
            )
            # Only candlestick + volume sub-pane (2 traces); no 1-point overlay trace
            self.assertEqual(len(tuple(fig.data)), 2)


class TestSummaryChartsAndDeepLink(unittest.TestCase):
    def test_empty_chart_builders_never_crash(self) -> None:
        self.assertIsInstance(build_coverage_heatmap_figure([], {}, "1Day"), go.Figure)
        self.assertIsInstance(build_screener_funnel_figure([]), go.Figure)
        self.assertIsInstance(build_screener_scatter_figure([]), go.Figure)
        self.assertIsInstance(
            build_symbol_summary_figure(pd.DataFrame(), timeframe="1Day", combined_daily=True),
            go.Figure,
        )

    def test_combine_daily_empty_df(self) -> None:
        self.assertTrue(combine_daily_sessions_df(pd.DataFrame()).empty)

    def test_summary_chart_compact_and_calendar_axis_modes(self) -> None:
        df = pd.DataFrame(
            {
                "timestamp": [
                    datetime.datetime(2024, 3, 28, 9, 30),
                    datetime.datetime(2024, 4, 1, 9, 30),  # skips Good Friday holiday
                ],
                "date": [datetime.date(2024, 3, 28), datetime.date(2024, 4, 1)],
                "session": ["rth", "rth"],
                "open": [144.0, 145.0],
                "high": [146.0, 147.0],
                "low": [143.0, 144.0],
                "close": [145.0, 146.5],
                "volume": [1000.0, 1200.0],
                "vwap": [144.8, 145.9],
                "dollar_volume": [144800.0, 175080.0],
                "trade_count": [50, 60],
                "bar_count": [390, 390],
            }
        )
        overlay = IndicatorSeries(
            name="vwap",
            label="VWAP",
            pane="main",
            timestamps=[
                datetime.datetime(2024, 3, 28, 9, 30),
                datetime.datetime(2024, 4, 1, 9, 30),
            ],
            values=[144.8, 145.9],
            color="#f5b041",
        )
        fig_compact = build_symbol_summary_figure(
            df,
            timeframe="1Day",
            combined_daily=False,
            overlays=[overlay],
            axis_mode="compact",
        )
        d_compact = fig_compact.to_dict()
        self.assertEqual(d_compact["layout"]["xaxis"]["type"], "category")
        # Candlestick + VWAP overlay + Volume bar = 3 traces, all aligned on compact string labels
        self.assertEqual(len(d_compact["data"]), 3)
        self.assertEqual(list(d_compact["data"][0]["x"]), ["2024-03-28", "2024-04-01"])
        self.assertEqual(list(d_compact["data"][1]["x"]), ["2024-03-28", "2024-04-01"])

        fig_calendar = build_symbol_summary_figure(
            df,
            timeframe="1Day",
            combined_daily=False,
            overlays=[overlay],
            axis_mode="calendar",
        )
        d_calendar = fig_calendar.to_dict()
        self.assertEqual(d_calendar["layout"]["xaxis"]["type"], "date")
        self.assertEqual(len(d_calendar["data"]), 3)

    def test_resolve_symbol_query_param(self) -> None:
        refs = [
            BarTypeRef(
                bar_type_str="A.SIM-1-DAY-LAST-EXTERNAL",
                instrument_id="A.SIM",
                symbol="A",
                venue="SIM",
                step=1,
                unit="DAY",
            ),
            BarTypeRef(
                bar_type_str="A.SIM-1-MINUTE-LAST-EXTERNAL",
                instrument_id="A.SIM",
                symbol="A",
                venue="SIM",
                step=1,
                unit="MINUTE",
            ),
        ]
        # Raw ticker matches and prefers 1-MINUTE
        self.assertEqual(
            resolve_symbol_query_param(refs, "a"),
            ("A.SIM", "A.SIM-1-MINUTE-LAST-EXTERNAL"),
        )
        # Exact instrument_id also matches
        self.assertEqual(
            resolve_symbol_query_param(refs, "A.SIM"),
            ("A.SIM", "A.SIM-1-MINUTE-LAST-EXTERNAL"),
        )
        # Missing returns (None, None)
        self.assertEqual(resolve_symbol_query_param(refs, "ZZZ"), (None, None))


class TestPhase8MultiTimezoneAndTimeframeLoader(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_estimate_warmup_months_across_timeframes(self) -> None:
        from gui.summary.symbol_loader import _estimate_warmup_months

        self.assertEqual(_estimate_warmup_months(0, "1Day"), 0)
        self.assertEqual(_estimate_warmup_months(20, "1Month"), 21)
        self.assertEqual(_estimate_warmup_months(20, "1Week"), 6)
        self.assertEqual(_estimate_warmup_months(20, "1Day"), 3)
        self.assertEqual(_estimate_warmup_months(50, "1Hour"), 2)
        self.assertEqual(_estimate_warmup_months(50, "5Min"), 2)
        self.assertEqual(_estimate_warmup_months(50, "5Sec"), 2)

    def test_load_symbol_summary_multi_timezone_timeframes_and_legacy_et(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) new_york 5Sec
            _write_summary_parquet(
                root / "new_york" / "5Sec" / "2024-02.parquet",
                [
                    {
                        **_make_summary_row(
                            symbol="AAPL",
                            day=datetime.date(2024, 2, 2),
                            session="rth",
                            o=185.0,
                            c=185.5,
                        ),
                        "started_at_local": datetime.datetime(2024, 2, 2, 9, 30, 0),
                        "ended_at_local": datetime.datetime(2024, 2, 2, 9, 30, 5),
                        "started_at_utc": datetime.datetime(2024, 2, 2, 14, 30, 0),
                        "ended_at_utc": datetime.datetime(2024, 2, 2, 14, 30, 5),
                    },
                    {
                        **_make_summary_row(
                            symbol="AAPL",
                            day=datetime.date(2024, 2, 2),
                            session="rth",
                            o=185.5,
                            c=186.0,
                        ),
                        "started_at_local": datetime.datetime(2024, 2, 2, 9, 30, 5),
                        "ended_at_local": datetime.datetime(2024, 2, 2, 9, 30, 10),
                        "started_at_utc": datetime.datetime(2024, 2, 2, 14, 30, 5),
                        "ended_at_utc": datetime.datetime(2024, 2, 2, 14, 30, 10),
                    },
                ],
            )
            res_5s = load_symbol_summary(
                root,
                "AAPL",
                "5Sec",
                "2024-02",
                "2024-02",
                ["rth"],
                timezone="America/New_York",
            )
            self.assertEqual(res_5s.timezone, "America/New_York")
            self.assertEqual(len(res_5s.display_df), 2)
            self.assertFalse(res_5s.combined_daily)

            # 2) new_york 1Week with 2 sessions -> supports combine_daily toggle!
            _write_summary_parquet(
                root / "new_york" / "1Week" / "2024-02.parquet",
                [
                    _make_summary_row(
                        symbol="AAPL",
                        day=datetime.date(2024, 2, 2),
                        session="pre",
                        start_hour=4,
                        start_minute=0,
                        end_hour=9,
                        end_minute=30,
                        o=180.0,
                        c=181.0,
                        volume=1000.0,
                    ),
                    _make_summary_row(
                        symbol="AAPL",
                        day=datetime.date(2024, 2, 2),
                        session="rth",
                        o=181.0,
                        c=185.0,
                        volume=5000.0,
                    ),
                ],
            )
            res_w_comb = load_symbol_summary(
                root,
                "AAPL",
                "1Week",
                "2024-02",
                "2024-02",
                ["pre", "rth"],
                combine_daily=True,
            )
            self.assertTrue(res_w_comb.combined_daily)
            self.assertEqual(len(res_w_comb.display_df), 1)
            self.assertAlmostEqual(float(res_w_comb.display_df.iloc[0]["volume"]), 6000.0)

            res_w_sep = load_symbol_summary(
                root,
                "AAPL",
                "1Week",
                "2024-02",
                "2024-02",
                ["pre", "rth"],
                combine_daily=False,
            )
            self.assertFalse(res_w_sep.combined_daily)
            self.assertEqual(len(res_w_sep.display_df), 2)

            # 3) tokyo 1Day
            _write_summary_parquet(
                root / "tokyo" / "1Day" / "2024-02.parquet",
                [
                    _make_summary_row(
                        symbol="7203",
                        day=datetime.date(2024, 2, 2),
                        session="rth",
                        o=3000.0,
                        c=3050.0,
                    )
                ],
            )
            res_tokyo = load_symbol_summary(
                root,
                "7203",
                "1Day",
                "2024-02",
                "2024-02",
                ["rth"],
                timezone="tokyo",
            )
            self.assertEqual(res_tokyo.timezone, "Asia/Tokyo")
            self.assertEqual(len(res_tokyo.display_df), 1)

            # 4) Legacy started_at_et Parquet fallback
            leg_root = Path(tmp) / "legacy"
            leg_path = leg_root / "1Day" / "2024-02.parquet"
            leg_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["MSFT"],
                        "date": [datetime.date(2024, 2, 2)],
                        "started_at_et": [datetime.datetime(2024, 2, 2, 9, 30)],
                        "ended_at_et": [datetime.datetime(2024, 2, 2, 16, 0)],
                        "started_at_utc": [datetime.datetime(2024, 2, 2, 14, 30)],
                        "ended_at_utc": [datetime.datetime(2024, 2, 2, 21, 0)],
                        "session": ["rth"],
                        "open": [400.0],
                        "high": [405.0],
                        "low": [398.0],
                        "close": [404.0],
                        "volume": [2000.0],
                        "vwap": [402.0],
                        "dollar_volume": [804000.0],
                        "trade_count": [100],
                        "bar_count": [390],
                    }
                ),
                leg_path,
            )
            res_leg = load_symbol_summary(
                leg_root, "MSFT", "1Day", "2024-02", "2024-02", ["rth"]
            )
            self.assertEqual(len(res_leg.display_df), 1)
            self.assertIn("started_at_local", res_leg.display_df.columns)

    def test_page_state_json_roundtrip_with_timezone_and_legacy_json(self) -> None:
        from gui.settings import GuiSettings
        from gui.summary.page_state import SummaryPageState

        settings = GuiSettings(
            catalog_path=Path("/tmp/cat"),
            events_dir=Path("/tmp/ev"),
            summary_dir=Path("/tmp/sum"),
        )
        state = SummaryPageState(settings)
        state.timezone = "Asia/Tokyo"
        state.timeframe = "1Week"
        state.start_month = "2024-01"
        state.end_month = "2024-02"
        spec = state.build_screener_spec()
        self.assertEqual(spec.timezone, "Asia/Tokyo")
        self.assertEqual(spec.timeframe, "1Week")

        # Round-trip via JSON into a fresh SummaryPageState
        json_text = spec.model_dump_json()
        state2 = SummaryPageState(settings)
        needs_rescan = state2.apply_screener_spec(
            ScreenerFilterSpec.model_validate_json(json_text)
        )
        self.assertTrue(needs_rescan)
        self.assertEqual(state2.timezone, "Asia/Tokyo")
        self.assertEqual(state2.timeframe, "1Week")

        # Legacy JSON without timezone defaults cleanly to America/New_York
        legacy_spec = ScreenerFilterSpec.model_validate_json(
            '{"timeframe": "1Hour", "sessions": ["rth"]}'
        )
        self.assertEqual(legacy_spec.timezone, "America/New_York")
        self.assertEqual(legacy_spec.timeframe, "1Hour")

    def test_phase9_dynamic_timezone_and_timeframe_chart_formatting(self) -> None:
        # 5Sec chart formats HH:MM:SS and uses "1s Bars"
        df_5s = pd.DataFrame(
            [
                {
                    "timestamp": pd.Timestamp("2024-02-02 09:30:05"),
                    "date": datetime.date(2024, 2, 2),
                    "session": "rth",
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.5,
                    "close": 100.5,
                    "volume": 500.0,
                    "vwap": 100.2,
                    "dollar_volume": 50100.0,
                    "trade_count": 5,
                    "bar_count": 5,
                }
            ]
        )
        fig_5s = build_symbol_summary_figure(
            df_5s,
            timeframe="5Sec",
            combined_daily=False,
            timezone="America/New_York",
            subpane_metric="bar_count",
        )
        hover_5s = str(fig_5s.to_dict()["data"][0]["text"][0])
        self.assertIn("2024-02-02 09:30:05", hover_5s)
        self.assertIn("1s Bars", hover_5s)
        self.assertIn("New York (America/New_York)", hover_5s)

        # Asia/Tokyo 15Min chart formats HH:MM, uses "1m Bars", and has zero "ET" leakage
        df_tokyo = pd.DataFrame(
            [
                {
                    "timestamp": pd.Timestamp("2024-02-02 09:15:00"),
                    "date": datetime.date(2024, 2, 2),
                    "session": "rth",
                    "open": 3000.0,
                    "high": 3020.0,
                    "low": 2990.0,
                    "close": 3010.0,
                    "volume": 1000.0,
                    "vwap": 3005.0,
                    "dollar_volume": 3005000.0,
                    "trade_count": 20,
                    "bar_count": 15,
                }
            ]
        )
        fig_tokyo = build_symbol_summary_figure(
            df_tokyo,
            timeframe="15Min",
            combined_daily=False,
            timezone="Asia/Tokyo",
        )
        hover_tokyo = str(fig_tokyo.to_dict()["data"][0]["text"][0])
        self.assertIn("2024-02-02 09:15", hover_tokyo)
        self.assertIn("1m Bars", hover_tokyo)
        self.assertIn("Tokyo (Asia/Tokyo)", hover_tokyo)
        self.assertNotIn("(ET)", hover_tokyo)

        # Coverage heatmap renders cleanly across timezones and empty states
        hm_empty = build_coverage_heatmap_figure(
            [], {}, "1Week", timezone="Asia/Tokyo"
        )
        self.assertIn("Tokyo (Asia/Tokyo)", str(hm_empty.layout.annotations[0].text))


if __name__ == "__main__":
    unittest.main()
