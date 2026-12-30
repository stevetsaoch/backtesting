from __future__ import annotations

import concurrent.futures
import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from market_data.schemas import BarIndexRecord, MarketCalendarFields, MarketSession
from market_data.summary.protocol import (
    BAR_SUMMARY_ARROW_SCHEMA,
    MonthSummaryContext,
    SummaryJobOutput,
    empty_bar_summary_table,
)
from market_data.summary.timeframes import (
    RawTimeframe,
    SummaryTimeframe,
    get_timeframe_spec,
    normalize_summary_timeframe,
    validate_summary_assignment,
)
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    local_datetime_to_naive_utc,
    normalize_market_timezone,
)

JOB_BAR_1HOUR_ET = "1Hour"
JOB_BAR_1DAY_ET = "1Day"

_EPOCH_UTC = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_DEFAULT_SESSION_OPEN_ET = datetime.time(4, 0)
_DEFAULT_SESSION_CLOSE_ET = datetime.time(20, 0)
_REQUIRED_RAW_COLS = ("timestamp", "open", "high", "low", "close", "volume")
_OPTIONAL_RAW_COLS = ("trade_count", "vwap")

_SESSION_ORDER: tuple[str, ...] = (
    MarketSession.OVERNIGHT.value,
    MarketSession.PRE.value,
    MarketSession.RTH.value,
    MarketSession.POST.value,
)
_SESSION_TO_ID: dict[str, int] = {
    name: idx for idx, name in enumerate(_SESSION_ORDER)
}


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _naive_utc_to_epoch_us(dt: datetime.datetime) -> int:
    aware = _to_naive_utc(dt).replace(tzinfo=datetime.timezone.utc)
    delta = aware - _EPOCH_UTC
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _epoch_us_to_naive_utc(us: int) -> datetime.datetime:
    seconds, rem_us = divmod(int(us), 1_000_000)
    return (_EPOCH_UTC + datetime.timedelta(seconds=seconds, microseconds=rem_us)).replace(
        tzinfo=None
    )


def _epoch_us_to_naive_local_arrow(us_arr: np.ndarray, market_timezone: str) -> pa.Array:
    """Convert UTC int64 epoch microseconds to a timezone-naive local Arrow timestamp array."""
    tz_name = normalize_market_timezone(market_timezone)
    dt_local_naive = (
        pd.to_datetime(us_arr, unit="us", utc=True)
        .tz_convert(tz_name)
        .tz_localize(None)
    )
    return pa.array(
        dt_local_naive.to_numpy(dtype="datetime64[us]"),
        type=pa.timestamp("us"),
    )


def _month_utc_bounds(year: int, month: int) -> tuple[datetime.datetime, datetime.datetime]:
    start = datetime.datetime(year, month, 1)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1)
    else:
        end = datetime.datetime(year, month + 1, 1)
    return start, end


def local_month_bounds(
    year: int,
    month: int,
    market_timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> tuple[datetime.datetime, datetime.datetime, datetime.datetime, datetime.datetime]:
    """Return ``(started_at_local, ended_at_local, started_at_utc, ended_at_utc)`` for a local calendar month.

    Bounds cover ``[YYYY-MM-01 00:00:00 local, next-month-01 00:00:00 local)`` with DST-adjusted naive UTC.
    """
    tz_name = normalize_market_timezone(market_timezone)
    started_at_local, ended_at_local = _month_utc_bounds(year, month)
    started_at_utc = local_datetime_to_naive_utc(
        started_at_local.date(), datetime.time(0, 0), tz_name
    )
    ended_at_utc = local_datetime_to_naive_utc(
        ended_at_local.date(), datetime.time(0, 0), tz_name
    )
    return started_at_local, ended_at_local, started_at_utc, ended_at_utc


def et_month_bounds(
    year: int,
    month: int,
) -> tuple[datetime.datetime, datetime.datetime, datetime.datetime, datetime.datetime]:
    """Backwards-compatible alias for ``local_month_bounds(..., 'America/New_York')``."""
    return local_month_bounds(year, month, DEFAULT_MARKET_TIMEZONE)


def _resolve_session_open_utc(
    cal: MarketCalendarFields,
    market_timezone: str,
) -> datetime.datetime:
    if cal.session_open_utc is not None:
        return _to_naive_utc(cal.session_open_utc)
    if cal.session_open is not None:
        return local_datetime_to_naive_utc(
            cal.date, cal.session_open.time(), market_timezone
        )
    if market_timezone == DEFAULT_MARKET_TIMEZONE:
        return local_datetime_to_naive_utc(
            cal.date, _DEFAULT_SESSION_OPEN_ET, market_timezone
        )
    return _to_naive_utc(cal.open_utc)


def _resolve_session_close_utc(
    cal: MarketCalendarFields,
    market_timezone: str,
) -> datetime.datetime:
    if cal.session_close_utc is not None:
        return _to_naive_utc(cal.session_close_utc)
    if cal.session_close is not None:
        return local_datetime_to_naive_utc(
            cal.date, cal.session_close.time(), market_timezone
        )
    if market_timezone == DEFAULT_MARKET_TIMEZONE:
        return local_datetime_to_naive_utc(
            cal.date, _DEFAULT_SESSION_CLOSE_ET, market_timezone
        )
    return _to_naive_utc(cal.close_utc)


@dataclass(frozen=True)
class CalendarMonthSegments:
    """Contiguous UTC session segments covering trading dates in a market-local timezone."""

    year: int
    month: int
    window_start_utc: datetime.datetime
    window_end_utc: datetime.datetime
    window_start_us: int
    window_end_us: int
    seg_starts_us: np.ndarray  # int64
    seg_ends_us: np.ndarray  # int64
    seg_dates: tuple[datetime.date, ...]
    seg_sessions: tuple[str, ...]
    market_timezone: str = DEFAULT_MARKET_TIMEZONE


@dataclass(frozen=True)
class CalendarWeekSpec:
    """Market-local trading week grouped by ISO week and owned by ``week_end_date``'s month."""

    iso_year: int
    iso_week: int
    week_start_date: datetime.date
    week_end_date: datetime.date
    trading_dates: tuple[datetime.date, ...]


def build_calendar_month_weeks(
    year: int,
    month: int,
    calendar_days: Sequence[MarketCalendarFields],
) -> tuple[CalendarWeekSpec, ...]:
    """Group trading days into market-local ISO weeks owned by ``(year, month)``.

    Each trading week is assigned exclusively to the ``(year, month)`` of its last
    trading day (``week_end_date``), preventing lookahead on cross-month weeks.
    """
    unique_dates = sorted({c.date for c in calendar_days})
    if not unique_dates:
        return ()

    grouped: dict[tuple[int, int], list[datetime.date]] = {}
    for d in unique_dates:
        iso = d.isocalendar()
        key = (int(iso.year), int(iso.week))
        grouped.setdefault(key, []).append(d)

    weeks: list[CalendarWeekSpec] = []
    for (iso_year, iso_week), dates in sorted(grouped.items(), key=lambda kv: kv[1][0]):
        week_end = dates[-1]
        if week_end.year == year and week_end.month == month:
            weeks.append(
                CalendarWeekSpec(
                    iso_year=iso_year,
                    iso_week=iso_week,
                    week_start_date=dates[0],
                    week_end_date=week_end,
                    trading_dates=tuple(dates),
                )
            )
    return tuple(weeks)


def build_calendar_week_segments(
    year: int,
    month: int,
    calendar_days: Sequence[MarketCalendarFields],
    *,
    market_timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> tuple[CalendarMonthSegments | None, tuple[CalendarWeekSpec, ...]]:
    """Build contiguous UTC session segments for all trading weeks owned by ``(year, month)``."""
    tz_name = normalize_market_timezone(market_timezone)
    weeks = build_calendar_month_weeks(year, month, calendar_days)
    if not weeks:
        return None, ()

    week_dates = {d for w in weeks for d in w.trading_dates}
    sorted_cal = sorted(calendar_days, key=lambda c: c.date)
    week_indices = [idx for idx, c in enumerate(sorted_cal) if c.date in week_dates]
    segments = _build_segments_for_indices(
        year=year,
        month=month,
        sorted_cal=sorted_cal,
        target_indices=week_indices,
        market_timezone=tz_name,
    )
    return segments, weeks


def _build_segments_for_indices(
    *,
    year: int,
    month: int,
    sorted_cal: Sequence[MarketCalendarFields],
    target_indices: Sequence[int],
    market_timezone: str,
) -> CalendarMonthSegments | None:
    if not target_indices:
        return None

    starts: list[int] = []
    ends: list[int] = []
    dates: list[datetime.date] = []
    sessions: list[str] = []

    for idx in target_indices:
        cal = sorted_cal[idx]
        if idx > 0:
            prev_close_utc = _resolve_session_close_utc(
                sorted_cal[idx - 1], market_timezone
            )
        elif market_timezone == DEFAULT_MARKET_TIMEZONE:
            prev_close_utc = local_datetime_to_naive_utc(
                cal.date - datetime.timedelta(days=1),
                _DEFAULT_SESSION_CLOSE_ET,
                market_timezone,
            )
        else:
            prev_close_utc = local_datetime_to_naive_utc(
                cal.date, datetime.time(0, 0), market_timezone
            )

        sess_open_utc = _resolve_session_open_utc(cal, market_timezone)
        rth_open_utc = _to_naive_utc(cal.open_utc)
        rth_close_utc = _to_naive_utc(cal.close_utc)
        sess_close_utc = _resolve_session_close_utc(cal, market_timezone)

        # Clamp any unusual boundary inversions so segments stay monotonically ordered.
        if sess_open_utc < prev_close_utc:
            sess_open_utc = prev_close_utc
        if rth_open_utc < sess_open_utc:
            rth_open_utc = sess_open_utc
        if rth_close_utc < rth_open_utc:
            rth_close_utc = rth_open_utc
        if sess_close_utc < rth_close_utc:
            sess_close_utc = rth_close_utc

        raw_segments: tuple[tuple[str, datetime.datetime, datetime.datetime], ...] = (
            (MarketSession.OVERNIGHT.value, prev_close_utc, sess_open_utc),
            (MarketSession.PRE.value, sess_open_utc, rth_open_utc),
            (MarketSession.RTH.value, rth_open_utc, rth_close_utc),
            (MarketSession.POST.value, rth_close_utc, sess_close_utc),
        )
        for sess_name, s_dt, e_dt in raw_segments:
            s_us = _naive_utc_to_epoch_us(s_dt)
            e_us = _naive_utc_to_epoch_us(e_dt)
            if e_us <= s_us:
                continue
            starts.append(s_us)
            ends.append(e_us)
            dates.append(cal.date)
            sessions.append(sess_name)

    if not starts:
        return None

    starts_arr = np.asarray(starts, dtype=np.int64)
    ends_arr = np.asarray(ends, dtype=np.int64)
    win_start_us = int(starts_arr[0])
    win_end_us = int(ends_arr[-1])
    return CalendarMonthSegments(
        year=year,
        month=month,
        window_start_utc=_epoch_us_to_naive_utc(win_start_us),
        window_end_utc=_epoch_us_to_naive_utc(win_end_us),
        window_start_us=win_start_us,
        window_end_us=win_end_us,
        seg_starts_us=starts_arr,
        seg_ends_us=ends_arr,
        seg_dates=tuple(dates),
        seg_sessions=tuple(sessions),
        market_timezone=market_timezone,
    )


def build_calendar_month_segments(
    year: int,
    month: int,
    calendar_days: Sequence[MarketCalendarFields],
    *,
    market_timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> CalendarMonthSegments | None:
    """Build gapless UTC session segments for every trading day in ``(year, month)``.

    Each trading day ``d_i`` owns up to four contiguous segments in UTC:
    - ``overnight``: ``[prev_session_close_utc(d_{i-1}), session_open_utc(d_i))``
    - ``pre``:       ``[session_open_utc(d_i), open_utc(d_i))``
    - ``rth``:       ``[open_utc(d_i), close_utc(d_i))``
    - ``post``:      ``[close_utc(d_i), session_close_utc(d_i))``

    Returns ``None`` if ``calendar_days`` contains no trading days in ``(year, month)``.
    """
    tz_name = normalize_market_timezone(market_timezone)
    sorted_cal = sorted(calendar_days, key=lambda c: c.date)
    month_indices = [
        idx
        for idx, c in enumerate(sorted_cal)
        if c.date.year == year and c.date.month == month
    ]
    return _build_segments_for_indices(
        year=year,
        month=month,
        sorted_cal=sorted_cal,
        target_indices=month_indices,
        market_timezone=tz_name,
    )


def _timestamps_to_epoch_us(series: pd.Series) -> np.ndarray:
    """Convert a pandas timestamp series (naive UTC or tz-aware) to int64 UTC microseconds."""
    if isinstance(series.dtype, pd.DatetimeTZDtype):
        ts_utc = series.dt.tz_convert("UTC").dt.tz_localize(None)
    else:
        ts_utc = pd.to_datetime(series, utc=False)
    arr = ts_utc.to_numpy(dtype="datetime64[us]")
    return arr.view("int64")


def _build_arrow_table_from_groups(
    *,
    symbol: str,
    dates_list: Sequence[datetime.date],
    sessions_list: Sequence[str],
    bucket_starts_us: np.ndarray,
    bucket_ends_us: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    dollar_volumes: np.ndarray,
    trade_counts: np.ndarray,
    bar_counts: np.ndarray,
    market_timezone: str,
) -> pa.Table:
    n = len(dates_list)
    if n == 0:
        return empty_bar_summary_table()

    vwaps = np.full(n, np.nan, dtype=np.float64)
    positive_vol = volumes > 0.0
    vwaps[positive_vol] = dollar_volumes[positive_vol] / volumes[positive_vol]

    started_at_local = _epoch_us_to_naive_local_arrow(bucket_starts_us, market_timezone)
    ended_at_local = _epoch_us_to_naive_local_arrow(bucket_ends_us, market_timezone)
    started_at_utc = pa.array(bucket_starts_us, type=pa.timestamp("us"))
    ended_at_utc = pa.array(bucket_ends_us, type=pa.timestamp("us"))

    vwap_arr = pa.array(vwaps, type=pa.float64(), from_pandas=True)

    return pa.Table.from_arrays(
        [
            pa.array([symbol] * n, type=pa.string()),
            pa.array(dates_list, type=pa.date32()),
            started_at_local,
            ended_at_local,
            started_at_utc,
            ended_at_utc,
            pa.array(sessions_list, type=pa.string()),
            pa.array(opens, type=pa.float64()),
            pa.array(highs, type=pa.float64()),
            pa.array(lows, type=pa.float64()),
            pa.array(closes, type=pa.float64()),
            pa.array(volumes, type=pa.float64()),
            vwap_arr,
            pa.array(dollar_volumes, type=pa.float64()),
            pa.array(trade_counts, type=pa.int64()),
            pa.array(bar_counts, type=pa.int32()),
        ],
        schema=BAR_SUMMARY_ARROW_SCHEMA,
    )


def _aggregate_sorted_groups(
    *,
    symbol: str,
    group_keys: tuple[np.ndarray, ...],
    dates_by_row: Sequence[datetime.date],
    sessions_by_row: Sequence[str],
    bucket_start_us: np.ndarray,
    bucket_end_us: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    bar_dv: np.ndarray,
    trade_counts: np.ndarray,
    market_timezone: str,
) -> pa.Table:
    """Aggregate arrays already sorted chronologically by ``ts_us`` using numpy reduceat."""
    order = np.lexsort(group_keys[::-1])
    g_start = bucket_start_us[order]
    g_end = bucket_end_us[order]
    g_open = opens[order]
    g_high = highs[order]
    g_low = lows[order]
    g_close = closes[order]
    g_vol = volumes[order]
    g_dv = bar_dv[order]
    g_tc = trade_counts[order]

    n = len(order)
    if n == 0:
        return empty_bar_summary_table()

    changed = np.zeros(n, dtype=bool)
    changed[0] = True
    for k in group_keys:
        gk = k[order]
        changed[1:] |= gk[1:] != gk[:-1]

    starts = np.flatnonzero(changed)
    ends = np.empty_like(starts)
    ends[:-1] = starts[1:]
    ends[-1] = n

    first_orig_idx = order[starts]
    agg_start = g_start[starts]
    agg_end = g_end[starts]
    agg_open = g_open[starts]
    agg_close = g_close[ends - 1]
    agg_high = np.maximum.reduceat(g_high, starts)
    agg_low = np.minimum.reduceat(g_low, starts)
    agg_vol = np.add.reduceat(g_vol, starts)
    agg_dv = np.add.reduceat(g_dv, starts)
    agg_tc = np.rint(np.add.reduceat(g_tc, starts)).astype(np.int64)
    agg_cnt = (ends - starts).astype(np.int32)

    dates_list = [dates_by_row[int(i)] for i in first_orig_idx]
    sessions_list = [sessions_by_row[int(i)] for i in first_orig_idx]

    return _build_arrow_table_from_groups(
        symbol=symbol,
        dates_list=dates_list,
        sessions_list=sessions_list,
        bucket_starts_us=agg_start,
        bucket_ends_us=agg_end,
        opens=agg_open,
        highs=agg_high,
        lows=agg_low,
        closes=agg_close,
        volumes=agg_vol,
        dollar_volumes=agg_dv,
        trade_counts=agg_tc,
        bar_counts=agg_cnt,
        market_timezone=market_timezone,
    )


def _extract_segment_arrays(
    df: pd.DataFrame,
    *,
    symbol: str,
    segments: CalendarMonthSegments,
) -> (
    tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]
    | None
):
    if df.empty:
        return None

    missing = [c for c in _REQUIRED_RAW_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns for {symbol}: {missing}")

    ts_col = df["timestamp"]
    if not isinstance(ts_col, pd.Series):
        raise TypeError(f"Expected Series for 'timestamp' column of {symbol}")
    ts_us = _timestamps_to_epoch_us(ts_col)
    in_window = (ts_us >= segments.window_start_us) & (ts_us < segments.window_end_us)
    if not np.any(in_window):
        return None

    ts_us = ts_us[in_window]
    opens = df["open"].to_numpy(dtype=np.float64)[in_window]
    highs = df["high"].to_numpy(dtype=np.float64)[in_window]
    lows = df["low"].to_numpy(dtype=np.float64)[in_window]
    closes = df["close"].to_numpy(dtype=np.float64)[in_window]
    volumes = np.nan_to_num(
        df["volume"].to_numpy(dtype=np.float64)[in_window], nan=0.0
    )

    if "trade_count" in df.columns:
        trade_counts = np.nan_to_num(
            df["trade_count"].to_numpy(dtype=np.float64)[in_window], nan=0.0
        )
    else:
        trade_counts = np.zeros(len(ts_us), dtype=np.float64)

    if "vwap" in df.columns:
        raw_vwap = df["vwap"].to_numpy(dtype=np.float64)[in_window]
        effective_price = np.where(
            np.isfinite(raw_vwap) & (raw_vwap > 0.0), raw_vwap, closes
        )
    else:
        effective_price = closes

    seg_idx = np.searchsorted(segments.seg_starts_us, ts_us, side="right") - 1
    valid_seg = (seg_idx >= 0) & (seg_idx < len(segments.seg_starts_us))
    if np.any(valid_seg):
        valid_seg[valid_seg] &= ts_us[valid_seg] < segments.seg_ends_us[seg_idx[valid_seg]]

    if not np.any(valid_seg):
        return None

    ts_us = ts_us[valid_seg]
    seg_idx = seg_idx[valid_seg]
    opens = opens[valid_seg]
    highs = highs[valid_seg]
    lows = lows[valid_seg]
    closes = closes[valid_seg]
    volumes = volumes[valid_seg]
    trade_counts = trade_counts[valid_seg]
    bar_dv = volumes * effective_price[valid_seg]

    if len(ts_us) > 1 and np.any(ts_us[1:] < ts_us[:-1]):
        time_order = np.argsort(ts_us, kind="mergesort")
        ts_us = ts_us[time_order]
        seg_idx = seg_idx[time_order]
        opens = opens[time_order]
        highs = highs[time_order]
        lows = lows[time_order]
        closes = closes[time_order]
        volumes = volumes[time_order]
        trade_counts = trade_counts[time_order]
        bar_dv = bar_dv[time_order]

    return (
        ts_us,
        seg_idx,
        opens,
        highs,
        lows,
        closes,
        volumes,
        trade_counts,
        bar_dv,
    )


def _aggregate_weekly_bars(
    df: pd.DataFrame,
    *,
    symbol: str,
    week_segments: CalendarMonthSegments,
    weeks: Sequence[CalendarWeekSpec],
    market_timezone: str,
) -> pa.Table:
    if not weeks:
        return empty_bar_summary_table()
    extracted = _extract_segment_arrays(df, symbol=symbol, segments=week_segments)
    if extracted is None:
        return empty_bar_summary_table()

    (
        _ts_us,
        seg_idx,
        opens,
        highs,
        lows,
        closes,
        volumes,
        trade_counts,
        bar_dv,
    ) = extracted

    date_to_week_id: dict[datetime.date, int] = {
        d: wid for wid, w in enumerate(weeks) for d in w.trading_dates
    }
    seg_week_ids = np.array(
        [date_to_week_id[d] for d in week_segments.seg_dates], dtype=np.int64
    )
    seg_sess_ids = np.array(
        [_SESSION_TO_ID[s] for s in week_segments.seg_sessions], dtype=np.int64
    )

    week_sess_start: dict[tuple[int, int], int] = {}
    week_sess_end: dict[tuple[int, int], int] = {}
    for idx in range(len(week_segments.seg_starts_us)):
        key = (int(seg_week_ids[idx]), int(seg_sess_ids[idx]))
        s_us = int(week_segments.seg_starts_us[idx])
        e_us = int(week_segments.seg_ends_us[idx])
        if key not in week_sess_start:
            week_sess_start[key] = s_us
            week_sess_end[key] = e_us
        else:
            if s_us < week_sess_start[key]:
                week_sess_start[key] = s_us
            if e_us > week_sess_end[key]:
                week_sess_end[key] = e_us

    row_week_ids = seg_week_ids[seg_idx]
    row_sess_ids = seg_sess_ids[seg_idx]
    bucket_start_us = np.array(
        [
            week_sess_start[(int(w), int(s))]
            for w, s in zip(row_week_ids, row_sess_ids, strict=True)
        ],
        dtype=np.int64,
    )
    bucket_end_us = np.array(
        [
            week_sess_end[(int(w), int(s))]
            for w, s in zip(row_week_ids, row_sess_ids, strict=True)
        ],
        dtype=np.int64,
    )
    dates_by_row = [weeks[int(w)].week_end_date for w in row_week_ids]
    sessions_by_row = [_SESSION_ORDER[int(s)] for s in row_sess_ids]

    return _aggregate_sorted_groups(
        symbol=symbol,
        group_keys=(row_week_ids, row_sess_ids),
        dates_by_row=dates_by_row,
        sessions_by_row=sessions_by_row,
        bucket_start_us=bucket_start_us,
        bucket_end_us=bucket_end_us,
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        bar_dv=bar_dv,
        trade_counts=trade_counts,
        market_timezone=market_timezone,
    )


def _aggregate_monthly_bars(
    *,
    symbol: str,
    seg_idx: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    bar_dv: np.ndarray,
    trade_counts: np.ndarray,
    segments: CalendarMonthSegments,
    market_timezone: str,
) -> pa.Table:
    if len(seg_idx) == 0:
        return empty_bar_summary_table()

    month_end_date = max(segments.seg_dates)
    seg_sess_ids = np.array(
        [_SESSION_TO_ID[s] for s in segments.seg_sessions], dtype=np.int64
    )
    sess_start: dict[int, int] = {}
    sess_end: dict[int, int] = {}
    for idx in range(len(segments.seg_starts_us)):
        sid = int(seg_sess_ids[idx])
        s_us = int(segments.seg_starts_us[idx])
        e_us = int(segments.seg_ends_us[idx])
        if sid not in sess_start:
            sess_start[sid] = s_us
            sess_end[sid] = e_us
        else:
            if s_us < sess_start[sid]:
                sess_start[sid] = s_us
            if e_us > sess_end[sid]:
                sess_end[sid] = e_us

    row_sess_ids = seg_sess_ids[seg_idx]
    bucket_start_us = np.array(
        [sess_start[int(s)] for s in row_sess_ids], dtype=np.int64
    )
    bucket_end_us = np.array([sess_end[int(s)] for s in row_sess_ids], dtype=np.int64)
    dates_by_row = [month_end_date] * len(row_sess_ids)
    sessions_by_row = [_SESSION_ORDER[int(s)] for s in row_sess_ids]

    return _aggregate_sorted_groups(
        symbol=symbol,
        group_keys=(row_sess_ids,),
        dates_by_row=dates_by_row,
        sessions_by_row=sessions_by_row,
        bucket_start_us=bucket_start_us,
        bucket_end_us=bucket_end_us,
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        bar_dv=bar_dv,
        trade_counts=trade_counts,
        market_timezone=market_timezone,
    )


def aggregate_symbol_bars(
    df: pd.DataFrame,
    *,
    symbol: str,
    segments: CalendarMonthSegments | None,
    target_timeframes: Sequence[SummaryTimeframe] = ("1Hour", "1Day"),
    market_timezone: str | None = None,
    week_segments: CalendarMonthSegments | None = None,
    weeks: Sequence[CalendarWeekSpec] | None = None,
) -> dict[SummaryTimeframe, pa.Table]:
    """Aggregate one symbol's UTC raw bars into requested summary timeframes in one pass."""
    fallback_tz = (
        segments.market_timezone
        if segments is not None
        else (
            week_segments.market_timezone
            if week_segments is not None
            else DEFAULT_MARKET_TIMEZONE
        )
    )
    tz_name = normalize_market_timezone(
        market_timezone if market_timezone is not None else fallback_tz
    )
    normalized_targets: tuple[SummaryTimeframe, ...] = tuple(
        dict.fromkeys(normalize_summary_timeframe(tf) for tf in target_timeframes)
    )
    if not normalized_targets:
        return {}

    if df.empty:
        return {tf: empty_bar_summary_table() for tf in normalized_targets}

    outputs: dict[SummaryTimeframe, pa.Table] = {}

    non_weekly_targets: list[SummaryTimeframe] = [
        tf for tf in normalized_targets if get_timeframe_spec(tf).kind != "weekly"
    ]
    weekly_requested = any(
        get_timeframe_spec(tf).kind == "weekly" for tf in normalized_targets
    )

    if non_weekly_targets:
        if segments is None:
            for tf in non_weekly_targets:
                outputs[tf] = empty_bar_summary_table()
        else:
            extracted = _extract_segment_arrays(df, symbol=symbol, segments=segments)
            if extracted is None:
                for tf in non_weekly_targets:
                    outputs[tf] = empty_bar_summary_table()
            else:
                (
                    ts_us,
                    seg_idx,
                    opens,
                    highs,
                    lows,
                    closes,
                    volumes,
                    trade_counts,
                    bar_dv,
                ) = extracted
                seg_starts = segments.seg_starts_us[seg_idx]
                seg_ends = segments.seg_ends_us[seg_idx]
                dates_by_row = [segments.seg_dates[int(i)] for i in seg_idx]
                sessions_by_row = [segments.seg_sessions[int(i)] for i in seg_idx]

                for tf in non_weekly_targets:
                    spec = get_timeframe_spec(tf)
                    if spec.kind in ("subminute", "intraday"):
                        if spec.bucket_us is None:
                            raise ValueError(
                                f"Missing bucket_us for fixed-width timeframe {tf!r}"
                            )
                        bucket_us = spec.bucket_us
                        floor_us = (ts_us // bucket_us) * bucket_us
                        bucket_start_us = np.maximum(floor_us, seg_starts)
                        bucket_end_us = np.minimum(floor_us + bucket_us, seg_ends)
                        outputs[tf] = _aggregate_sorted_groups(
                            symbol=symbol,
                            group_keys=(seg_idx, bucket_start_us, bucket_end_us),
                            dates_by_row=dates_by_row,
                            sessions_by_row=sessions_by_row,
                            bucket_start_us=bucket_start_us,
                            bucket_end_us=bucket_end_us,
                            opens=opens,
                            highs=highs,
                            lows=lows,
                            closes=closes,
                            volumes=volumes,
                            bar_dv=bar_dv,
                            trade_counts=trade_counts,
                            market_timezone=tz_name,
                        )
                    elif spec.kind == "daily":
                        outputs[tf] = _aggregate_sorted_groups(
                            symbol=symbol,
                            group_keys=(seg_idx,),
                            dates_by_row=dates_by_row,
                            sessions_by_row=sessions_by_row,
                            bucket_start_us=seg_starts,
                            bucket_end_us=seg_ends,
                            opens=opens,
                            highs=highs,
                            lows=lows,
                            closes=closes,
                            volumes=volumes,
                            bar_dv=bar_dv,
                            trade_counts=trade_counts,
                            market_timezone=tz_name,
                        )
                    elif spec.kind == "monthly":
                        outputs[tf] = _aggregate_monthly_bars(
                            symbol=symbol,
                            seg_idx=seg_idx,
                            opens=opens,
                            highs=highs,
                            lows=lows,
                            closes=closes,
                            volumes=volumes,
                            bar_dv=bar_dv,
                            trade_counts=trade_counts,
                            segments=segments,
                            market_timezone=tz_name,
                        )

    if weekly_requested:
        eff_week_segments = week_segments if week_segments is not None else segments
        if eff_week_segments is None:
            outputs["1Week"] = empty_bar_summary_table()
        else:
            if weeks is None:
                # Derive weeks directly from segments' unique trading dates when caller did not pass CalendarWeekSpec.
                unique_dates = sorted(set(eff_week_segments.seg_dates))
                grouped_w: dict[tuple[int, int], list[datetime.date]] = {}
                for d in unique_dates:
                    iso = d.isocalendar()
                    grouped_w.setdefault((int(iso.year), int(iso.week)), []).append(d)
                eff_weeks: tuple[CalendarWeekSpec, ...] = tuple(
                    CalendarWeekSpec(
                        iso_year=iy,
                        iso_week=iw,
                        week_start_date=ds[0],
                        week_end_date=ds[-1],
                        trading_dates=tuple(ds),
                    )
                    for (iy, iw), ds in sorted(
                        grouped_w.items(), key=lambda kv: kv[1][0]
                    )
                )
            else:
                eff_weeks = tuple(weeks)
            outputs["1Week"] = _aggregate_weekly_bars(
                df,
                symbol=symbol,
                week_segments=eff_week_segments,
                weeks=eff_weeks,
                market_timezone=tz_name,
            )

    return outputs


def _read_parquet_slice(
    file_path: Path,
    *,
    min_ts_utc: datetime.datetime | None = None,
    max_ts_utc_exclusive: datetime.datetime | None = None,
) -> pd.DataFrame | None:
    if not file_path.is_file():
        logger.warning("Raw parquet file missing during summary read: {}", file_path)
        return None

    pf = pq.ParquetFile(file_path)
    available = set(pf.schema_arrow.names)
    cols = [c for c in (*_REQUIRED_RAW_COLS, *_OPTIONAL_RAW_COLS) if c in available]
    if any(c not in available for c in _REQUIRED_RAW_COLS):
        missing = [c for c in _REQUIRED_RAW_COLS if c not in available]
        raise ValueError(f"Parquet file {file_path} missing columns: {missing}")

    filters: list[tuple[str, str, object]] = []
    if min_ts_utc is not None:
        filters.append(("timestamp", ">=", pd.Timestamp(min_ts_utc)))
    if max_ts_utc_exclusive is not None:
        filters.append(("timestamp", "<", pd.Timestamp(max_ts_utc_exclusive)))

    table = pq.read_table(
        file_path,
        columns=cols,
        filters=filters if filters else None,
    )
    if table.num_rows == 0:
        return None
    return table.to_pandas()


def read_symbol_month_window(
    *,
    primary_rec: BarIndexRecord | None,
    prev_rec: BarIndexRecord | None,
    next_rec: BarIndexRecord | None,
    segments: CalendarMonthSegments,
    window_start_utc: datetime.datetime | None = None,
    window_end_utc: datetime.datetime | None = None,
) -> pd.DataFrame:
    """Read UTC raw bars for a symbol covering ``[window_start_utc, window_end_utc)``.

    Peeks into ``prev_rec`` / ``next_rec`` only when the requested UTC window crosses
    UTC month boundaries (including prior-month ``1Week`` spillover).
    """
    month_start_utc, next_month_start_utc = _month_utc_bounds(
        segments.year, segments.month
    )
    eff_start_utc = (
        window_start_utc if window_start_utc is not None else segments.window_start_utc
    )
    eff_end_utc = (
        window_end_utc if window_end_utc is not None else segments.window_end_utc
    )
    frames: list[pd.DataFrame] = []

    if prev_rec is not None and eff_start_utc < month_start_utc:
        prev_df = _read_parquet_slice(
            Path(prev_rec.file_path),
            min_ts_utc=eff_start_utc,
            max_ts_utc_exclusive=eff_end_utc,
        )
        if prev_df is not None and not prev_df.empty:
            frames.append(prev_df)

    if primary_rec is not None:
        cur_df = _read_parquet_slice(
            Path(primary_rec.file_path),
            min_ts_utc=eff_start_utc,
            max_ts_utc_exclusive=eff_end_utc,
        )
        if cur_df is not None and not cur_df.empty:
            frames.append(cur_df)

    if next_rec is not None and eff_end_utc > next_month_start_utc:
        next_df = _read_parquet_slice(
            Path(next_rec.file_path),
            min_ts_utc=eff_start_utc,
            max_ts_utc_exclusive=eff_end_utc,
        )
        if next_df is not None and not next_df.empty:
            frames.append(next_df)

    if not frames:
        return pd.DataFrame()
    if len(frames) == 1:
        return frames[0]
    return pd.concat(frames, ignore_index=True)


def _finalize_month_table(
    timeframe: str,
    year: int,
    month: int,
    tables: Sequence[pa.Table],
    *,
    market_timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> SummaryJobOutput:
    tz_name = normalize_market_timezone(market_timezone)
    non_empty = [t for t in tables if t.num_rows > 0]
    if not non_empty:
        return SummaryJobOutput(
            timeframe=timeframe,
            table=empty_bar_summary_table(),
            started_at_utc=None,
            ended_at_utc=None,
            started_at_local=None,
            ended_at_local=None,
            market_timezone=tz_name,
            row_count=0,
            symbol_count=0,
            symbol_row_counts=(),
        )

    combined = pa.concat_tables(non_empty) if len(non_empty) > 1 else non_empty[0]
    combined = combined.sort_by(
        [
            ("symbol", "ascending"),
            ("date", "ascending"),
            ("started_at_utc", "ascending"),
            ("session", "ascending"),
        ]
    )

    started_at_local, ended_at_local, started_at_utc, ended_at_utc = local_month_bounds(
        year, month, tz_name
    )

    sym_arr = combined["symbol"].to_numpy(zero_copy_only=False)
    uniq_syms, uniq_cnts = np.unique(sym_arr, return_counts=True)
    symbol_row_counts = tuple(
        (str(sym), int(cnt))
        for sym, cnt in zip(uniq_syms, uniq_cnts, strict=True)
    )

    return SummaryJobOutput(
        timeframe=timeframe,
        table=combined,
        started_at_utc=started_at_utc,
        ended_at_utc=ended_at_utc,
        started_at_local=started_at_local,
        ended_at_local=ended_at_local,
        market_timezone=tz_name,
        row_count=combined.num_rows,
        symbol_count=len(symbol_row_counts),
        symbol_row_counts=symbol_row_counts,
    )


class MarketBarSummaryBundle:
    """Single-pass multi-timezone bar aggregator for a single raw source timeframe."""

    def __init__(
        self,
        *,
        source_timeframe: RawTimeframe = "1Min",
        target_timeframes: Sequence[SummaryTimeframe] = (JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET),
        market_timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> None:
        assignment = validate_summary_assignment(source_timeframe, target_timeframes)
        self._source_timeframe: RawTimeframe = assignment.source_timeframe
        self._target_timeframes: tuple[SummaryTimeframe, ...] = assignment.target_timeframes
        self._market_timezone: str = normalize_market_timezone(market_timezone)

    @property
    def job_names(self) -> tuple[SummaryTimeframe, ...]:
        return self._target_timeframes

    @property
    def source_timeframe(self) -> RawTimeframe:
        return self._source_timeframe

    @property
    def market_timezone(self) -> str:
        return self._market_timezone

    def run_month_batch(
        self,
        context: MonthSummaryContext,
        target_names: Sequence[str],
    ) -> dict[str, SummaryJobOutput]:
        resolved_targets: list[SummaryTimeframe] = []
        for raw_name in target_names:
            tf = normalize_summary_timeframe(raw_name)
            if tf not in self._target_timeframes:
                raise ValueError(
                    f"Unknown MarketBarSummaryBundle job {raw_name!r}; "
                    f"configured targets for {self._source_timeframe!r}: {self._target_timeframes}"
                )
            if tf not in resolved_targets:
                resolved_targets.append(tf)

        effective_tz = normalize_market_timezone(
            context.market_timezone or self._market_timezone
        )

        segments = build_calendar_month_segments(
            context.year,
            context.month,
            context.calendar_days,
            market_timezone=effective_tz,
        )
        weekly_requested = any(
            get_timeframe_spec(tf).kind == "weekly" for tf in resolved_targets
        )
        week_segments: CalendarMonthSegments | None = None
        weeks: tuple[CalendarWeekSpec, ...] = ()
        if weekly_requested:
            week_segments, weeks = build_calendar_week_segments(
                context.year,
                context.month,
                context.calendar_days,
                market_timezone=effective_tz,
            )

        if segments is None and week_segments is None:
            return {
                tf: SummaryJobOutput(
                    timeframe=tf,
                    table=empty_bar_summary_table(),
                    started_at_utc=None,
                    ended_at_utc=None,
                    started_at_local=None,
                    ended_at_local=None,
                    market_timezone=effective_tz,
                    row_count=0,
                    symbol_count=0,
                    symbol_row_counts=(),
                )
                for tf in resolved_targets
            }

        anchor_segments = segments if segments is not None else week_segments
        assert anchor_segments is not None
        read_start_utc = anchor_segments.window_start_utc
        read_end_utc = anchor_segments.window_end_utc
        if segments is not None and week_segments is not None:
            read_start_utc = min(
                segments.window_start_utc, week_segments.window_start_utc
            )
            read_end_utc = max(segments.window_end_utc, week_segments.window_end_utc)

        primary_by_sym = {r.symbol: r for r in context.primary_records}
        prev_by_sym = {r.symbol: r for r in context.prev_records}
        next_by_sym = {r.symbol: r for r in context.next_records}

        month_start_utc, next_month_start_utc = _month_utc_bounds(
            context.year, context.month
        )
        all_symbols = set(primary_by_sym.keys())
        if read_start_utc < month_start_utc:
            all_symbols.update(prev_by_sym.keys())
        if read_end_utc > next_month_start_utc:
            all_symbols.update(next_by_sym.keys())
        sorted_symbols = sorted(all_symbols)

        def _process_symbol(sym: str) -> dict[SummaryTimeframe, pa.Table]:
            df = read_symbol_month_window(
                primary_rec=primary_by_sym.get(sym),
                prev_rec=prev_by_sym.get(sym),
                next_rec=next_by_sym.get(sym),
                segments=anchor_segments,
                window_start_utc=read_start_utc,
                window_end_utc=read_end_utc,
            )
            return aggregate_symbol_bars(
                df,
                symbol=sym,
                segments=segments,
                target_timeframes=resolved_targets,
                market_timezone=effective_tz,
                week_segments=week_segments,
                weeks=weeks if weekly_requested else None,
            )

        tables_by_tf: dict[SummaryTimeframe, list[pa.Table]] = {
            tf: [] for tf in resolved_targets
        }

        if context.max_workers <= 1 or len(sorted_symbols) <= 1:
            for sym in sorted_symbols:
                sym_outputs = _process_symbol(sym)
                for tf, tbl in sym_outputs.items():
                    if tbl.num_rows > 0:
                        tables_by_tf[tf].append(tbl)
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=context.max_workers
            ) as executor:
                for sym_outputs in executor.map(_process_symbol, sorted_symbols):
                    for tf, tbl in sym_outputs.items():
                        if tbl.num_rows > 0:
                            tables_by_tf[tf].append(tbl)

        return {
            tf: _finalize_month_table(
                tf,
                context.year,
                context.month,
                tables_by_tf[tf],
                market_timezone=effective_tz,
            )
            for tf in resolved_targets
        }


class ETBarSummaryBundle(MarketBarSummaryBundle):
    """Backwards-compatible alias for America/New_York 1Hour + 1Day aggregation."""

    def __init__(self, *, source_timeframe: str = "1Min") -> None:
        super().__init__(
            source_timeframe=cast(RawTimeframe, source_timeframe),
            target_timeframes=(JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET),
            market_timezone=DEFAULT_MARKET_TIMEZONE,
        )


class Bar1HourETJob:
    """Single-job adapter for ET 1-Hour bar aggregation."""

    def __init__(self, *, source_timeframe: str = "1Min") -> None:
        self._bundle = ETBarSummaryBundle(source_timeframe=source_timeframe)

    @property
    def name(self) -> str:
        return JOB_BAR_1HOUR_ET

    @property
    def source_timeframe(self) -> str:
        return self._bundle.source_timeframe

    def run_month(self, context: MonthSummaryContext) -> SummaryJobOutput:
        return self._bundle.run_month_batch(context, [JOB_BAR_1HOUR_ET])[
            JOB_BAR_1HOUR_ET
        ]


class Bar1DayETJob:
    """Single-job adapter for ET 1-Day bar aggregation."""

    def __init__(self, *, source_timeframe: str = "1Min") -> None:
        self._bundle = ETBarSummaryBundle(source_timeframe=source_timeframe)

    @property
    def name(self) -> str:
        return JOB_BAR_1DAY_ET

    @property
    def source_timeframe(self) -> str:
        return self._bundle.source_timeframe

    def run_month(self, context: MonthSummaryContext) -> SummaryJobOutput:
        return self._bundle.run_month_batch(context, [JOB_BAR_1DAY_ET])[
            JOB_BAR_1DAY_ET
        ]
