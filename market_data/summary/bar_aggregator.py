from __future__ import annotations

import concurrent.futures
import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from market_data.provider.calendar import et_datetime_to_naive_utc
from market_data.schemas import BarIndexRecord, MarketCalendarFields, MarketSession
from market_data.summary.protocol import (
    BAR_SUMMARY_ARROW_SCHEMA,
    ET_TIMEZONE,
    MonthSummaryContext,
    SummaryJobOutput,
    empty_bar_summary_table,
)

JOB_BAR_1HOUR_ET = "1Hour"
JOB_BAR_1DAY_ET = "1Day"

_EPOCH_UTC = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_HOUR_US = 3_600 * 1_000_000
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


def _epoch_us_to_naive_et_arrow(us_arr: np.ndarray) -> pa.Array:
    """Convert UTC int64 epoch microseconds to a timezone-naive ET Arrow timestamp array."""
    dt_et_naive = (
        pd.to_datetime(us_arr, unit="us", utc=True)
        .tz_convert(ET_TIMEZONE)
        .tz_localize(None)
    )
    return pa.array(dt_et_naive.to_numpy(dtype="datetime64[us]"), type=pa.timestamp("us"))


def _month_utc_bounds(year: int, month: int) -> tuple[datetime.datetime, datetime.datetime]:
    start = datetime.datetime(year, month, 1)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1)
    else:
        end = datetime.datetime(year, month + 1, 1)
    return start, end


def et_month_bounds(
    year: int,
    month: int,
) -> tuple[datetime.datetime, datetime.datetime, datetime.datetime, datetime.datetime]:
    """Return ``(started_at_et, ended_at_et, started_at_utc, ended_at_utc)`` for an ET calendar month.

    Bounds cover ``[YYYY-MM-01 00:00:00 ET, next-month-01 00:00:00 ET)`` with DST-adjusted naive UTC.
    """
    started_at_et, ended_at_et = _month_utc_bounds(year, month)
    started_at_utc = et_datetime_to_naive_utc(started_at_et.date(), datetime.time(0, 0))
    ended_at_utc = et_datetime_to_naive_utc(ended_at_et.date(), datetime.time(0, 0))
    return started_at_et, ended_at_et, started_at_utc, ended_at_utc


def _resolve_session_open_utc(cal: MarketCalendarFields) -> datetime.datetime:
    if cal.session_open_utc is not None:
        return _to_naive_utc(cal.session_open_utc)
    if cal.session_open is not None:
        return et_datetime_to_naive_utc(cal.date, cal.session_open.time())
    return et_datetime_to_naive_utc(cal.date, _DEFAULT_SESSION_OPEN_ET)


def _resolve_session_close_utc(cal: MarketCalendarFields) -> datetime.datetime:
    if cal.session_close_utc is not None:
        return _to_naive_utc(cal.session_close_utc)
    if cal.session_close is not None:
        return et_datetime_to_naive_utc(cal.date, cal.session_close.time())
    return et_datetime_to_naive_utc(cal.date, _DEFAULT_SESSION_CLOSE_ET)


@dataclass(frozen=True)
class CalendarMonthSegments:
    """Contiguous UTC session segments covering all trading dates of an ET month."""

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


def build_calendar_month_segments(
    year: int,
    month: int,
    calendar_days: Sequence[MarketCalendarFields],
) -> CalendarMonthSegments | None:
    """Build gapless UTC session segments for every trading day in ``(year, month)``.

    Each trading day ``d_i`` owns four contiguous segments in UTC:
    - ``overnight``: ``[prev_session_close_utc(d_{i-1}), session_open_utc(d_i))``
    - ``pre``:       ``[session_open_utc(d_i), open_utc(d_i))``
    - ``rth``:       ``[open_utc(d_i), close_utc(d_i))``
    - ``post``:      ``[close_utc(d_i), session_close_utc(d_i))``

    Returns ``None`` if ``calendar_days`` contains no trading days in ``(year, month)``.
    """
    sorted_cal = sorted(calendar_days, key=lambda c: c.date)
    month_indices = [
        idx
        for idx, c in enumerate(sorted_cal)
        if c.date.year == year and c.date.month == month
    ]
    if not month_indices:
        return None

    starts: list[int] = []
    ends: list[int] = []
    dates: list[datetime.date] = []
    sessions: list[str] = []

    for idx in month_indices:
        cal = sorted_cal[idx]
        if idx > 0:
            prev_close_utc = _resolve_session_close_utc(sorted_cal[idx - 1])
        else:
            prev_close_utc = et_datetime_to_naive_utc(
                cal.date - datetime.timedelta(days=1),
                _DEFAULT_SESSION_CLOSE_ET,
            )

        sess_open_utc = _resolve_session_open_utc(cal)
        rth_open_utc = _to_naive_utc(cal.open_utc)
        rth_close_utc = _to_naive_utc(cal.close_utc)
        sess_close_utc = _resolve_session_close_utc(cal)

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
    seg_indices: np.ndarray,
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
    segments: CalendarMonthSegments,
) -> pa.Table:
    n = len(seg_indices)
    if n == 0:
        return empty_bar_summary_table()

    dates_list = [segments.seg_dates[int(i)] for i in seg_indices]
    sessions_list = [segments.seg_sessions[int(i)] for i in seg_indices]

    vwaps = np.full(n, np.nan, dtype=np.float64)
    positive_vol = volumes > 0.0
    vwaps[positive_vol] = dollar_volumes[positive_vol] / volumes[positive_vol]

    started_at_et = _epoch_us_to_naive_et_arrow(bucket_starts_us)
    ended_at_et = _epoch_us_to_naive_et_arrow(bucket_ends_us)
    started_at_utc = pa.array(bucket_starts_us, type=pa.timestamp("us"))
    ended_at_utc = pa.array(bucket_ends_us, type=pa.timestamp("us"))

    vwap_arr = pa.array(vwaps, type=pa.float64(), from_pandas=True)

    return pa.Table.from_arrays(
        [
            pa.array([symbol] * n, type=pa.string()),
            pa.array(dates_list, type=pa.date32()),
            started_at_et,
            ended_at_et,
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
    seg_idx: np.ndarray,
    bucket_start_us: np.ndarray,
    bucket_end_us: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    bar_dv: np.ndarray,
    trade_counts: np.ndarray,
    segments: CalendarMonthSegments,
) -> pa.Table:
    """Aggregate arrays already sorted chronologically by ``ts_us`` using numpy reduceat."""
    # Stable lexsort by group keys preserves chronological order within each group.
    order = np.lexsort(group_keys[::-1])
    g_seg = seg_idx[order]
    g_start = bucket_start_us[order]
    g_end = bucket_end_us[order]
    g_open = opens[order]
    g_high = highs[order]
    g_low = lows[order]
    g_close = closes[order]
    g_vol = volumes[order]
    g_dv = bar_dv[order]
    g_tc = trade_counts[order]

    # Identify group boundaries where any key changes.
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

    agg_seg = g_seg[starts]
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

    return _build_arrow_table_from_groups(
        symbol=symbol,
        seg_indices=agg_seg,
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
        segments=segments,
    )


def aggregate_symbol_bars(
    df: pd.DataFrame,
    *,
    symbol: str,
    segments: CalendarMonthSegments,
    build_hourly: bool = True,
    build_daily: bool = True,
) -> tuple[pa.Table | None, pa.Table | None]:
    """Aggregate one symbol's raw 1-minute bars into ET 1-Hour and/or 1-Day Arrow tables."""
    if df.empty or (not build_hourly and not build_daily):
        return (
            empty_bar_summary_table() if build_hourly else None,
            empty_bar_summary_table() if build_daily else None,
        )

    missing = [c for c in _REQUIRED_RAW_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns for {symbol}: {missing}")

    ts_col = df["timestamp"]
    if not isinstance(ts_col, pd.Series):
        raise TypeError(f"Expected Series for 'timestamp' column of {symbol}")
    ts_us = _timestamps_to_epoch_us(ts_col)
    in_window = (ts_us >= segments.window_start_us) & (ts_us < segments.window_end_us)
    if not np.any(in_window):
        return (
            empty_bar_summary_table() if build_hourly else None,
            empty_bar_summary_table() if build_daily else None,
        )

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
        effective_price = np.where(np.isfinite(raw_vwap) & (raw_vwap > 0.0), raw_vwap, closes)
    else:
        effective_price = closes

    # Map each timestamp to its contiguous calendar session segment.
    seg_idx = np.searchsorted(segments.seg_starts_us, ts_us, side="right") - 1
    valid_seg = (seg_idx >= 0) & (seg_idx < len(segments.seg_starts_us))
    if np.any(valid_seg):
        valid_seg[valid_seg] &= ts_us[valid_seg] < segments.seg_ends_us[seg_idx[valid_seg]]

    if not np.any(valid_seg):
        return (
            empty_bar_summary_table() if build_hourly else None,
            empty_bar_summary_table() if build_daily else None,
        )

    ts_us = ts_us[valid_seg]
    seg_idx = seg_idx[valid_seg]
    opens = opens[valid_seg]
    highs = highs[valid_seg]
    lows = lows[valid_seg]
    closes = closes[valid_seg]
    volumes = volumes[valid_seg]
    trade_counts = trade_counts[valid_seg]
    bar_dv = volumes * effective_price[valid_seg]

    # Ensure strictly chronological order before taking first(open) / last(close).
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

    seg_starts = segments.seg_starts_us[seg_idx]
    seg_ends = segments.seg_ends_us[seg_idx]

    hourly_table: pa.Table | None = None
    if build_hourly:
        # America/New_York UTC offsets (-5h / -4h) are whole hours, so flooring in UTC
        # matches ET clock-hour boundaries while keeping DST fall-back hours distinct.
        hour_floor_us = (ts_us // _HOUR_US) * _HOUR_US
        bucket_start_us = np.maximum(hour_floor_us, seg_starts)
        bucket_end_us = np.minimum(hour_floor_us + _HOUR_US, seg_ends)
        hourly_table = _aggregate_sorted_groups(
            symbol=symbol,
            group_keys=(seg_idx, bucket_start_us, bucket_end_us),
            seg_idx=seg_idx,
            bucket_start_us=bucket_start_us,
            bucket_end_us=bucket_end_us,
            opens=opens,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            bar_dv=bar_dv,
            trade_counts=trade_counts,
            segments=segments,
        )

    daily_table: pa.Table | None = None
    if build_daily:
        daily_table = _aggregate_sorted_groups(
            symbol=symbol,
            group_keys=(seg_idx,),
            seg_idx=seg_idx,
            bucket_start_us=seg_starts,
            bucket_end_us=seg_ends,
            opens=opens,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            bar_dv=bar_dv,
            trade_counts=trade_counts,
            segments=segments,
        )

    return hourly_table, daily_table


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
) -> pd.DataFrame:
    """Read raw 1Min bars for a symbol covering ``[window_start_utc, window_end_utc)``.

    Peeks into ``prev_rec`` / ``next_rec`` only when the ET month's UTC window crosses
    UTC month boundaries (e.g. evening post-market 19:00-20:00 ET or prior-month
    overnight spillover into the 1st trading day).
    """
    month_start_utc, next_month_start_utc = _month_utc_bounds(
        segments.year, segments.month
    )
    frames: list[pd.DataFrame] = []

    if prev_rec is not None and segments.window_start_utc < month_start_utc:
        prev_df = _read_parquet_slice(
            Path(prev_rec.file_path),
            min_ts_utc=segments.window_start_utc,
            max_ts_utc_exclusive=segments.window_end_utc,
        )
        if prev_df is not None and not prev_df.empty:
            frames.append(prev_df)

    if primary_rec is not None:
        cur_df = _read_parquet_slice(
            Path(primary_rec.file_path),
            min_ts_utc=segments.window_start_utc,
            max_ts_utc_exclusive=segments.window_end_utc,
        )
        if cur_df is not None and not cur_df.empty:
            frames.append(cur_df)

    if next_rec is not None and segments.window_end_utc > next_month_start_utc:
        next_df = _read_parquet_slice(
            Path(next_rec.file_path),
            min_ts_utc=segments.window_start_utc,
            max_ts_utc_exclusive=segments.window_end_utc,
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
) -> SummaryJobOutput:
    non_empty = [t for t in tables if t.num_rows > 0]
    if not non_empty:
        return SummaryJobOutput(
            timeframe=timeframe,
            table=empty_bar_summary_table(),
            started_at_utc=None,
            ended_at_utc=None,
            started_at_et=None,
            ended_at_et=None,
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

    started_at_et, ended_at_et, started_at_utc, ended_at_utc = et_month_bounds(
        year, month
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
        started_at_et=started_at_et,
        ended_at_et=ended_at_et,
        row_count=combined.num_rows,
        symbol_count=len(symbol_row_counts),
        symbol_row_counts=symbol_row_counts,
    )


class ETBarSummaryBundle:
    """Single-pass aggregator producing ET 1-Hour and 1-Day bar summaries from 1Min bars."""

    def __init__(self, *, source_timeframe: str = "1Min") -> None:
        self._source_timeframe = source_timeframe

    @property
    def job_names(self) -> tuple[str, ...]:
        return (JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET)

    @property
    def source_timeframe(self) -> str:
        return self._source_timeframe

    def run_month_batch(
        self,
        context: MonthSummaryContext,
        target_names: Sequence[str],
    ) -> dict[str, SummaryJobOutput]:
        unknown = [n for n in target_names if n not in self.job_names]
        if unknown:
            raise ValueError(f"Unknown ETBarSummaryBundle job(s): {unknown}")

        build_hourly = JOB_BAR_1HOUR_ET in target_names
        build_daily = JOB_BAR_1DAY_ET in target_names

        segments = build_calendar_month_segments(
            context.year, context.month, context.calendar_days
        )
        if segments is None:
            empty_outputs: dict[str, SummaryJobOutput] = {}
            for name in target_names:
                empty_outputs[name] = SummaryJobOutput(
                    timeframe=name,
                    table=empty_bar_summary_table(),
                    started_at_utc=None,
                    ended_at_utc=None,
                    started_at_et=None,
                    ended_at_et=None,
                    row_count=0,
                    symbol_count=0,
                    symbol_row_counts=(),
                )
            return empty_outputs

        primary_by_sym = {r.symbol: r for r in context.primary_records}
        prev_by_sym = {r.symbol: r for r in context.prev_records}
        next_by_sym = {r.symbol: r for r in context.next_records}

        month_start_utc, next_month_start_utc = _month_utc_bounds(
            segments.year, segments.month
        )
        all_symbols = set(primary_by_sym.keys())
        if segments.window_start_utc < month_start_utc:
            all_symbols.update(prev_by_sym.keys())
        if segments.window_end_utc > next_month_start_utc:
            all_symbols.update(next_by_sym.keys())
        sorted_symbols = sorted(all_symbols)

        def _process_symbol(sym: str) -> tuple[pa.Table | None, pa.Table | None]:
            df = read_symbol_month_window(
                primary_rec=primary_by_sym.get(sym),
                prev_rec=prev_by_sym.get(sym),
                next_rec=next_by_sym.get(sym),
                segments=segments,
            )
            return aggregate_symbol_bars(
                df,
                symbol=sym,
                segments=segments,
                build_hourly=build_hourly,
                build_daily=build_daily,
            )

        hourly_tables: list[pa.Table] = []
        daily_tables: list[pa.Table] = []

        if context.max_workers <= 1 or len(sorted_symbols) <= 1:
            for sym in sorted_symbols:
                h_tbl, d_tbl = _process_symbol(sym)
                if h_tbl is not None and h_tbl.num_rows > 0:
                    hourly_tables.append(h_tbl)
                if d_tbl is not None and d_tbl.num_rows > 0:
                    daily_tables.append(d_tbl)
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=context.max_workers
            ) as executor:
                for h_tbl, d_tbl in executor.map(_process_symbol, sorted_symbols):
                    if h_tbl is not None and h_tbl.num_rows > 0:
                        hourly_tables.append(h_tbl)
                    if d_tbl is not None and d_tbl.num_rows > 0:
                        daily_tables.append(d_tbl)

        outputs: dict[str, SummaryJobOutput] = {}
        if build_hourly:
            outputs[JOB_BAR_1HOUR_ET] = _finalize_month_table(
                JOB_BAR_1HOUR_ET, context.year, context.month, hourly_tables
            )
        if build_daily:
            outputs[JOB_BAR_1DAY_ET] = _finalize_month_table(
                JOB_BAR_1DAY_ET, context.year, context.month, daily_tables
            )
        return outputs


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
