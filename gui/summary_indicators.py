"""Pluggable indicator registry for the /summary Symbol Inspector.

Indicators compute on a chronological bar DataFrame (which may include prepended
warm-up bars from earlier months) and emit typed ``IndicatorSeries`` objects for
either the main price pane (``pane="main"``) or a secondary pane (``pane="sub"``).
New indicators can be registered via ``register_summary_indicator(...)`` without
changing chart rendering or page wiring.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

import numpy as np
import pandas as pd

import indicator.builtins  # noqa: F401 - ensures built-in plugins are registered
from gui.models import IndicatorSeries
from indicator.runtime import IndicatorBinding, IndicatorRuntimeHub

SMA_COLORS: tuple[str, ...] = (
    "#5dade2",
    "#ab47bc",
    "#ffd54f",
    "#4dd0e1",
    "#81c784",
    "#ffb74d",
)
EMA_COLORS: tuple[str, ...] = (
    "#ff7043",
    "#ec407a",
    "#66bb6a",
    "#9575cd",
    "#29b6f6",
    "#d4e157",
)


@dataclass(frozen=True)
class IndicatorRequest:
    """User-selected indicator plugin name plus parameter dictionary."""

    name: str
    params: dict[str, Any] = field(default_factory=dict)


class SummaryIndicatorPlugin(Protocol):
    """Protocol implemented by all on-the-fly summary indicators."""

    @property
    def name(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def pane(self) -> Literal["main", "sub"]: ...

    @property
    def default_color(self) -> str: ...

    @property
    def unit(self) -> str: ...

    def warmup_bars(self, params: dict[str, Any]) -> int: ...

    def compute(
        self,
        df: pd.DataFrame,
        params: dict[str, Any],
    ) -> list[IndicatorSeries]: ...


def parse_periods(
    raw: str | Sequence[int] | None,
    *,
    max_period: int = 500,
    max_count: int = 6,
) -> list[int]:
    """Parse a comma-separated string or sequence of positive integer periods."""
    if raw is None:
        return []
    tokens: list[str]
    if isinstance(raw, str):
        tokens = [tok.strip() for tok in raw.replace(";", ",").split(",") if tok.strip()]
    else:
        tokens = [str(item).strip() for item in raw if str(item).strip()]

    seen: set[int] = set()
    periods: list[int] = []
    for tok in tokens:
        try:
            val = int(tok)
        except ValueError:
            continue
        if val < 2 or val > max_period or val in seen:
            continue
        seen.add(val)
        periods.append(val)
        if len(periods) >= max_count:
            break
    return periods


def _to_py_datetimes(values: Sequence[object]) -> list[datetime]:
    out: list[datetime] = []
    for raw in values:
        dt = pd.Timestamp(str(raw)).to_pydatetime()
        if isinstance(dt, datetime):
            out.append(dt)
    return out


def _series_timestamps(df: pd.DataFrame) -> list[datetime]:
    if "timestamp" in df.columns:
        ts_col = "timestamp"
    elif "started_at_local" in df.columns:
        ts_col = "started_at_local"
    else:
        ts_col = "started_at_et"
    if ts_col not in df.columns or df.empty:
        return []
    return _to_py_datetimes(df[ts_col].tolist())


def _numeric_series(df: pd.DataFrame, col: str) -> pd.Series:
    return pd.Series(pd.to_numeric(df[col], errors="coerce"), index=df.index, dtype="float64")


def _build_series_from_values(
    *,
    name: str,
    label: str,
    pane: Literal["main", "sub"],
    timestamps: list[datetime],
    values: pd.Series,
    color: str,
    unit: str = "",
) -> IndicatorSeries:
    arr = values.to_numpy(dtype=float)
    out_ts: list[datetime] = []
    out_vals: list[float] = []
    for ts, v in zip(timestamps, arr):
        if np.isfinite(v):
            out_ts.append(ts)
            out_vals.append(float(v))
    return IndicatorSeries(
        name=name,
        label=label,
        pane=pane,
        timestamps=out_ts,
        values=out_vals,
        color=color,
        unit=unit,
    )


class VwapIndicatorPlugin:
    """Plots the pre-aggregated bar VWAP column as a main-pane overlay."""

    name: str = "vwap"
    label: str = "VWAP"
    pane: Literal["main", "sub"] = "main"
    default_color: str = "#f5b041"
    unit: str = "$"

    def warmup_bars(self, params: dict[str, Any]) -> int:
        _ = params
        return 0

    def compute(
        self,
        df: pd.DataFrame,
        params: dict[str, Any],
    ) -> list[IndicatorSeries]:
        _ = params
        if df.empty:
            return []
        timestamps = _series_timestamps(df)
        if "vwap" in df.columns:
            vwap_series = _numeric_series(df, "vwap")
        elif {"high", "low", "close", "volume"}.issubset(df.columns):
            hub = IndicatorRuntimeHub(
                [IndicatorBinding(id="vwap", plugin_name="vwap")]
            )
            vwap_series = _numeric_series(hub.evaluate_dataframe_batch(df), "vwap.value")
        else:
            return []
        series = _build_series_from_values(
            name="vwap",
            label="VWAP",
            pane="main",
            timestamps=timestamps,
            values=vwap_series,
            color=self.default_color,
            unit=self.unit,
        )
        return [series] if series.values else []


class SmaIndicatorPlugin:
    """Simple Moving Average overlay on ``close`` for one or more periods."""

    name: str = "sma"
    label: str = "SMA"
    pane: Literal["main", "sub"] = "main"
    default_color: str = SMA_COLORS[0]
    unit: str = "$"

    def warmup_bars(self, params: dict[str, Any]) -> int:
        periods = parse_periods(params.get("periods"))
        return max(periods) if periods else 0

    def compute(
        self,
        df: pd.DataFrame,
        params: dict[str, Any],
    ) -> list[IndicatorSeries]:
        if df.empty or "close" not in df.columns:
            return []
        periods = parse_periods(params.get("periods"))
        if not periods:
            return []
        close = _numeric_series(df, "close")
        eval_df = pd.DataFrame({"close": close}, index=df.index)
        hub = IndicatorRuntimeHub(
            [
                IndicatorBinding(
                    id=f"sma_{period}",
                    plugin_name="sma",
                    params={"period": period},
                )
                for period in periods
            ]
        )
        batch = hub.evaluate_dataframe_batch(eval_df)
        timestamps = _series_timestamps(df)
        out: list[IndicatorSeries] = []
        for idx, period in enumerate(periods):
            sma = _numeric_series(batch, f"sma_{period}.value")
            color = SMA_COLORS[idx % len(SMA_COLORS)]
            series = _build_series_from_values(
                name=f"sma_{period}",
                label=f"SMA {period}",
                pane="main",
                timestamps=timestamps,
                values=sma,
                color=color,
                unit=self.unit,
            )
            if series.values:
                out.append(series)
        return out


class EmaIndicatorPlugin:
    """Exponential Moving Average overlay on ``close`` for one or more periods."""

    name: str = "ema"
    label: str = "EMA"
    pane: Literal["main", "sub"] = "main"
    default_color: str = EMA_COLORS[0]
    unit: str = "$"

    def warmup_bars(self, params: dict[str, Any]) -> int:
        periods = parse_periods(params.get("periods"))
        if not periods:
            return 0
        # 3x span keeps initial EMA convergence drift negligible
        return max(periods) * 3

    def compute(
        self,
        df: pd.DataFrame,
        params: dict[str, Any],
    ) -> list[IndicatorSeries]:
        if df.empty or "close" not in df.columns:
            return []
        periods = parse_periods(params.get("periods"))
        if not periods:
            return []
        close = _numeric_series(df, "close")
        eval_df = pd.DataFrame({"close": close}, index=df.index)
        hub = IndicatorRuntimeHub(
            [
                IndicatorBinding(
                    id=f"ema_{period}",
                    plugin_name="ema",
                    params={"period": period},
                )
                for period in periods
            ]
        )
        batch = hub.evaluate_dataframe_batch(eval_df)
        timestamps = _series_timestamps(df)
        out: list[IndicatorSeries] = []
        for idx, period in enumerate(periods):
            ema = _numeric_series(batch, f"ema_{period}.value")
            color = EMA_COLORS[idx % len(EMA_COLORS)]
            series = _build_series_from_values(
                name=f"ema_{period}",
                label=f"EMA {period}",
                pane="main",
                timestamps=timestamps,
                values=ema,
                color=color,
                unit=self.unit,
            )
            if series.values:
                out.append(series)
        return out


SUMMARY_INDICATOR_REGISTRY: dict[str, SummaryIndicatorPlugin] = {}


def register_summary_indicator(plugin: SummaryIndicatorPlugin) -> None:
    """Register or replace an indicator plugin in the global summary registry."""
    SUMMARY_INDICATOR_REGISTRY[plugin.name] = plugin


def get_summary_indicator(name: str) -> SummaryIndicatorPlugin | None:
    """Look up a registered indicator plugin by name."""
    return SUMMARY_INDICATOR_REGISTRY.get(name)


def list_summary_indicators(
    pane: Literal["main", "sub"] | None = None,
) -> list[SummaryIndicatorPlugin]:
    """Return all registered indicator plugins, optionally filtered by pane."""
    plugins = list(SUMMARY_INDICATOR_REGISTRY.values())
    if pane is None:
        return plugins
    return [plugin for plugin in plugins if plugin.pane == pane]


def max_warmup_bars(requests: Sequence[IndicatorRequest]) -> int:
    """Compute the maximum warm-up bars required across all requested indicators."""
    needed = 0
    for req in requests:
        plugin = get_summary_indicator(req.name)
        if plugin is None:
            continue
        needed = max(needed, max(0, plugin.warmup_bars(req.params)))
    return needed


def _trim_indicator_series(
    series: IndicatorSeries,
    allowed_timestamps: set[datetime],
) -> IndicatorSeries:
    if not series.timestamps:
        return series
    trimmed_ts: list[datetime] = []
    trimmed_vals: list[float] = []
    for ts, val in zip(series.timestamps, series.values):
        if ts in allowed_timestamps:
            trimmed_ts.append(ts)
            trimmed_vals.append(val)
    return IndicatorSeries(
        name=series.name,
        label=series.label,
        pane=series.pane,
        timestamps=trimmed_ts,
        values=trimmed_vals,
        color=series.color,
        unit=series.unit,
    )


def compute_indicator_series(
    full_df: pd.DataFrame,
    display_timestamps: Sequence[datetime],
    requests: Sequence[IndicatorRequest],
) -> tuple[list[IndicatorSeries], list[IndicatorSeries]]:
    """Compute requested indicators on ``full_df`` and trim to ``display_timestamps``.

    Returns ``(main_overlays, sub_series)``.
    """
    if full_df.empty or not requests:
        return [], []
    allowed = set(display_timestamps)
    main_overlays: list[IndicatorSeries] = []
    sub_series: list[IndicatorSeries] = []

    for req in requests:
        plugin = get_summary_indicator(req.name)
        if plugin is None:
            continue
        min_display_points = 2 if plugin.warmup_bars(req.params) > 0 else 1
        computed = plugin.compute(full_df, req.params)
        for item in computed:
            trimmed = _trim_indicator_series(item, allowed)
            if len(trimmed.values) < min_display_points:
                continue
            if trimmed.pane == "main":
                main_overlays.append(trimmed)
            else:
                sub_series.append(trimmed)
    return main_overlays, sub_series


# Register built-in starter indicator plugins
register_summary_indicator(VwapIndicatorPlugin())
register_summary_indicator(SmaIndicatorPlugin())
register_summary_indicator(EmaIndicatorPlugin())
