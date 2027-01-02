"""Decoupled watchlist engine supporting fixed-time, periodic, and continuous cadences."""

from __future__ import annotations

import datetime
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from event.manager import EventManager
from event.schemas import EventType, WatchlistCreatedPayload
from indicator.contract import IndicatorValue
from watchlist.plugins import WatchlistFilterPlugin, get_watchlist_hook
from watchlist.schemas import WatchlistRule, WatchlistSpec


def _finite_number(value: IndicatorValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _compare_scalar(value: float, rule: WatchlistRule) -> bool:
    op = rule.operator
    if op == "between":
        assert rule.threshold is not None and rule.upper_threshold is not None
        return rule.threshold <= value <= rule.upper_threshold
    assert rule.threshold is not None
    if op == "lt":
        return value < rule.threshold
    if op == "le":
        return value <= rule.threshold
    if op == "gt":
        return value > rule.threshold
    if op == "ge":
        return value >= rule.threshold
    if op == "eq":
        return value == rule.threshold
    if op == "ne":
        return value != rule.threshold
    return False


def evaluate_watchlist_rules(
    snapshots: Mapping[str, Mapping[str, IndicatorValue]],
    rules: Sequence[WatchlistRule],
) -> tuple[str, ...]:
    """Evaluate declarative rules across ``snapshots`` strictly rejecting NaN/None/±inf."""
    survivors: list[str] = sorted(snapshots.keys())
    if not survivors or not rules:
        return tuple(survivors)

    for rule in rules:
        if not survivors:
            return ()
        finite_pairs: list[tuple[str, float]] = []
        for symbol in survivors:
            num = _finite_number(snapshots[symbol].get(rule.column))
            if num is not None:
                finite_pairs.append((symbol, num))

        if not finite_pairs:
            return ()

        if rule.operator in {"lt", "le", "gt", "ge", "eq", "ne", "between"}:
            survivors = [
                sym for sym, val in finite_pairs if _compare_scalar(val, rule)
            ]
        elif rule.operator in {"percentile_gte", "percentile_lte"}:
            assert rule.threshold is not None
            cutoff = float(
                pd.Series([val for _, val in finite_pairs], dtype="float64").quantile(
                    rule.threshold / 100.0
                )
            )
            if rule.operator == "percentile_gte":
                survivors = [sym for sym, val in finite_pairs if val >= cutoff]
            else:
                survivors = [sym for sym, val in finite_pairs if val <= cutoff]
        elif rule.operator == "top_n":
            assert rule.top_n is not None
            ranked = sorted(finite_pairs, key=lambda pair: (-pair[1], pair[0]))
            survivors = [sym for sym, _ in ranked[: rule.top_n]]

    return tuple(survivors)


class WatchlistSnapshotView:
    """Read-only view of the active watchlist symbols and their snapshot values."""

    def __init__(
        self,
        ranked_symbols: Sequence[str] = (),
        snapshot_time_utc: datetime.datetime | None = None,
        rows: Mapping[str, Mapping[str, IndicatorValue]] | None = None,
    ) -> None:
        self._ranked: tuple[str, ...] = tuple(ranked_symbols)
        self._active: frozenset[str] = frozenset(self._ranked)
        self._snapshot_time_utc = snapshot_time_utc
        self._rows: dict[str, dict[str, IndicatorValue]] = (
            {sym: dict(values) for sym, values in rows.items() if sym in self._active}
            if rows is not None
            else {}
        )

    @property
    def active_symbols(self) -> frozenset[str]:
        return self._active

    @property
    def ranked_symbols(self) -> tuple[str, ...]:
        return self._ranked

    @property
    def snapshot_time_utc(self) -> datetime.datetime | None:
        return self._snapshot_time_utc

    @property
    def rows(self) -> Mapping[str, Mapping[str, IndicatorValue]]:
        return self._rows

    def __contains__(self, symbol: object) -> bool:
        return isinstance(symbol, str) and symbol in self._active

    def __len__(self) -> int:
        return len(self._ranked)

    def get_value(self, symbol: str, key: str) -> IndicatorValue:
        row = self._rows.get(symbol)
        if row is None:
            return None
        return row.get(key)

    def get_float(self, symbol: str, key: str) -> float | None:
        return _finite_number(self.get_value(symbol, key))


class WatchlistEngine:
    """Evaluates ``WatchlistSpec`` over ``IndicatorRuntimeHub`` snapshots."""

    def __init__(
        self,
        spec: WatchlistSpec,
        *,
        market_tz: ZoneInfo | None = None,
        event_manager: EventManager | None = None,
        hook_lookup: Callable[[str], WatchlistFilterPlugin] | None = None,
    ) -> None:
        self._spec = spec
        self._market_tz = market_tz or ZoneInfo("America/New_York")
        self._event_manager = event_manager
        self._hook: WatchlistFilterPlugin | None = None
        if spec.custom_hook is not None:
            lookup = hook_lookup or get_watchlist_hook
            try:
                self._hook = lookup(spec.custom_hook)
            except KeyError as exc:
                raise ValueError(
                    f"Unknown watchlist custom_hook {spec.custom_hook!r}."
                ) from exc

        self._fired_session_date: datetime.date | None = None
        self._view = WatchlistSnapshotView()

    @property
    def spec(self) -> WatchlistSpec:
        return self._spec

    @property
    def view(self) -> WatchlistSnapshotView:
        return self._view

    def reset_session(self) -> None:
        """Reset per-session cadence tracking and active watchlist."""
        self._fired_session_date = None
        self._view = WatchlistSnapshotView()

    def _should_fire(
        self,
        timestamp_utc: datetime.datetime,
        bar_timeframe: str | None,
    ) -> bool:
        cadence = self._spec.cadence
        if cadence.mode == "continuous":
            return True
        if cadence.mode == "periodic_bar":
            return bar_timeframe is None or bar_timeframe == cadence.bar_timeframe
        # fixed_time: fire once per market-local session at or after snapshot_time_local
        aware_utc = (
            timestamp_utc.replace(tzinfo=datetime.timezone.utc)
            if timestamp_utc.tzinfo is None
            else timestamp_utc.astimezone(datetime.timezone.utc)
        )
        local_dt = aware_utc.astimezone(self._market_tz)
        assert cadence.snapshot_time_local is not None
        if self._fired_session_date == local_dt.date():
            return False
        if local_dt.time() >= cadence.snapshot_time_local:
            self._fired_session_date = local_dt.date()
            return True
        return False

    def _evaluate_snapshot(
        self,
        timestamp_utc: datetime.datetime,
        snapshots: Mapping[str, Mapping[str, IndicatorValue]],
    ) -> WatchlistSnapshotView:
        passed = evaluate_watchlist_rules(snapshots, self._spec.rules)
        if self._hook is not None and passed:
            subset = {sym: snapshots[sym] for sym in passed}
            passed = tuple(
                self._hook.filter_and_rank(
                    subset, self._spec.custom_hook_params, self._market_tz
                )
            )
        return WatchlistSnapshotView(
            ranked_symbols=passed,
            snapshot_time_utc=timestamp_utc,
            rows=snapshots,
        )

    def _emit_created(
        self,
        timestamp_utc: datetime.datetime,
        universe_size: int,
        view: WatchlistSnapshotView,
    ) -> None:
        if self._event_manager is None:
            return
        ts_naive = (
            timestamp_utc.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            if timestamp_utc.tzinfo is not None
            else timestamp_utc
        )
        conditions: dict[str, dict[str, Any]] = {
            rule.column: {
                "operator": rule.operator,
                "threshold": rule.threshold,
                "upper_threshold": rule.upper_threshold,
                "top_n": rule.top_n,
            }
            for rule in self._spec.rules
        }
        snapshot_time_local = self._spec.cadence.snapshot_time_local
        self._event_manager.emit(
            event_type=EventType.WATCHLIST_CREATED,
            timestamp_utc=ts_naive,
            bar_timestamp_utc=ts_naive,
            payload=WatchlistCreatedPayload(
                universe_size=universe_size,
                passed_count=len(view.ranked_symbols),
                snapshot_time_et=(
                    snapshot_time_local.isoformat()
                    if snapshot_time_local is not None
                    else None
                ),
                conditions=conditions,
                passed_symbols_preview=list(view.ranked_symbols[:50]),
            ),
        )

    def maybe_update(
        self,
        timestamp_utc: datetime.datetime,
        snapshots: Mapping[str, Mapping[str, IndicatorValue]],
        *,
        bar_timeframe: str | None = None,
    ) -> tuple[bool, WatchlistSnapshotView]:
        """Evaluate and update the active watchlist if the cadence triggers."""
        if not self._should_fire(timestamp_utc, bar_timeframe):
            return False, self._view
        new_view = self._evaluate_snapshot(timestamp_utc, snapshots)
        self._view = new_view
        self._emit_created(timestamp_utc, len(snapshots), new_view)
        return True, new_view

    def evaluate_batch(self, panel_df: pd.DataFrame) -> pd.Series:
        """Return a boolean Series aligned to ``panel_df.index`` for active membership.

        Expects columns ``'timestamp'``, ``'instrument_id'``, and any rule columns.
        Does not mutate live streaming state on this engine instance.
        """
        if panel_df.empty:
            return pd.Series([], index=panel_df.index, dtype=bool)
        for req_col in ("timestamp", "instrument_id"):
            if req_col not in panel_df.columns:
                raise ValueError(f"panel_df missing required column {req_col!r}.")

        active_mask: dict[object, bool] = {}
        temp_fired_date: datetime.date | None = None
        current_active: frozenset[str] = frozenset()
        cadence = self._spec.cadence
        rule_cols = [
            col for col in panel_df.columns if col not in {"timestamp", "instrument_id"}
        ]

        grouped = panel_df.groupby("timestamp", sort=True)
        for raw_ts, group in grouped:
            ts = pd.Timestamp(str(raw_ts)).to_pydatetime()
            if not isinstance(ts, datetime.datetime):
                raise ValueError(f"Invalid timestamp value {raw_ts!r} in panel_df.")
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=datetime.timezone.utc)
            local_dt = ts.astimezone(self._market_tz)

            should_eval = False
            if cadence.mode in {"continuous", "periodic_bar"}:
                should_eval = True
            else:
                assert cadence.snapshot_time_local is not None
                if temp_fired_date != local_dt.date() and (
                    local_dt.time() >= cadence.snapshot_time_local
                ):
                    temp_fired_date = local_dt.date()
                    should_eval = True

            if should_eval:
                snapshots: dict[str, dict[str, IndicatorValue]] = {}
                for _, row in group.iterrows():
                    sym = str(row["instrument_id"])
                    row_values: dict[str, IndicatorValue] = {}
                    for col in rule_cols:
                        raw_val: object = row[col]
                        if (
                            raw_val is None
                            or isinstance(
                                raw_val,
                                (float, int, bool, datetime.datetime, datetime.time),
                            )
                        ):
                            row_values[col] = raw_val
                        else:
                            row_values[col] = None
                    snapshots[sym] = row_values
                current_active = self._evaluate_snapshot(ts, snapshots).active_symbols

            for idx, row in group.iterrows():
                active_mask[idx] = str(row["instrument_id"]) in current_active

        return pd.Series(
            [active_mask[idx] for idx in panel_df.index],
            index=panel_df.index,
            dtype=bool,
        )


__all__ = [
    "WatchlistEngine",
    "WatchlistSnapshotView",
    "evaluate_watchlist_rules",
]
