"""Unit tests for Phase 2 IndicatorRuntimeHub and AST contract validator."""

from __future__ import annotations

import datetime
import math
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from pydantic import Field

import indicator.builtins  # noqa: F401 - register Nautilus built-in plugins
from indicator.contract import (
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
)
from indicator.plugins import (
    get_indicator_plugin,
    list_indicator_plugins,
    unregister_indicator_plugin,
)
from indicator.plugins.intraday import (
    SessionAmplitudePlugin,
    SessionHighPlugin,
    SessionLowPlugin,
    SessionOpenPlugin,
)
from indicator.runtime import IndicatorBinding, IndicatorRuntimeHub
from indicator.validator import (
    save_and_reload_indicator_module,
    validate_indicator_source,
)

NY_TZ = ZoneInfo("America/New_York")
BAR_TYPE_1M = BarType.from_str("AAPL.SIM-1-MINUTE-LAST-EXTERNAL")
BAR_TYPE_5M = BarType.from_str("AAPL.SIM-5-MINUTE-LAST-EXTERNAL")


def _make_bar(
    ts_utc: datetime.datetime,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    *,
    bar_type: BarType = BAR_TYPE_1M,
    volume: float = 100.0,
) -> Bar:
    ts_ns = int(ts_utc.timestamp() * 1_000_000_000)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(f"{open_px:.4f}"),
        high=Price.from_str(f"{high_px:.4f}"),
        low=Price.from_str(f"{low_px:.4f}"),
        close=Price.from_str(f"{close_px:.4f}"),
        volume=Quantity.from_str(f"{volume:.0f}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


class _SpreadParams(IndicatorParams):
    scale: float = Field(default=1.0, gt=0.0)


class _SpreadState:
    def __init__(self, scale: float) -> None:
        self._scale = scale

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del event
        a = upstream.get("a")
        b = upstream.get("b")
        if (
            isinstance(a, (int, float))
            and not isinstance(a, bool)
            and isinstance(b, (int, float))
            and not isinstance(b, bool)
            and math.isfinite(float(a))
            and math.isfinite(float(b))
        ):
            return {"diff": (float(a) - float(b)) * self._scale}
        return {"diff": math.nan}

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return


class _SpreadPlugin:
    name: str = "_test_spread"
    description: str = "Difference between two upstream slots."
    params_model: type[_SpreadParams] = _SpreadParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("a", "b")

    def outputs_for(self, params: _SpreadParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="diff", dtype="float", pane="sub"),)

    def warmup_bars(self, params: _SpreadParams) -> int:
        del params
        return 1

    def create_state(self, params: _SpreadParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        return _SpreadState(params.scale)

    def compute_batch(
        self,
        events_df: pd.DataFrame,
        upstream_df: pd.DataFrame | None,
        params: _SpreadParams,
        market_tz: ZoneInfo,
    ) -> pd.DataFrame:
        del market_tz
        assert upstream_df is not None
        diff = (upstream_df["a"] - upstream_df["b"]) * params.scale
        return pd.DataFrame({"diff": diff}, index=events_df.index)


class _CyclePlugin:
    name: str = "_test_cycle"
    description: str = "Single-slot plugin for cycle detection tests."
    params_model: type[_SpreadParams] = _SpreadParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("in_val",)

    def outputs_for(self, params: _SpreadParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="out_val", dtype="float", pane="sub"),)

    def warmup_bars(self, params: _SpreadParams) -> int:
        del params
        return 1

    def create_state(self, params: _SpreadParams, market_tz: ZoneInfo) -> IndicatorState:
        del params, market_tz
        return _SpreadState(1.0)


def _lookup_with_test_plugins(name: str):
    extras = {
        "session_open": SessionOpenPlugin(),
        "session_high": SessionHighPlugin(),
        "session_low": SessionLowPlugin(),
        "session_amplitude": SessionAmplitudePlugin(),
        "_test_spread": _SpreadPlugin(),
        "_test_cycle": _CyclePlugin(),
    }
    if name in extras:
        return extras[name]
    return get_indicator_plugin(name)


VALID_PLUGIN_SOURCE = """
from collections.abc import Mapping
from zoneinfo import ZoneInfo
from nautilus_trader.model.data import Bar
from pydantic import Field
from indicator.contract import (
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
    register_indicator,
)

class DoubleCloseParams(IndicatorParams):
    mult: float = Field(default=2.0, gt=0.0)

class _DoubleCloseState:
    def __init__(self, mult: float) -> None:
        self._mult = mult

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            return {"value": event.close.as_double() * self._mult}
        return {"value": None}

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return

@register_indicator
class DoubleClosePlugin:
    name: str = "_temp_double_close_test"
    description: str = "Doubles bar close."
    params_model: type[DoubleCloseParams] = DoubleCloseParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(self, params: DoubleCloseParams) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: DoubleCloseParams) -> int:
        del params
        return 1

    def create_state(self, params: DoubleCloseParams, market_tz: ZoneInfo) -> IndicatorState:
        del market_tz
        return _DoubleCloseState(params.mult)
"""


class TestIndicatorRuntimeHub(unittest.TestCase):
    def test_multiple_aliases_and_feed_override(self) -> None:
        hub = IndicatorRuntimeHub(
            [
                IndicatorBinding(
                    id="high_1m", plugin_name="session_high", feed_override="1m"
                ),
                IndicatorBinding(
                    id="high_5m", plugin_name="session_high", feed_override="5m"
                ),
                IndicatorBinding(
                    id="spread",
                    plugin_name="_test_spread",
                    input_bindings={"a": "high_5m.value", "b": "high_1m.value"},
                ),
            ],
            market_tz=NY_TZ,
            plugin_lookup=_lookup_with_test_plugins,
        )
        self.assertEqual(hub.execution_order[-1], "spread")

        t0 = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)
        hub.on_event("AAPL.SIM", _make_bar(t0, 100, 102, 99, 101), feed_tag="1m")
        view_after_1m = hub.on_event(
            "AAPL.SIM",
            _make_bar(t0, 100, 106, 99, 104, bar_type=BAR_TYPE_5M),
            feed_tag="5m",
        )
        self.assertEqual(view_after_1m.get_float("high_1m.value"), 102.0)
        self.assertEqual(view_after_1m.get_float("high_5m.value"), 106.0)
        self.assertAlmostEqual(float(view_after_1m.get_float("spread.diff")), 4.0)  # type: ignore[arg-type]

        hub.reset_session("AAPL.SIM")
        self.assertEqual(len(hub.view("AAPL.SIM")), 0)

    def test_dag_validation_errors(self) -> None:
        # Cycle detection
        with self.assertRaisesRegex(ValueError, "cycle"):
            IndicatorRuntimeHub(
                [
                    IndicatorBinding(
                        id="c1",
                        plugin_name="_test_cycle",
                        input_bindings={"in_val": "c2.out_val"},
                    ),
                    IndicatorBinding(
                        id="c2",
                        plugin_name="_test_cycle",
                        input_bindings={"in_val": "c1.out_val"},
                    ),
                ],
                plugin_lookup=_lookup_with_test_plugins,
            )

        # Missing upstream binding alias
        with self.assertRaisesRegex(ValueError, "missing upstream binding"):
            IndicatorRuntimeHub(
                [
                    IndicatorBinding(
                        id="amp",
                        plugin_name="session_amplitude",
                        input_bindings={
                            "session_high": "nope.value",
                            "session_low": "nope.value",
                            "session_open": "nope.value",
                        },
                    )
                ],
                plugin_lookup=_lookup_with_test_plugins,
            )

        # Missing required slot
        with self.assertRaisesRegex(ValueError, "missing required upstream slot"):
            IndicatorRuntimeHub(
                [
                    IndicatorBinding(id="h", plugin_name="session_high"),
                    IndicatorBinding(
                        id="amp",
                        plugin_name="session_amplitude",
                        input_bindings={"session_high": "h.value"},
                    ),
                ],
                plugin_lookup=_lookup_with_test_plugins,
            )

        # Unknown output field
        with self.assertRaisesRegex(ValueError, "unknown output"):
            IndicatorRuntimeHub(
                [
                    IndicatorBinding(id="h", plugin_name="session_high"),
                    IndicatorBinding(
                        id="c1",
                        plugin_name="_test_cycle",
                        input_bindings={"in_val": "h.does_not_exist"},
                    ),
                ],
                plugin_lookup=_lookup_with_test_plugins,
            )

        # Duplicate binding alias
        with self.assertRaisesRegex(ValueError, "Duplicate indicator binding id"):
            IndicatorRuntimeHub(
                [
                    IndicatorBinding(id="dup", plugin_name="session_high"),
                    IndicatorBinding(id="dup", plugin_name="session_low"),
                ],
                plugin_lookup=_lookup_with_test_plugins,
            )

    def test_evaluate_dataframe_batch_with_upstream_wiring(self) -> None:
        df = pd.DataFrame(
            {
                "open": [10.0, 11.0, 12.0, 13.0, 14.0],
                "high": [10.5, 11.5, 12.5, 13.5, 14.5],
                "low": [9.5, 10.5, 11.5, 12.5, 13.5],
                "close": [10.0, 11.0, 12.0, 13.0, 14.0],
                "volume": [100.0, 100.0, 100.0, 100.0, 100.0],
            }
        )
        hub = IndicatorRuntimeHub(
            [
                IndicatorBinding(id="fast", plugin_name="sma", params={"period": 2}),
                IndicatorBinding(id="slow", plugin_name="sma", params={"period": 3}),
                IndicatorBinding(
                    id="spread",
                    plugin_name="_test_spread",
                    params={"scale": 2.0},
                    input_bindings={"a": "fast.value", "b": "slow.value"},
                ),
            ],
            market_tz=NY_TZ,
            plugin_lookup=_lookup_with_test_plugins,
        )
        out = hub.evaluate_dataframe_batch(df)
        self.assertEqual(list(out.columns), ["fast.value", "slow.value", "spread.diff"])
        self.assertAlmostEqual(float(out.iloc[-1]["fast.value"]), 13.5)
        self.assertAlmostEqual(float(out.iloc[-1]["slow.value"]), 13.0)
        self.assertAlmostEqual(float(out.iloc[-1]["spread.diff"]), 1.0)


class TestIndicatorValidator(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_indicator_plugin("_temp_double_close_test")

    def test_validate_indicator_source_diagnostics(self) -> None:
        # Syntax error carries line number
        bad_syntax = validate_indicator_source("def broken(:\n    pass\n")
        self.assertFalse(bad_syntax.ok)
        self.assertEqual(bad_syntax.diagnostics[0].line, 1)

        # Forbidden import caught
        bad_import = validate_indicator_source("import subprocess\n")
        self.assertFalse(bad_import.ok)
        self.assertEqual(bad_import.diagnostics[0].line, 1)
        self.assertIn("subprocess", bad_import.diagnostics[0].message)

        # Missing registration
        empty_src = validate_indicator_source("x = 1\n")
        self.assertFalse(empty_src.ok)
        self.assertIn("No indicator plugins", empty_src.diagnostics[0].message)

        # Valid plugin passes without mutating live registry
        before_names = {p.name for p in list_indicator_plugins()}
        ok_report = validate_indicator_source(VALID_PLUGIN_SOURCE)
        after_names = {p.name for p in list_indicator_plugins()}
        self.assertTrue(ok_report.ok, ok_report.diagnostics)
        self.assertEqual(ok_report.plugin_names, ("_temp_double_close_test",))
        self.assertEqual(before_names, after_names)

        # Invalid Params default (required field with no default)
        bad_params_src = VALID_PLUGIN_SOURCE.replace("default=2.0, ", "")
        bad_params_report = validate_indicator_source(bad_params_src)
        self.assertFalse(bad_params_report.ok)
        self.assertIn("params_model", bad_params_report.diagnostics[0].message)

    def test_save_and_reload_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "double_close.py"
            # Invalid source does not create file
            bad_report = save_and_reload_indicator_module("def nope(:", target)
            self.assertFalse(bad_report.ok)
            self.assertFalse(target.exists())

            # Valid source writes file and registers plugin
            good_report = save_and_reload_indicator_module(VALID_PLUGIN_SOURCE, target)
            self.assertTrue(good_report.ok, good_report.diagnostics)
            self.assertTrue(target.exists())
            self.assertEqual(
                get_indicator_plugin("_temp_double_close_test").name,
                "_temp_double_close_test",
            )


if __name__ == "__main__":
    unittest.main()
