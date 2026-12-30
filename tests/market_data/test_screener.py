"""Unit tests for Phase 1 & Phase 2: screener domain models, registry, and date-bounded engine."""

from __future__ import annotations

import ast
import datetime
import json
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

import gui.models as gui_models
import gui.summary.discovery as gui_discovery
import gui.summary.registry as gui_registry
import gui.summary.screener as gui_screener
import market_data.summary as md_summary
import market_data.summary.screener as md_screener
import market_data.summary.screener_models as md_models
import market_data.summary.screener_registry as md_registry
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA
from market_data.summary.screener import (
    aggregate_screener_date_range,
    aggregate_screener_universe,
    apply_screener_filters,
    clear_summary_caches,
    discover_summary_months,
    discover_summary_timezones,
    read_month_with_sidecar,
    run_screener,
)
from market_data.summary.screener_models import (
    FilterRule,
    ScreenerFilterSpec,
)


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


class TestPhase1DomainModelsAndReExports(unittest.TestCase):
    def test_identity_equivalence_between_market_data_and_gui_exports(self) -> None:
        for name in (
            "FilterRule",
            "SUMMARY_SESSIONS",
            "SUMMARY_TIMEFRAMES",
            "SummaryMonthMeta",
            "SummaryMonthDetail",
            "ScreenerFilterSpec",
            "ScreenerSymbolRow",
            "ScreenerFunnelStage",
            "ScreenerResult",
        ):
            self.assertIs(getattr(gui_models, name), getattr(md_models, name))
            self.assertIs(getattr(md_summary, name), getattr(md_models, name))

        for name in (
            "MONTH_FILE_RE",
            "BASE_SUMMARY_COLUMNS",
            "SCREENER_CORE_COLUMNS",
            "FILTER_OPERATORS",
            "ScreenerMetricDef",
            "SCREENER_METRIC_REGISTRY",
            "SCREENER_METRIC_MAP",
            "format_bound",
        ):
            self.assertIs(getattr(gui_registry, name), getattr(md_registry, name))
            self.assertIs(getattr(md_summary, name), getattr(md_registry, name))

        self.assertIs(
            gui_discovery.discover_summary_months,
            md_screener.discover_summary_months,
        )
        self.assertIs(
            gui_screener.aggregate_screener_universe,
            md_screener.aggregate_screener_universe,
        )
        self.assertIs(
            gui_screener.apply_screener_filters,
            md_screener.apply_screener_filters,
        )

    def test_screener_filter_spec_legacy_and_custom_json_roundtrip(self) -> None:
        legacy_payload = {
            "schema_version": 1,
            "timeframe": "1Day",
            "start_month": "2024-01",
            "end_month": "2024-03",
            "sessions": ["rth"],
            "min_close": 5.0,
            "min_avg_dollar_volume": 1_000_000.0,
            "extra_rules": [
                {"field": "rs_score", "operator": ">=", "threshold": 75.0, "enabled": True}
            ],
        }
        legacy_spec = ScreenerFilterSpec.model_validate_json(json.dumps(legacy_payload))
        self.assertIsNone(legacy_spec.screener_name)
        self.assertEqual(legacy_spec.screener_params, {})
        self.assertEqual(legacy_spec.min_close, 5.0)
        self.assertEqual(len(legacy_spec.extra_rules), 1)

        custom_spec = ScreenerFilterSpec(
            timeframe="1Hour",
            sessions=["pre", "rth"],
            min_close=10.0,
            screener_name="momentum_leaders",
            screener_params={"top_n": 25, "min_gap_pct": 2.5},
        )
        dumped = custom_spec.model_dump_json()
        reloaded = ScreenerFilterSpec.model_validate_json(dumped)
        self.assertEqual(reloaded, custom_spec)
        self.assertEqual(reloaded.screener_name, "momentum_leaders")
        self.assertEqual(reloaded.screener_params, {"top_n": 25, "min_gap_pct": 2.5})

    def test_market_data_summary_has_no_gui_or_nicegui_imports(self) -> None:
        summary_root = Path(md_models.__file__).resolve().parent
        checked = 0
        for py_file in summary_root.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            checked += 1
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertNotIn(top, {"gui", "nicegui"}, str(py_file))
                elif isinstance(node, ast.ImportFrom) and node.module is not None:
                    top = node.module.split(".", 1)[0]
                    self.assertNotIn(top, {"gui", "nicegui"}, str(py_file))
        self.assertGreaterEqual(checked, 6)


class TestPhase2DateBoundedScreenerEngine(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_mid_month_date_bounds_prevent_leakage_across_months_and_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 2024-01: Jan 10 (outside), Jan 20 (in), Jan 31 (in)
            jan_rows = [
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 10),
                    o=10.0,
                    h=11.0,
                    l=9.0,
                    c=10.0,
                    volume=100.0,
                    vwap=10.0,
                ),
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 20),
                    o=100.0,
                    h=105.0,
                    l=99.0,
                    c=104.0,
                    volume=10_000.0,
                    vwap=102.0,
                ),
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 31),
                    o=104.0,
                    h=110.0,
                    l=103.0,
                    c=108.0,
                    volume=20_000.0,
                    vwap=106.0,
                ),
                # Symbol ONLY present outside the date window in Jan
                _make_summary_row(
                    symbol="EARLY_ONLY",
                    day=datetime.date(2024, 1, 5),
                    o=50.0,
                    h=51.0,
                    l=49.0,
                    c=50.0,
                    volume=50_000.0,
                    vwap=50.0,
                ),
            ]
            # 2024-02: Feb 5 (in), Feb 20 (outside)
            feb_rows = [
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 2, 5),
                    o=108.0,
                    h=122.0,
                    l=107.0,
                    c=120.0,
                    volume=30_000.0,
                    vwap=115.0,
                ),
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 2, 20),
                    o=500.0,
                    h=510.0,
                    l=490.0,
                    c=500.0,
                    volume=999_999.0,
                    vwap=500.0,
                ),
                # Symbol ONLY present after end_date in Feb
                _make_summary_row(
                    symbol="LATE_ONLY",
                    day=datetime.date(2024, 2, 25),
                    o=70.0,
                    h=72.0,
                    l=69.0,
                    c=71.0,
                    volume=50_000.0,
                    vwap=70.0,
                ),
            ]
            # 2024-03: completely outside [2024-01-15, 2024-02-10]
            mar_rows = [
                _make_summary_row(
                    symbol="MAR_ONLY",
                    day=datetime.date(2024, 3, 4),
                    o=80.0,
                    h=82.0,
                    l=79.0,
                    c=81.0,
                    volume=40_000.0,
                    vwap=80.0,
                ),
            ]
            _write_summary_parquet(root / "1Day" / "2024-01.parquet", jan_rows)
            _write_summary_parquet(root / "1Day" / "2024-02.parquet", feb_rows)
            _write_summary_parquet(root / "1Day" / "2024-03.parquet", mar_rows)

            # Sidecar for Jan: Jan 10 has extreme value 999.0 (must be excluded!), Jan 20=40, Jan 31=60
            sidecar_dir = root / "indicators_1Day"
            sidecar_dir.mkdir(parents=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["AAPL", "AAPL", "AAPL"],
                        "date": pa.array(
                            [
                                datetime.date(2024, 1, 10),
                                datetime.date(2024, 1, 20),
                                datetime.date(2024, 1, 31),
                            ],
                            type=pa.date32(),
                        ),
                        "session": ["rth", "rth", "rth"],
                        "custom_score": [999.0, 40.0, 60.0],
                    }
                ),
                sidecar_dir / "2024-01.parquet",
            )

            rows, extra_metrics = aggregate_screener_date_range(
                root,
                "1Day",
                datetime.date(2024, 1, 15),
                datetime.date(2024, 2, 10),
                ["rth"],
                include_custom_metrics=False,
            )
            self.assertEqual([r.symbol for r in rows], ["AAPL"])
            self.assertEqual(extra_metrics, ["custom_score"])

            aapl = rows[0]
            # Strictly 3 days: Jan 20, Jan 31, Feb 5
            self.assertEqual(aapl.active_days, 3)
            self.assertEqual(aapl.active_bars, 3)
            self.assertAlmostEqual(aapl.first_open, 100.0)
            self.assertAlmostEqual(aapl.last_close, 120.0)
            self.assertAlmostEqual(aapl.return_pct, 20.0, places=6)
            expected_total_dv = (102.0 * 10_000.0) + (106.0 * 20_000.0) + (115.0 * 30_000.0)
            self.assertAlmostEqual(aapl.total_dollar_volume, expected_total_dv, places=2)
            self.assertAlmostEqual(aapl.avg_daily_dollar_volume, expected_total_dv / 3.0, places=2)
            # Sidecar average must be (40 + 60) / 2 = 50.0, NOT polluted by Jan 10's 999.0
            self.assertAlmostEqual(aapl.extra_metrics["custom_score"], 50.0, places=6)

    def test_symbol_pushdown_and_1hour_date_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hr_rows = [
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 15),
                    start_hour=9,
                    start_minute=30,
                    end_hour=10,
                    end_minute=0,
                    o=100.0,
                    c=102.0,
                    volume=1000.0,
                    vwap=101.0,
                ),
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 15),
                    start_hour=10,
                    start_minute=0,
                    end_hour=11,
                    end_minute=0,
                    o=102.0,
                    c=105.0,
                    volume=2000.0,
                    vwap=103.5,
                ),
                _make_summary_row(
                    symbol="MSFT",
                    day=datetime.date(2024, 1, 15),
                    start_hour=9,
                    start_minute=30,
                    end_hour=10,
                    end_minute=0,
                    o=300.0,
                    c=305.0,
                    volume=5000.0,
                    vwap=302.0,
                ),
                _make_summary_row(
                    symbol="AAPL",
                    day=datetime.date(2024, 1, 16),
                    start_hour=9,
                    start_minute=30,
                    end_hour=10,
                    end_minute=0,
                    o=105.0,
                    c=110.0,
                    volume=3000.0,
                    vwap=108.0,
                ),
            ]
            _write_summary_parquet(root / "1Hour" / "2024-01.parquet", hr_rows)

            rows, _ = aggregate_screener_date_range(
                root,
                "1Hour",
                datetime.date(2024, 1, 15),
                datetime.date(2024, 1, 15),
                ["rth"],
                symbols=["AAPL"],
                include_custom_metrics=False,
            )
            self.assertEqual([r.symbol for r in rows], ["AAPL"])
            self.assertEqual(rows[0].active_days, 1)
            self.assertEqual(rows[0].active_bars, 2)
            self.assertAlmostEqual(rows[0].first_open, 100.0)
            self.assertAlmostEqual(rows[0].last_close, 105.0)

            # Empty candidate whitelist returns empty immediately
            empty_rows, empty_extras = aggregate_screener_date_range(
                root,
                "1Hour",
                datetime.date(2024, 1, 15),
                datetime.date(2024, 1, 16),
                ["rth"],
                symbols=[],
                include_custom_metrics=False,
            )
            self.assertEqual(empty_rows, [])
            self.assertEqual(empty_extras, [])

    def test_invalid_date_range_missing_dir_and_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Invalid date order raises ValueError
            with self.assertRaises(ValueError):
                aggregate_screener_universe(
                    root,
                    "1Day",
                    None,
                    None,
                    ["rth"],
                    start_date=datetime.date(2024, 2, 1),
                    end_date=datetime.date(2024, 1, 1),
                )

            # Missing directory returns empty gracefully
            self.assertEqual(discover_summary_months(root / "does_not_exist"), [])
            rows, extras = aggregate_screener_universe(
                root / "does_not_exist", "1Day", None, None, ["rth"]
            )
            self.assertEqual(rows, [])
            self.assertEqual(extras, [])

            # Corrupt Parquet file is skipped cleanly
            corrupt_path = root / "1Day" / "2024-01.parquet"
            corrupt_path.parent.mkdir(parents=True, exist_ok=True)
            corrupt_path.write_bytes(b"not-a-valid-parquet-file")
            good_rows = [_make_summary_row(symbol="NVDA", day=datetime.date(2024, 2, 5))]
            _write_summary_parquet(root / "1Day" / "2024-02.parquet", good_rows)

            spec = ScreenerFilterSpec(timeframe="1Day", sessions=["rth"], min_close=50.0)
            result = run_screener(
                root,
                spec,
                start_date=datetime.date(2024, 1, 1),
                end_date=datetime.date(2024, 2, 28),
                include_custom_metrics=False,
            )
            self.assertEqual(result.total_symbols, 1)
            self.assertEqual(result.passed_symbols, 1)
            self.assertEqual(result.rows[0].symbol, "NVDA")

            # Verify apply_screener_filters handles extra_rules cleanly
            res2 = apply_screener_filters(
                result.rows,
                ScreenerFilterSpec(
                    timeframe="1Day",
                    sessions=["rth"],
                    extra_rules=[FilterRule(field="missing_metric", operator=">", threshold=0.0)],
                ),
            )
            self.assertEqual(res2.passed_symbols, 0)


class TestPhase7MultiTimezoneAndTimeframeExpansion(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()

    def test_multi_timezone_discovery_all_kinds_and_legacy_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Multi-timezone layout: new_york + tokyo across multiple timeframe kinds
            for tf in ("5Sec", "5Min", "1Hour", "1Day", "1Week", "1Month"):
                _write_summary_parquet(
                    root / "new_york" / tf / "2024-02.parquet",
                    [_make_summary_row(symbol="AAPL", day=datetime.date(2024, 2, 2))],
                )
            _write_summary_parquet(
                root / "tokyo" / "1Day" / "2024-02.parquet",
                [_make_summary_row(symbol="7203", day=datetime.date(2024, 2, 2))],
            )

            tzs = discover_summary_timezones(root)
            self.assertEqual([t.slug for t in tzs], ["new_york", "tokyo"])

            ny_metas = discover_summary_months(root, timezone="America/New_York")
            self.assertEqual(
                [m.timeframe for m in ny_metas],
                ["5Sec", "5Min", "1Hour", "1Day", "1Week", "1Month"],
            )
            self.assertTrue(all(m.timezone == "America/New_York" for m in ny_metas))

            tokyo_metas = discover_summary_months(root, timezone="jst")
            self.assertEqual(len(tokyo_metas), 1)
            self.assertEqual(tokyo_metas[0].timezone, "Asia/Tokyo")
            self.assertEqual(tokyo_metas[0].timezone_slug, "tokyo")
            self.assertEqual(tokyo_metas[0].timeframe, "1Day")

            # Legacy flat layout fallback for America/New_York
            legacy_root = Path(tmp) / "legacy"
            _write_summary_parquet(
                legacy_root / "1Day" / "2024-02.parquet",
                [_make_summary_row(symbol="MSFT", day=datetime.date(2024, 2, 2))],
            )
            self.assertEqual(
                [t.slug for t in discover_summary_timezones(legacy_root)],
                ["new_york"],
            )
            self.assertEqual(len(discover_summary_months(legacy_root, "1Day")), 1)
            self.assertEqual(
                len(discover_summary_months(legacy_root, "1Day", timezone="tokyo")), 0
            )

    def test_dst_fallback_started_at_utc_sidecar_join_and_legacy_et_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # DST Fall-Back 2024-11-03: two bars share started_at_local 01:00 but have distinct started_at_utc!
            rows = [
                {
                    "symbol": "SPY",
                    "date": datetime.date(2024, 11, 4),
                    "started_at_local": datetime.datetime(2024, 11, 3, 1, 0),
                    "ended_at_local": datetime.datetime(2024, 11, 3, 2, 0),
                    "started_at_utc": datetime.datetime(2024, 11, 3, 5, 0),
                    "ended_at_utc": datetime.datetime(2024, 11, 3, 6, 0),
                    "session": "overnight",
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 10.0,
                    "vwap": 100.2,
                    "dollar_volume": 1002.0,
                    "trade_count": 1,
                    "bar_count": 1,
                },
                {
                    "symbol": "SPY",
                    "date": datetime.date(2024, 11, 4),
                    "started_at_local": datetime.datetime(2024, 11, 3, 1, 0),
                    "ended_at_local": datetime.datetime(2024, 11, 3, 2, 0),
                    "started_at_utc": datetime.datetime(2024, 11, 3, 6, 0),
                    "ended_at_utc": datetime.datetime(2024, 11, 3, 7, 0),
                    "session": "overnight",
                    "open": 100.5,
                    "high": 102.0,
                    "low": 100.0,
                    "close": 101.5,
                    "volume": 20.0,
                    "vwap": 101.0,
                    "dollar_volume": 2020.0,
                    "trade_count": 2,
                    "bar_count": 1,
                },
            ]
            _write_summary_parquet(root / "new_york" / "1Hour" / "2024-11.parquet", rows)

            sc_path = root / "new_york" / "indicators_1Hour" / "2024-11.parquet"
            sc_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["SPY", "SPY"],
                        "started_at_utc": [
                            datetime.datetime(2024, 11, 3, 5, 0),
                            datetime.datetime(2024, 11, 3, 6, 0),
                        ],
                        "session": ["overnight", "overnight"],
                        "custom_score": [1.25, 2.75],
                    }
                ),
                sc_path,
            )

            metas = discover_summary_months(root, "1Hour", timezone="America/New_York")
            df, extras = read_month_with_sidecar(
                root, metas[0], columns=None, filters=None
            )
            self.assertEqual(len(df), 2)  # zero Cartesian duplication!
            self.assertEqual(extras, ["custom_score"])
            df_sorted = df.sort_values("started_at_utc")
            self.assertEqual(list(df_sorted["custom_score"]), [1.25, 2.75])

            # Legacy Parquet with started_at_et / ended_at_et is normalized on read
            legacy_dir = Path(tmp) / "legacy_et"
            legacy_path = legacy_dir / "1Day" / "2024-01.parquet"
            legacy_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.table(
                    {
                        "symbol": ["AAPL"],
                        "date": [datetime.date(2024, 1, 15)],
                        "started_at_et": [datetime.datetime(2024, 1, 15, 9, 30)],
                        "ended_at_et": [datetime.datetime(2024, 1, 15, 16, 0)],
                        "started_at_utc": [datetime.datetime(2024, 1, 15, 14, 30)],
                        "ended_at_utc": [datetime.datetime(2024, 1, 15, 21, 0)],
                        "session": ["rth"],
                        "open": [100.0],
                        "high": [102.0],
                        "low": [99.0],
                        "close": [101.0],
                        "volume": [1000.0],
                        "vwap": [100.5],
                        "dollar_volume": [100500.0],
                        "trade_count": [50],
                        "bar_count": [390],
                    }
                ),
                legacy_path,
            )
            leg_metas = discover_summary_months(legacy_dir, "1Day")
            leg_df, leg_extras = read_month_with_sidecar(
                legacy_dir, leg_metas[0], columns=None, filters=None
            )
            self.assertIn("started_at_local", leg_df.columns)
            self.assertIn("ended_at_local", leg_df.columns)
            self.assertEqual(leg_extras, [])

    def test_screener_filter_spec_alias_normalization_and_fail_fast(self) -> None:
        spec = ScreenerFilterSpec.model_validate(
            {"timezone": "tokyo", "timeframe": "5m", "sessions": ["rth"]}
        )
        self.assertEqual(spec.timezone, "Asia/Tokyo")
        self.assertEqual(spec.timezone_slug, "tokyo")
        self.assertEqual(spec.timeframe, "5Min")

        for bad_tf in ("1Tick", "1Sec", "1Min", "2Hour"):
            with self.assertRaises(ValueError):
                ScreenerFilterSpec.model_validate({"timeframe": bad_tf})

        with self.assertRaises(ValueError):
            ScreenerFilterSpec.model_validate({"timezone": "Mars/Olympus"})


if __name__ == "__main__":
    unittest.main()
