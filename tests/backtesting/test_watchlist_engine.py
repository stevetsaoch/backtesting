"""Unit tests for Phase 3 WatchlistSpec, hooks, and WatchlistEngine."""

from __future__ import annotations

import datetime
import math
import unittest
from collections.abc import Mapping
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
from pydantic import ValidationError

from event.schemas import EventType, WatchlistCreatedPayload
from indicator.contract import FloatRange, IndicatorValue
from watchlist.engine import WatchlistEngine, evaluate_watchlist_rules
from watchlist.plugins import (
    WatchlistFilterPlugin,
    discover_watchlist_hooks,
    get_watchlist_hook,
    list_watchlist_hooks,
    register_watchlist_hook,
    reset_watchlist_hook_registry,
    unregister_watchlist_hook,
)
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec

NY_TZ = ZoneInfo("America/New_York")


class _ReverseRankHook:
    name: str = "_test_reverse_hook"
    description: str = "Keeps symbols matching min_count and reverses order."

    def filter_and_rank(
        self,
        snapshot: Mapping[str, Mapping[str, IndicatorValue]],
        params: Mapping[str, object],
        market_tz: ZoneInfo,
    ) -> tuple[str, ...]:
        del market_tz
        limit = int(params.get("limit", len(snapshot)))  # type: ignore[arg-type]
        return tuple(sorted(snapshot.keys(), reverse=True)[:limit])


class TestWatchlistSchemasAndHooks(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_watchlist_hook("_test_reverse_hook")

    def test_cadence_and_rule_validation(self) -> None:
        fixed = WatchlistCadenceSpec(
            mode="fixed_time", snapshot_time_local=datetime.time(9, 45)
        )
        self.assertEqual(fixed.mode, "fixed_time")
        with self.assertRaises(ValidationError):
            WatchlistCadenceSpec(mode="fixed_time")

        periodic = WatchlistCadenceSpec(mode="periodic_bar", bar_timeframe="5-MINUTE")
        self.assertEqual(periodic.bar_timeframe, "5-MINUTE")
        with self.assertRaises(ValidationError):
            WatchlistCadenceSpec(mode="periodic_bar")

        self.assertEqual(WatchlistCadenceSpec(mode="continuous").mode, "continuous")

        # Valid rules including SearchSpaceSpec
        rule = WatchlistRule(
            column="amp.value",
            operator="between",
            threshold=0.01,
            upper_threshold=0.10,
            search_space=FloatRange(low=0.005, high=0.05),
        )
        self.assertEqual(rule.column, "amp.value")

        # Invalid column / operator bounds / extra keys
        with self.assertRaises(ValidationError):
            WatchlistRule(column="no_dot", operator="gt", threshold=1.0)
        with self.assertRaises(ValidationError):
            WatchlistRule(
                column="amp.value", operator="between", threshold=5.0, upper_threshold=1.0
            )
        with self.assertRaises(ValidationError):
            WatchlistRule(column="amp.value", operator="percentile_gte", threshold=120.0)
        with self.assertRaises(ValidationError):
            WatchlistRule(column="amp.value", operator="top_n")
        with self.assertRaises(ValidationError):
            WatchlistRule(column="amp.value", operator="gt", threshold=math.nan)
        with self.assertRaises(ValidationError):
            WatchlistSpec(
                cadence=WatchlistCadenceSpec(mode="continuous"),
                unknown_key=True,  # type: ignore[call-arg]
            )

    def test_hook_registry_and_discovery(self) -> None:
        reset_watchlist_hook_registry()
        discovered = discover_watchlist_hooks()
        self.assertFalse(
            any(m.rsplit(".", 1)[-1].startswith("_") for m in discovered)
        )
        self.assertFalse(any(m.endswith(".engine") for m in discovered))

        hook = _ReverseRankHook()
        self.assertIsInstance(hook, WatchlistFilterPlugin)
        register_watchlist_hook(hook)
        self.assertEqual(get_watchlist_hook("_test_reverse_hook").name, "_test_reverse_hook")
        self.assertIn("_test_reverse_hook", [h.name for h in list_watchlist_hooks()])

        with self.assertRaises(ValueError):
            register_watchlist_hook(_ReverseRankHook())


class TestWatchlistEngine(unittest.TestCase):
    def tearDown(self) -> None:
        unregister_watchlist_hook("_test_reverse_hook")

    def test_missing_nan_and_inf_strictly_fail(self) -> None:
        snapshots: dict[str, dict[str, IndicatorValue]] = {
            "GOOD": {"atr.value": 1.5},
            "NONE": {"atr.value": None},
            "NAN": {"atr.value": math.nan},
            "POS_INF": {"atr.value": math.inf},
            "NEG_INF": {"atr.value": -math.inf},
        }
        rule_le = WatchlistRule(column="atr.value", operator="le", threshold=10.0)
        rule_ge = WatchlistRule(column="atr.value", operator="ge", threshold=0.0)
        self.assertEqual(evaluate_watchlist_rules(snapshots, [rule_le]), ("GOOD",))
        self.assertEqual(evaluate_watchlist_rules(snapshots, [rule_ge]), ("GOOD",))

    def test_percentile_and_top_n_rules(self) -> None:
        snapshots: dict[str, dict[str, IndicatorValue]] = {
            "A": {"dv.value": 100.0},
            "B": {"dv.value": 200.0},
            "C": {"dv.value": 300.0},
            "D": {"dv.value": 400.0},
            "BAD": {"dv.value": math.nan},
        }
        self.assertEqual(
            evaluate_watchlist_rules(
                snapshots,
                [WatchlistRule(column="dv.value", operator="percentile_gte", threshold=75.0)],
            ),
            ("D",),
        )
        self.assertEqual(
            evaluate_watchlist_rules(
                snapshots,
                [WatchlistRule(column="dv.value", operator="percentile_lte", threshold=25.0)],
            ),
            ("A",),
        )
        self.assertEqual(
            evaluate_watchlist_rules(
                snapshots,
                [WatchlistRule(column="dv.value", operator="top_n", top_n=2)],
            ),
            ("D", "C"),
        )

    def test_fixed_time_cadence_dst_and_event_emission(self) -> None:
        event_mgr = MagicMock()
        spec = WatchlistSpec(
            cadence=WatchlistCadenceSpec(
                mode="fixed_time", snapshot_time_local=datetime.time(9, 45)
            ),
            rules=(WatchlistRule(column="dv.value", operator="ge", threshold=50.0),),
        )
        engine = WatchlistEngine(spec, market_tz=NY_TZ, event_manager=event_mgr)

        # Winter EST (UTC-5): 14:44 UTC is 09:44 ET (too early)
        early_est = datetime.datetime(2026, 1, 5, 14, 44, tzinfo=datetime.timezone.utc)
        updated, view = engine.maybe_update(early_est, {"AAPL": {"dv.value": 100.0}})
        self.assertFalse(updated)
        self.assertEqual(len(view), 0)

        # 14:45 UTC is 09:45 ET (fires once)
        at_est = datetime.datetime(2026, 1, 5, 14, 45, tzinfo=datetime.timezone.utc)
        updated, view = engine.maybe_update(
            at_est, {"AAPL": {"dv.value": 100.0}, "LOW": {"dv.value": 10.0}}
        )
        self.assertTrue(updated)
        self.assertEqual(view.ranked_symbols, ("AAPL",))
        self.assertIn("AAPL", view)
        self.assertEqual(view.get_float("AAPL", "dv.value"), 100.0)

        # Same session later does not refire
        later_est = datetime.datetime(2026, 1, 5, 15, 0, tzinfo=datetime.timezone.utc)
        updated2, _ = engine.maybe_update(later_est, {"MSFT": {"dv.value": 500.0}})
        self.assertFalse(updated2)

        # Verify WATCHLIST_CREATED emitted with typed payload
        self.assertEqual(event_mgr.emit.call_count, 1)
        emit_kwargs: dict[str, Any] = event_mgr.emit.call_args.kwargs
        self.assertEqual(emit_kwargs["event_type"], EventType.WATCHLIST_CREATED)
        payload = emit_kwargs["payload"]
        self.assertIsInstance(payload, WatchlistCreatedPayload)
        self.assertEqual(payload.universe_size, 2)
        self.assertEqual(payload.passed_count, 1)
        self.assertEqual(payload.passed_symbols_preview, ["AAPL"])

        # Summer EDT (UTC-4): 13:45 UTC is 09:45 ET (fires on new session date)
        engine.reset_session()
        at_edt = datetime.datetime(2026, 7, 6, 13, 45, tzinfo=datetime.timezone.utc)
        updated_edt, view_edt = engine.maybe_update(
            at_edt, {"MSFT": {"dv.value": 250.0}}
        )
        self.assertTrue(updated_edt)
        self.assertEqual(view_edt.ranked_symbols, ("MSFT",))

    def test_periodic_and_continuous_dynamic_updates_with_hook(self) -> None:
        register_watchlist_hook(_ReverseRankHook())
        periodic_spec = WatchlistSpec(
            cadence=WatchlistCadenceSpec(
                mode="periodic_bar", bar_timeframe="5-MINUTE"
            ),
            rules=(WatchlistRule(column="x.value", operator="gt", threshold=0.0),),
            custom_hook="_test_reverse_hook",
            custom_hook_params={"limit": 2},
        )
        engine = WatchlistEngine(periodic_spec, market_tz=NY_TZ)
        t0 = datetime.datetime(2026, 1, 5, 14, 30, tzinfo=datetime.timezone.utc)

        # Wrong timeframe does not fire
        updated, _ = engine.maybe_update(
            t0, {"A": {"x.value": 1.0}}, bar_timeframe="1-MINUTE"
        )
        self.assertFalse(updated)

        # Matching timeframe fires and applies custom hook
        updated, view = engine.maybe_update(
            t0,
            {"A": {"x.value": 1.0}, "B": {"x.value": 2.0}, "C": {"x.value": 3.0}},
            bar_timeframe="5-MINUTE",
        )
        self.assertTrue(updated)
        self.assertEqual(view.ranked_symbols, ("C", "B"))

        # Next 5m bar dynamically drops A/B and adds D
        t1 = t0 + datetime.timedelta(minutes=5)
        updated, view = engine.maybe_update(
            t1,
            {"A": {"x.value": -1.0}, "D": {"x.value": 5.0}},
            bar_timeframe="5-MINUTE",
        )
        self.assertTrue(updated)
        self.assertEqual(view.ranked_symbols, ("D",))

        # Continuous cadence updates on every call
        cont_engine = WatchlistEngine(
            WatchlistSpec(
                cadence=WatchlistCadenceSpec(mode="continuous"),
                rules=(WatchlistRule(column="x.value", operator="gt", threshold=0.0),),
            ),
            market_tz=NY_TZ,
        )
        updated, view = cont_engine.maybe_update(t0, {"AAPL": {"x.value": 1.0}})
        self.assertTrue(updated)
        self.assertEqual(view.ranked_symbols, ("AAPL",))
        updated, view = cont_engine.maybe_update(t1, {"AAPL": {"x.value": -1.0}})
        self.assertTrue(updated)
        self.assertEqual(view.ranked_symbols, ())

    def test_evaluate_batch_fixed_time_does_not_mutate_live_state(self) -> None:
        spec = WatchlistSpec(
            cadence=WatchlistCadenceSpec(
                mode="fixed_time", snapshot_time_local=datetime.time(9, 45)
            ),
            rules=(WatchlistRule(column="s.value", operator="ge", threshold=2.0),),
        )
        engine = WatchlistEngine(spec, market_tz=NY_TZ)
        t_before = datetime.datetime(2026, 1, 5, 14, 40, tzinfo=datetime.timezone.utc)
        t_snap = datetime.datetime(2026, 1, 5, 14, 45, tzinfo=datetime.timezone.utc)
        t_after = datetime.datetime(2026, 1, 5, 14, 50, tzinfo=datetime.timezone.utc)

        panel = pd.DataFrame(
            {
                "timestamp": [t_before, t_before, t_snap, t_snap, t_after, t_after],
                "instrument_id": ["AAPL", "MSFT", "AAPL", "MSFT", "AAPL", "MSFT"],
                "s.value": [5.0, 5.0, 3.0, 1.0, 0.0, 9.0],
            }
        )
        mask = engine.evaluate_batch(panel)
        self.assertEqual(mask.tolist(), [False, False, True, False, True, False])
        self.assertEqual(len(engine.view), 0)


if __name__ == "__main__":
    unittest.main()
