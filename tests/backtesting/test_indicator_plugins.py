"""Unit tests for Phase 1 indicator contract, plugins, and Nautilus wrappers."""

from __future__ import annotations

import datetime
import math
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.model.data import Bar, BarType, QuoteTick, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from pydantic import ValidationError

from indicator.builtins import (
    AtrParams,
    AtrPlugin,
    BollingerBandsParams,
    BollingerBandsPlugin,
    EmaPlugin,
    MacdParams,
    MacdPlugin,
    PeriodPriceParams,
    RsiParams,
    RsiPlugin,
    SmaPlugin,
    VwapParams,
    VwapPlugin,
)
from indicator.contract import (
    Categorical,
    FloatRange,
    IndicatorOutputSpec,
    IndicatorPlugin,
    IndicatorState,
    InputFeedSpec,
    IntRange,
    register_indicator,
)
from indicator.plugins import (
    discover_indicator_plugins,
    get_indicator_plugin,
    list_indicator_plugins,
    reset_indicator_plugin_registry,
    unregister_indicator_plugin,
)
from indicator.plugins.intraday import (
    IntradayAtrParams,
    IntradayAtrPlugin,
    IntradayEmptyParams,
    SessionAmplitudePlugin,
    SessionDollarVolumePlugin,
    SessionHighPlugin,
    SessionHighTimePlugin,
    SessionLowPlugin,
    SessionLowTimePlugin,
    SessionOpenPlugin,
)

NY_TZ = ZoneInfo("America/New_York")
BAR_TYPE = BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL")
INSTRUMENT_ID = InstrumentId.from_str("AAPL.SIM")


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


def _bars_to_df(bars: list[Bar]) -> pd.DataFrame:
    rows = [
        {
            "timestamp": datetime.datetime.fromtimestamp(
                b.ts_event / 1_000_000_000, tz=datetime.timezone.utc
            ),
            "open": b.open.as_double(),
            "high": b.high.as_double(),
            "low": b.low.as_double(),
            "close": b.close.as_double(),
            "volume": b.volume.as_double(),
        }
        for b in bars
    ]
    return pd.DataFrame(rows)


def _make_quote_tick(
    ts_utc: datetime.datetime, bid: float, ask: float
) -> QuoteTick:
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    return QuoteTick(
        instrument_id=INSTRUMENT_ID,
        bid_price=Price.from_str(f"{bid:.4f}"),
        ask_price=Price.from_str(f"{ask:.4f}"),
        bid_size=Quantity.from_str("10"),
        ask_size=Quantity.from_str("10"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_trade_tick(
    ts_utc: datetime.datetime, price: float, size: float = 5.0
) -> TradeTick:
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.4f}"),
        size=Quantity.from_str(f"{size:.0f}"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("1"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _is_nan(value: object) -> bool:
    return isinstance(value, float) and math.isnan(value)


class TestIndicatorContract(unittest.TestCase):
    def test_search_space_validation(self) -> None:
        self.assertEqual(IntRange(low=2, high=10, step=2).low, 2)
        self.assertEqual(FloatRange(low=0.1, high=1.0, log=True).high, 1.0)
        self.assertEqual(Categorical(choices=("a", "b")).choices, ("a", "b"))

        with self.assertRaises(ValidationError):
            IntRange(low=10, high=2)
        with self.assertRaises(ValidationError):
            IntRange(low=0, high=10, log=True)
        with self.assertRaises(ValidationError):
            FloatRange(low=2.0, high=1.0)
        with self.assertRaises(ValidationError):
            FloatRange(low=0.0, high=1.0, log=True)
        with self.assertRaises(ValidationError):
            Categorical(choices=())
        with self.assertRaises(ValidationError):
            InputFeedSpec(kind="bar", unknown_key=1)  # type: ignore[call-arg]
        with self.assertRaises(ValidationError):
            IndicatorOutputSpec(name="value", dtype="float", extra="nope")  # type: ignore[call-arg]

    def test_protocol_compliance_for_plugins_and_states(self) -> None:
        plugin = SessionOpenPlugin()
        self.assertIsInstance(plugin, IndicatorPlugin)
        state = plugin.create_state(IntradayEmptyParams(), NY_TZ)
        self.assertIsInstance(state, IndicatorState)


class TestIndicatorRegistryAndDiscovery(unittest.TestCase):
    def test_discovery_skips_private_modules_and_loads_intraday(self) -> None:
        import indicator.plugins.intraday as intraday_mod

        reset_indicator_plugin_registry()
        with patch.object(
            intraday_mod,
            "__name__",
            intraday_mod.__name__,
        ):
            discovered = discover_indicator_plugins()
            # Modules already imported in this process won't re-run decorators on
            # plain import_module, so explicitly verify discovery list skips '_'
            self.assertIn("indicator.plugins.intraday", discovered)
            self.assertFalse(
                any(m.rsplit(".", 1)[-1].startswith("_") for m in discovered)
            )
            self.assertFalse(
                any(m.endswith(".registry") for m in discovered)
            )

        # Re-register intraday and built-in plugins after reset so later tests see a clean registry.
        import importlib
        import indicator.builtins as builtins_mod

        importlib.reload(intraday_mod)
        importlib.reload(builtins_mod)
        for name in (
            "session_open",
            "session_high",
            "session_low",
            "session_high_time",
            "session_low_time",
            "session_dollar_volume",
            "session_amplitude",
            "intraday_atr",
        ):
            self.assertEqual(get_indicator_plugin(name).name, name)
        with self.assertRaises(KeyError):
            get_indicator_plugin("example_indicator")
        self.assertTrue(len(list_indicator_plugins()) >= 8)

    def test_duplicate_registration_raises(self) -> None:
        class _DupPlugin(SessionOpenPlugin):
            pass

        with self.assertRaises(ValueError):
            register_indicator(_DupPlugin())

    def test_unregister_unknown_is_noop(self) -> None:
        unregister_indicator_plugin("__does_not_exist__")


class TestIntradayIndicatorPlugins(unittest.TestCase):
    def test_no_inf_sentinels_and_dst_aware_times(self) -> None:
        open_state = SessionOpenPlugin().create_state(IntradayEmptyParams(), NY_TZ)
        high_state = SessionHighPlugin().create_state(IntradayEmptyParams(), NY_TZ)
        low_state = SessionLowPlugin().create_state(IntradayEmptyParams(), NY_TZ)
        high_time_state = SessionHighTimePlugin().create_state(
            IntradayEmptyParams(), NY_TZ
        )
        low_time_state = SessionLowTimePlugin().create_state(
            IntradayEmptyParams(), NY_TZ
        )
        dv_state = SessionDollarVolumePlugin().create_state(
            IntradayEmptyParams(), NY_TZ
        )
        amp_state = SessionAmplitudePlugin().create_state(IntradayEmptyParams(), NY_TZ)
        atr_state = IntradayAtrPlugin().create_state(IntradayAtrParams(period=2), NY_TZ)

        # Pre-warm-up non-bar event returns NaN/None, never ±inf.
        tick = _make_quote_tick(
            datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc),
            100.0,
            100.1,
        )
        for st in (open_state, high_state, low_state, dv_state, amp_state, atr_state):
            val = st.on_event(tick, {})["value"]
            self.assertTrue(_is_nan(val), f"Expected NaN, got {val!r}")
        self.assertIsNone(high_time_state.on_event(tick, {})["value"])
        self.assertIsNone(low_time_state.on_event(tick, {})["value"])

        # Winter EST (UTC-5): 14:30 UTC == 09:30 New York
        b1 = _make_bar(
            datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc),
            100.0,
            105.0,
            99.0,
            104.0,
            100.0,
        )
        o1 = open_state.on_event(b1, {})["value"]
        h1 = high_state.on_event(b1, {})["value"]
        l1 = low_state.on_event(b1, {})["value"]
        self.assertEqual(o1, 100.0)
        self.assertEqual(h1, 105.0)
        self.assertEqual(l1, 99.0)
        self.assertEqual(
            high_time_state.on_event(b1, {"session_high": h1})["value"],
            datetime.time(9, 30),
        )
        self.assertEqual(
            low_time_state.on_event(b1, {"session_low": l1})["value"],
            datetime.time(9, 30),
        )
        self.assertAlmostEqual(
            float(dv_state.on_event(b1, {})["value"]),  # type: ignore[arg-type]
            ((100.0 + 105.0 + 99.0 + 104.0) / 4.0) * 100.0,
        )
        self.assertAlmostEqual(
            float(
                amp_state.on_event(
                    b1, {"session_high": h1, "session_low": l1, "session_open": o1}
                )["value"]  # type: ignore[arg-type]
            ),
            (105.0 - 99.0) / 100.0,
        )
        # ATR with period=2 needs 3 bars (2 true ranges)
        self.assertTrue(_is_nan(atr_state.on_event(b1, {})["value"]))

        # Reset for summer EDT (UTC-4): 13:30 UTC == 09:30 New York
        for st in (
            open_state,
            high_state,
            low_state,
            high_time_state,
            low_time_state,
            dv_state,
            amp_state,
            atr_state,
        ):
            st.reset_session()
        self.assertTrue(_is_nan(open_state.on_event(tick, {})["value"]))
        self.assertIsNone(high_time_state.on_event(tick, {})["value"])

        b_edt = _make_bar(
            datetime.datetime(2026, 7, 6, 13, 30, tzinfo=datetime.timezone.utc),
            200.0,
            206.0,
            198.0,
            202.0,
            50.0,
        )
        h_edt = high_state.on_event(b_edt, {})["value"]
        self.assertEqual(
            high_time_state.on_event(b_edt, {"session_high": h_edt})["value"],
            datetime.time(9, 30),
        )

        # Verify intraday_atr warms up after period + 1 bars
        b2 = _make_bar(
            datetime.datetime(2026, 7, 6, 13, 31, tzinfo=datetime.timezone.utc),
            202.0,
            208.0,
            200.0,
            206.0,
        )
        b3 = _make_bar(
            datetime.datetime(2026, 7, 6, 13, 32, tzinfo=datetime.timezone.utc),
            206.0,
            210.0,
            204.0,
            208.0,
        )
        atr_state.on_event(b_edt, {})
        self.assertTrue(_is_nan(atr_state.on_event(b2, {})["value"]))
        atr_val = atr_state.on_event(b3, {})["value"]
        self.assertIsInstance(atr_val, float)
        self.assertTrue(math.isfinite(float(atr_val)))  # type: ignore[arg-type]

        # Ensure source file contains no ±inf sentinel defaults.
        source = Path("indicator/plugins/intraday.py").read_text(encoding="utf-8")
        self.assertNotIn('float("inf")', source)
        self.assertNotIn('float("-inf")', source)


class TestBuiltinNautilusIndicators(unittest.TestCase):
    def _sample_bars(self) -> list[Bar]:
        start = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
        closes = [10.0, 11.0, 12.0, 11.5, 13.0, 12.5, 14.0, 13.5, 15.0, 14.5]
        return [
            _make_bar(
                start + datetime.timedelta(minutes=i),
                c - 0.2,
                c + 0.5,
                c - 0.5,
                c,
                volume=100.0 + i * 10.0,
            )
            for i, c in enumerate(closes)
        ]

    def test_metadata_and_validation(self) -> None:
        self.assertEqual(SmaPlugin().warmup_bars(PeriodPriceParams(period=5)), 5)
        self.assertEqual(EmaPlugin().warmup_bars(PeriodPriceParams(period=8)), 8)
        self.assertEqual(AtrPlugin().warmup_bars(AtrParams(period=14)), 14)
        self.assertEqual(RsiPlugin().warmup_bars(RsiParams(period=14)), 14)
        self.assertEqual(VwapPlugin().warmup_bars(VwapParams()), 1)
        self.assertEqual(
            [o.name for o in BollingerBandsPlugin().outputs_for(BollingerBandsParams())],
            ["upper", "middle", "lower"],
        )
        self.assertEqual(
            MacdPlugin().warmup_bars(MacdParams(fast_period=3, slow_period=7)), 7
        )
        with self.assertRaises(ValidationError):
            MacdParams(fast_period=10, slow_period=10)

    def test_incremental_vs_batch_parity(self) -> None:
        bars = self._sample_bars()
        df = _bars_to_df(bars)

        cases = [
            (SmaPlugin(), PeriodPriceParams(period=3)),
            (EmaPlugin(), PeriodPriceParams(period=3)),
            (RsiPlugin(), RsiParams(period=3)),
            (AtrPlugin(), AtrParams(period=3)),
            (BollingerBandsPlugin(), BollingerBandsParams(period=3, k=2.0)),
            (MacdPlugin(), MacdParams(fast_period=3, slow_period=5)),
            (VwapPlugin(), VwapParams()),
        ]
        for plugin, params in cases:
            state = plugin.create_state(params, NY_TZ)  # type: ignore[arg-type]
            inc_rows = [dict(state.on_event(bar, {})) for bar in bars]
            inc_df = pd.DataFrame(inc_rows)
            batch_df = plugin.compute_batch(df, None, params, NY_TZ)  # type: ignore[arg-type]

            self.assertEqual(list(inc_df.columns), list(batch_df.columns))
            for col in batch_df.columns:
                for i in range(len(bars)):
                    inc_val = float(inc_df.iloc[i][col])
                    bat_val = float(batch_df.iloc[i][col])
                    if math.isnan(inc_val) or math.isnan(bat_val):
                        self.assertTrue(
                            math.isnan(inc_val) and math.isnan(bat_val),
                            f"{plugin.name}.{col}[{i}] NaN mismatch: {inc_val} vs {bat_val}",
                        )
                    else:
                        self.assertAlmostEqual(
                            inc_val,
                            bat_val,
                            places=10,
                            msg=f"{plugin.name}.{col}[{i}] value mismatch",
                        )

    def test_tick_inputs_update_without_error(self) -> None:
        ts = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
        quote = _make_quote_tick(ts, 100.0, 100.2)
        trade = _make_trade_tick(ts + datetime.timedelta(seconds=1), 100.1, 25.0)

        for plugin, params, key in (
            (SmaPlugin(), PeriodPriceParams(period=2, price_type="MID"), "value"),
            (EmaPlugin(), PeriodPriceParams(period=2, price_type="MID"), "value"),
            (BollingerBandsPlugin(), BollingerBandsParams(period=2, k=2.0), "middle"),
            (
                MacdPlugin(),
                MacdParams(fast_period=2, slow_period=4, price_type="MID"),
                "value",
            ),
        ):
            state = plugin.create_state(params, NY_TZ)  # type: ignore[arg-type]
            self.assertIn(key, state.on_event(quote, {}))

        for plugin, params, key in (
            (SmaPlugin(), PeriodPriceParams(period=2, price_type="LAST"), "value"),
            (EmaPlugin(), PeriodPriceParams(period=2, price_type="LAST"), "value"),
            (BollingerBandsPlugin(), BollingerBandsParams(period=2, k=2.0), "middle"),
            (
                MacdPlugin(),
                MacdParams(fast_period=2, slow_period=4, price_type="LAST"),
                "value",
            ),
        ):
            state = plugin.create_state(params, NY_TZ)  # type: ignore[arg-type]
            self.assertIn(key, state.on_event(trade, {}))

        bar_only = (InputFeedSpec(kind="bar"),)
        self.assertEqual(AtrPlugin().input_feeds, bar_only)
        self.assertEqual(RsiPlugin().input_feeds, bar_only)
        self.assertEqual(VwapPlugin().input_feeds, bar_only)


if __name__ == "__main__":
    unittest.main()
