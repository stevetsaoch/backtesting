"""Single-symbol summary loader with warm-up lookback and daily session rollup."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
from loguru import logger

from gui.models import (
    SUMMARY_SESSIONS,
    SummaryMonthMeta,
    SummarySession,
    SummaryTimeframe,
)
from gui.summary.discovery import (
    discover_summary_months,
    read_month_with_sidecar,
    select_month_range,
)
from gui.summary.registry import SymbolSummaryLoadResult
from gui.summary_indicators import (
    IndicatorRequest,
    compute_indicator_series,
    max_warmup_bars,
)
from market_data.summary.timeframes import get_timeframe_spec
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
)


def _estimate_warmup_months(
    warmup_bars: int,
    timeframe: SummaryTimeframe,
) -> int:
    """Conservatively estimate prior calendar months needed to satisfy ``warmup_bars``."""
    if warmup_bars <= 0:
        return 0
    spec = get_timeframe_spec(timeframe)
    bars_per_month = spec.approx_rth_bars_per_month
    conservative_bpm = (
        bars_per_month
        if bars_per_month <= 4
        else max(1, int(bars_per_month * 0.86))
    )
    return math.ceil(warmup_bars / conservative_bpm) + 1


def _select_contiguous_warmup_months(
    all_metas: Sequence[SummaryMonthMeta],
    first_display: SummaryMonthMeta,
    max_months: int,
) -> list[SummaryMonthMeta]:
    """Return up to ``max_months`` strictly contiguous calendar months before ``first_display``.

    Stops immediately when an immediately preceding calendar month is missing on disk
    so distant historical months (e.g., 2016 data when viewing 2024) never contaminate
    rolling indicator calculations.
    """
    if max_months <= 0:
        return []
    by_ym: dict[tuple[int, int], SummaryMonthMeta] = {
        (m.year, m.month): m for m in all_metas
    }
    year, month = first_display.year, first_display.month
    collected: list[SummaryMonthMeta] = []
    for _ in range(max_months):
        month -= 1
        if month == 0:
            month = 12
            year -= 1
        found = by_ym.get((year, month))
        if found is None:
            break
        collected.append(found)
    collected.reverse()
    return collected


def combine_daily_sessions_df(
    df: pd.DataFrame,
    extra_columns: Sequence[str] = (),
) -> pd.DataFrame:
    """Roll up multiple ``1Day`` session rows per ``date`` into one combined daily bar."""
    if df.empty:
        return df.copy()

    ts_col = "started_at_local" if "started_at_local" in df.columns else "started_at_et"
    end_col = "ended_at_local" if "ended_at_local" in df.columns else "ended_at_et"
    ordered = df.sort_values(["date", ts_col], kind="mergesort")
    grouped = ordered.groupby("date", sort=True, as_index=False)

    records: list[dict[str, object]] = []
    for day_val, grp in grouped:
        vol_sum = float(grp["volume"].to_numpy(dtype=float).sum())
        dv_sum = float(grp["dollar_volume"].to_numpy(dtype=float).sum())
        if vol_sum > 0.0:
            vwap_val: float | None = dv_sum / vol_sum
        else:
            valid_vwaps = pd.Series(
                pd.to_numeric(grp["vwap"], errors="coerce"), dtype="float64"
            ).dropna()
            vwap_val = float(valid_vwaps.iloc[-1]) if not valid_vwaps.empty else None

        ordered_sessions = list(dict.fromkeys(str(s) for s in grp["session"]))
        rec: dict[str, object] = {
            "symbol": str(grp["symbol"].iloc[0]),
            "date": day_val,
            ts_col: grp[ts_col].iloc[0],
            end_col: grp[end_col].iloc[-1],
            "started_at_utc": grp["started_at_utc"].iloc[0],
            "ended_at_utc": grp["ended_at_utc"].iloc[-1],
            "session": "+".join(ordered_sessions),
            "open": float(grp["open"].iloc[0]),
            "high": float(grp["high"].to_numpy(dtype=float).max()),
            "low": float(grp["low"].to_numpy(dtype=float).min()),
            "close": float(grp["close"].iloc[-1]),
            "volume": vol_sum,
            "vwap": vwap_val,
            "dollar_volume": dv_sum,
            "trade_count": int(grp["trade_count"].to_numpy(dtype=np.int64).sum()),
            "bar_count": int(grp["bar_count"].to_numpy(dtype=np.int64).sum()),
            "_month_key": str(grp["_month_key"].iloc[0]),
        }
        for col in extra_columns:
            if col in grp.columns:
                vals = pd.Series(
                    pd.to_numeric(grp[col], errors="coerce"), dtype="float64"
                ).dropna()
                rec[col] = float(vals.iloc[-1]) if not vals.empty else float("nan")
        records.append(rec)

    out = pd.DataFrame(records)
    out["timestamp"] = pd.to_datetime(out["date"])
    return out


def load_symbol_summary(
    summary_dir: Path | str,
    symbol: str,
    timeframe: SummaryTimeframe,
    start_month: str | None,
    end_month: str | None,
    sessions: Sequence[SummarySession],
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
    combine_daily: bool = True,
    indicator_requests: Sequence[IndicatorRequest] = (),
) -> SymbolSummaryLoadResult:
    """Load one symbol across a month range with automatic indicator warm-up lookback.

    Uses PyArrow predicate pushdown on ``symbol`` and ``session`` so reading even
    10+ warm-up months from 10,000-symbol Parquets stays fast.
    """
    tz_name = normalize_market_timezone(timezone)
    clean_symbol = symbol.strip().upper()
    active_sessions = [s for s in sessions if s in SUMMARY_SESSIONS]
    if not clean_symbol or not active_sessions:
        return SymbolSummaryLoadResult(
            symbol=clean_symbol,
            timeframe=timeframe,
            display_df=pd.DataFrame(),
            overlays=[],
            sub_indicators=[],
            extra_columns=(),
            loaded_months=(),
            warmup_months=(),
            combined_daily=False,
            timezone=tz_name,
        )

    root = Path(summary_dir)
    all_metas = discover_summary_months(root, timeframe=timeframe, timezone=tz_name)
    display_metas = select_month_range(all_metas, start_month, end_month)
    if not display_metas:
        return SymbolSummaryLoadResult(
            symbol=clean_symbol,
            timeframe=timeframe,
            display_df=pd.DataFrame(),
            overlays=[],
            sub_indicators=[],
            extra_columns=(),
            loaded_months=(),
            warmup_months=(),
            combined_daily=False,
            timezone=tz_name,
        )

    # Determine strictly contiguous prior calendar months for rolling indicator warm-up
    needed_bars = max_warmup_bars(indicator_requests)
    n_warmup_months = _estimate_warmup_months(needed_bars, timeframe)
    warmup_metas = _select_contiguous_warmup_months(
        all_metas, display_metas[0], n_warmup_months
    )

    read_metas = [*warmup_metas, *display_metas]
    display_month_keys = {m.month_key for m in display_metas}

    frames: list[pd.DataFrame] = []
    extra_cols_set: set[str] = set()
    for meta in read_metas:
        try:
            part_df, part_extras = read_month_with_sidecar(
                root,
                meta,
                columns=None,
                filters=[
                    ("symbol", "=", clean_symbol),
                    ("session", "in", active_sessions),
                ],
            )
        except (OSError, pa.ArrowException) as exc:
            logger.warning("Symbol read skipped {}: {}", meta.file_path, exc)
            continue
        if part_df.empty:
            continue
        part_df["_month_key"] = meta.month_key
        frames.append(part_df)
        extra_cols_set.update(part_extras)

    if not frames:
        return SymbolSummaryLoadResult(
            symbol=clean_symbol,
            timeframe=timeframe,
            display_df=pd.DataFrame(),
            overlays=[],
            sub_indicators=[],
            extra_columns=tuple(sorted(extra_cols_set)),
            loaded_months=tuple(m.month_key for m in display_metas),
            warmup_months=tuple(m.month_key for m in warmup_metas),
            combined_daily=False,
            timezone=tz_name,
        )

    extra_columns = tuple(sorted(extra_cols_set))
    full_df = pd.concat(frames, ignore_index=True)
    ts_col = "started_at_local" if "started_at_local" in full_df.columns else "started_at_et"
    sort_col = "started_at_utc" if "started_at_utc" in full_df.columns else ts_col
    full_df = full_df.sort_values([sort_col, "date"], kind="mergesort").reset_index(
        drop=True
    )

    spec = get_timeframe_spec(timeframe)
    is_daily_plus = spec.kind in ("daily", "weekly", "monthly")
    should_combine = is_daily_plus and combine_daily and len(active_sessions) > 1
    if should_combine:
        full_df = combine_daily_sessions_df(full_df, extra_columns=extra_columns)
    elif is_daily_plus and len(active_sessions) == 1:
        full_df["timestamp"] = pd.to_datetime(full_df["date"])
    else:
        full_df["timestamp"] = pd.to_datetime(full_df[ts_col])

    display_mask = full_df["_month_key"].isin(list(display_month_keys))
    display_df = full_df.loc[display_mask].drop(columns=["_month_key"]).reset_index(
        drop=True
    )
    display_timestamps: list[datetime] = []
    for raw_ts in display_df["timestamp"]:
        dt = pd.Timestamp(raw_ts).to_pydatetime()
        if isinstance(dt, datetime):
            display_timestamps.append(dt)

    overlays, sub_indicators = compute_indicator_series(
        full_df=full_df,
        display_timestamps=display_timestamps,
        requests=indicator_requests,
    )

    return SymbolSummaryLoadResult(
        symbol=clean_symbol,
        timeframe=timeframe,
        display_df=display_df,
        overlays=overlays,
        sub_indicators=sub_indicators,
        extra_columns=extra_columns,
        loaded_months=tuple(m.month_key for m in display_metas),
        warmup_months=tuple(m.month_key for m in warmup_metas),
        combined_daily=should_combine,
        timezone=tz_name,
    )
