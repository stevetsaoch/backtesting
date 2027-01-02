"""Unit tests for the fast NiceGUI + Plotly Candle & Volume viewer."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pyarrow as pa
import pyarrow.parquet as pq

from gui.bar_loader import (
    _decode_fixed128_column,
    _parse_interval_filename,
    filter_session_df,
    load_bars_df,
)
from gui.app import TradeDeepLinkContext
from gui.components.nav import NAV_ITEMS, is_nav_item_active
from gui.components.plotly_chart import (
    BG_COLOR,
    build_plotly_figure,
    deduplicate_axis_labels,
)
from gui.discovery import (
    clear_bar_types_cache,
    filter_symbols,
    list_bar_types,
    parse_instrument_symbol,
)
from gui.settings import DEFAULT_CATALOG_PATH, GuiSettings, load_settings
from gui.studio.indicators_page import register_indicator_studio_page
from gui.studio.presets_page import register_preset_studio_page
from gui.studio.signals_page import register_signal_studio_page


def _encode_fixed128(values: list[float], *, signed: bool) -> pa.Array:
    raw = [
        int(round(v * 1e16)).to_bytes(16, byteorder="little", signed=signed)
        for v in values
    ]
    return pa.array(raw, type=pa.binary(16))


def _write_bar_parquet(
    path: Path,
    ts_utc_list: list[datetime],
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float],
) -> None:
    ts_ns = [int(dt.timestamp() * 1_000_000_000) for dt in ts_utc_list]
    table = pa.table(
        {
            "open": _encode_fixed128(opens, signed=True),
            "high": _encode_fixed128(highs, signed=True),
            "low": _encode_fixed128(lows, signed=True),
            "close": _encode_fixed128(closes, signed=True),
            "volume": _encode_fixed128(volumes, signed=False),
            "ts_event": pa.array(ts_ns, type=pa.uint64()),
            "ts_init": pa.array(ts_ns, type=pa.uint64()),
        }
    )
    pq.write_table(table, path)


class TestSettings(unittest.TestCase):
    def test_missing_env_falls_back_to_default(self) -> None:
        settings = load_settings(env_path=Path("/nonexistent/does_not_exist.toml"))
        self.assertEqual(settings.catalog_path, DEFAULT_CATALOG_PATH)
        self.assertIsNone(settings.events_dir)
        self.assertIsNone(settings.env_path)

    def test_reads_toml_and_allows_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "config.toml"
            env_file.write_text(
                '[nautilus]\n'
                'catalog_path = "/tmp/from_toml"\n'
                'record_path = "/tmp/events_from_toml"\n'
            )
            s1 = load_settings(env_path=env_file)
            self.assertEqual(s1.catalog_path, Path("/tmp/from_toml"))
            self.assertEqual(s1.events_dir, Path("/tmp/events_from_toml"))
            self.assertEqual(s1.env_path, env_file)

            s2 = load_settings(
                catalog_override="/tmp/override",
                events_dir_override="/tmp/events_override",
                env_path=env_file,
            )
            self.assertEqual(s2.catalog_path, Path("/tmp/override"))
            self.assertEqual(s2.events_dir, Path("/tmp/events_override"))

    def test_corrupt_toml_falls_back_defensively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "bad.toml"
            env_file.write_text("not valid toml [[[")
            settings = load_settings(env_path=env_file)
            self.assertEqual(settings.catalog_path, DEFAULT_CATALOG_PATH)
            self.assertIsNone(settings.events_dir)


class TestDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        clear_bar_types_cache()

    def test_parse_instrument_symbol_handles_dotted_symbols(self) -> None:
        self.assertEqual(parse_instrument_symbol("AAPL.NASDAQ"), ("AAPL", "NASDAQ"))
        self.assertEqual(parse_instrument_symbol("AAC.U.SIM"), ("AAC.U", "SIM"))
        self.assertEqual(parse_instrument_symbol("AAC.WS.SIM"), ("AAC.WS", "SIM"))
        self.assertEqual(parse_instrument_symbol("SPY"), ("SPY", ""))

    def test_list_bar_types_caching_and_force_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bar_dir = Path(tmp) / "data" / "bar"
            bar_dir.mkdir(parents=True)
            (bar_dir / "AAPL.SIM-1-MINUTE-LAST-EXTERNAL").mkdir()
            (bar_dir / "AAC.U.SIM-1-MINUTE-LAST-EXTERNAL").mkdir()
            (bar_dir / "INVALID_DIR_NAME").mkdir()

            refs1 = list_bar_types(tmp)
            self.assertEqual(len(refs1), 2)
            self.assertEqual(filter_symbols(refs1, "aac"), ["AAC.U.SIM"])

            # Add another directory: cached call still returns 2, force_refresh picks it up
            (bar_dir / "MSFT.SIM-1-DAY-LAST-EXTERNAL").mkdir()
            self.assertEqual(len(list_bar_types(tmp)), 2)
            refs2 = list_bar_types(tmp, force_refresh=True)
            self.assertEqual(len(refs2), 3)

    def test_list_bar_types_missing_dir_returns_empty(self) -> None:
        self.assertEqual(list_bar_types("/nonexistent/catalog/path"), [])


class TestFastBarLoader(unittest.TestCase):
    def test_parse_interval_filename(self) -> None:
        name = "2026-09-01T08-01-00-000000000Z_2026-09-02T00-00-00-000000000Z.parquet"
        parsed = _parse_interval_filename(name)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        s_ns, e_ns = parsed
        self.assertLess(s_ns, e_ns)
        self.assertIsNone(_parse_interval_filename("arbitrary.parquet"))

    def test_decode_fixed128_column(self) -> None:
        signed_arr = _encode_fixed128([316.55, 0.0, -12.25], signed=True)
        decoded_s = _decode_fixed128_column(signed_arr, signed=True)
        np.testing.assert_allclose(decoded_s, [316.55, 0.0, -12.25], rtol=1e-12)

        # Unsigned volume large enough to overflow signed int64 low word
        unsigned_arr = _encode_fixed128([36664.0, 1234567.0], signed=False)
        decoded_u = _decode_fixed128_column(unsigned_arr, signed=False)
        np.testing.assert_allclose(decoded_u, [36664.0, 1234567.0], rtol=1e-12)

        empty_arr = pa.array([], type=pa.binary(16))
        self.assertEqual(len(_decode_fixed128_column(empty_arr, signed=True)), 0)

    def test_load_bars_df_pruning_dst_and_session_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bt = "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            bar_dir = Path(tmp) / "data" / "bar" / bt
            bar_dir.mkdir(parents=True)

            # File 1: 2026-01-15 (EST, UTC-5) — should be pruned when querying July
            f_jan = bar_dir / "2026-01-15T14-29-00-000000000Z_2026-01-15T21-00-00-000000000Z.parquet"
            _write_bar_parquet(
                f_jan,
                [
                    datetime(2026, 1, 15, 14, 29, tzinfo=timezone.utc),
                    datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc),
                    datetime(2026, 1, 15, 21, 0, tzinfo=timezone.utc),
                ],
                [50.0, 50.0, 51.0],
                [51.0, 52.0, 52.0],
                [49.0, 49.0, 50.0],
                [50.0, 51.0, 51.0],
                [10.0, 20.0, 30.0],
            )

            # File 2: 2026-07-15 (EDT, UTC-4)
            f_jul = bar_dir / "2026-07-15T13-29-00-000000000Z_2026-07-15T20-01-00-000000000Z.parquet"
            _write_bar_parquet(
                f_jul,
                [
                    datetime(2026, 7, 15, 13, 29, tzinfo=timezone.utc),  # 09:29 EDT (out)
                    datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc),  # 09:30 EDT (in)
                    datetime(2026, 7, 15, 20, 0, tzinfo=timezone.utc),   # 16:00 EDT (in)
                    datetime(2026, 7, 15, 20, 1, tzinfo=timezone.utc),   # 16:01 EDT (out)
                ],
                [100.0, 100.0, 101.0, 102.0],
                [101.0, 102.0, 103.0, 102.0],
                [99.0, 99.0, 100.0, 101.0],
                [100.0, 101.0, 102.0, 101.0],
                [100.0, 200.0, 300.0, 50.0],
            )

            eth_df = load_bars_df(tmp, bt, start="2026-07-15", end="2026-07-15", session=None)
            self.assertEqual(len(eth_df), 4)
            rth_df = filter_session_df(eth_df, "rth")
            self.assertEqual(len(rth_df), 2)
            self.assertEqual(rth_df["timestamp"].iloc[0].strftime("%H:%M"), "09:30")
            self.assertEqual(rth_df["timestamp"].iloc[1].strftime("%H:%M"), "16:00")

            # Verify EST conversion
            jan_rth = load_bars_df(tmp, bt, start="2026-01-15", end="2026-01-15", session="rth")
            self.assertEqual(len(jan_rth), 2)
            self.assertEqual(jan_rth["timestamp"].iloc[0].strftime("%H:%M"), "09:30")
            self.assertEqual(jan_rth["timestamp"].iloc[1].strftime("%H:%M"), "16:00")


            # Empty string date bounds are normalized to None (do not crash)
            empty_bound_df = load_bars_df(tmp, bt, start="", end="", session=None)
            self.assertEqual(len(empty_bound_df), 7)


class TestPlotlyChart(unittest.TestCase):
    def test_empty_dataframe_returns_valid_dark_figure(self) -> None:
        fig = build_plotly_figure(pd.DataFrame())
        self.assertIsInstance(fig, go.Figure)
        fig_dict = fig.to_dict()
        self.assertEqual(fig_dict["layout"]["paper_bgcolor"], BG_COLOR)

    def test_candles_and_optional_volume_only(self) -> None:
        df = pd.DataFrame(
            {
                "timestamp": pd.date_range("2026-07-15 09:30", periods=3, freq="min", tz="America/New_York"),
                "open": [100.0, 101.0, 103.0],
                "high": [102.0, 104.0, 105.0],
                "low": [99.0, 100.0, 102.0],
                "close": [101.0, 103.0, 102.0],
                "volume": [1000.0, 1500.0, 900.0],
            }
        )

        # Default compact (gapless) mode uses category x-axis
        fig_vol = build_plotly_figure(df, show_volume=True, session="rth", title="AAPL")
        self.assertEqual([type(t).__name__ for t in fig_vol.data], ["Candlestick", "Bar"])
        fig_vol_dict = fig_vol.to_dict()
        self.assertEqual(fig_vol_dict["layout"]["xaxis"]["type"], "category")
        self.assertEqual(fig_vol_dict["layout"]["paper_bgcolor"], BG_COLOR)

        # Calendar mode preserves date x-axis with RTH/ETH rangebreaks
        fig_cal_rth = build_plotly_figure(
            df, show_volume=True, session="rth", title="AAPL", axis_mode="calendar"
        )
        fig_cal_rth_dict = fig_cal_rth.to_dict()
        self.assertEqual(fig_cal_rth_dict["layout"]["xaxis"]["type"], "date")
        self.assertEqual(len(fig_cal_rth_dict["layout"]["xaxis"]["rangebreaks"]), 2)

        fig_no_vol = build_plotly_figure(
            df, show_volume=False, session="eth", axis_mode="calendar"
        )
        self.assertEqual([type(t).__name__ for t in fig_no_vol.data], ["Candlestick"])
        fig_no_vol_dict = fig_no_vol.to_dict()
        self.assertEqual(len(fig_no_vol_dict["layout"]["xaxis"]["rangebreaks"]), 1)

    def test_deduplicate_axis_labels_handles_dst_repeats(self) -> None:
        labels = ["2024-11-03 01:00", "2024-11-03 01:00", "2024-11-03 02:00"]
        self.assertEqual(
            deduplicate_axis_labels(labels),
            ["2024-11-03 01:00", "2024-11-03 01:00 (2)", "2024-11-03 02:00"],
        )


class TestStudioNavAndRoutePlumbing(unittest.TestCase):
    def test_top_nav_tab_order(self) -> None:
        self.assertEqual(
            [label for label, _, _ in NAV_ITEMS],
            ["Data", "Summary", "Viewer", "Parquet", "Studio", "Runs", "Events", "Results"],
        )
        nav_routes = {label: route for label, route, _ in NAV_ITEMS}
        self.assertEqual(nav_routes["Data"], "/")
        self.assertEqual(nav_routes["Viewer"], "/viewer")

    def test_is_nav_item_active_prefix_matches_studio_routes(self) -> None:
        for studio_route in ("/studio/presets", "/studio/indicators", "/studio/signals"):
            self.assertTrue(is_nav_item_active(studio_route, "/studio/presets"))
            self.assertFalse(is_nav_item_active(studio_route, "/summary"))
            self.assertFalse(is_nav_item_active(studio_route, "/"))
            self.assertFalse(is_nav_item_active(studio_route, "/viewer"))

        self.assertTrue(is_nav_item_active("/summary", "/summary"))
        self.assertFalse(is_nav_item_active("/summary", "/studio/presets"))
        self.assertTrue(is_nav_item_active("/", "/"))
        self.assertTrue(is_nav_item_active("/viewer", "/viewer"))
        self.assertFalse(is_nav_item_active("/runs", "/studio/presets"))

    def test_studio_registrations_accept_optional_settings(self) -> None:
        settings = GuiSettings(catalog_path=DEFAULT_CATALOG_PATH)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            register_preset_studio_page(presets_dir=tmp)
            register_preset_studio_page(presets_dir=tmp, settings=None)
            register_preset_studio_page(presets_dir=tmp, settings=settings)

            register_indicator_studio_page(plugins_dir=tmp)
            register_indicator_studio_page(plugins_dir=tmp, settings=None)
            register_indicator_studio_page(plugins_dir=tmp, settings=settings)

            register_signal_studio_page(plugins_dir=tmp)
            register_signal_studio_page(plugins_dir=tmp, settings=None)
            register_signal_studio_page(plugins_dir=tmp, settings=settings)

    def test_trade_deep_link_context_sanitization(self) -> None:
        empty = TradeDeepLinkContext(run_dir="   ", mission_id="", trade_id=None)
        self.assertFalse(empty.is_active)
        self.assertEqual(empty.summary_text, "")
        self.assertEqual(empty.results_url, "/results")

        populated = TradeDeepLinkContext(
            run_dir=" /tmp/r1 ",
            mission_id=" m1 ",
            trade_id=" ",
        )
        self.assertTrue(populated.is_active)
        self.assertEqual(populated.run_dir, "/tmp/r1")
        self.assertEqual(populated.mission_id, "m1")
        self.assertIsNone(populated.trade_id)
        self.assertEqual(populated.summary_text, "Run: /tmp/r1 | Mission: m1")
        self.assertEqual(populated.results_url, "/results?run_dir=%2Ftmp%2Fr1")


if __name__ == "__main__":
    unittest.main()
