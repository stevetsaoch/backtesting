"""Fast PyArrow reader for NautilusTrader Parquet bars with ET conversion and session filtering."""

from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from market_data.catalog_codec import (
    FIXED_POINT_SCALE,
    TWO_POW_64,
    decode_fixed128_column as _decode_fixed128_column,
    parse_interval_filename as _parse_interval_filename,
)

NY_TZ = ZoneInfo("America/New_York")
RTH_START = dtime(9, 30)
RTH_END = dtime(16, 0)

SessionMode = Literal["rth", "eth"]

_EMPTY_COLS = ["ts_ns", "timestamp", "open", "high", "low", "close", "volume"]
_READ_COLS = ["ts_event", "open", "high", "low", "close", "volume"]


def _day_bound_ns(day: date, *, is_end: bool) -> int:
    if is_end:
        next_day = day + timedelta(days=1)
        ts = pd.Timestamp(datetime.combine(next_day, dtime(0, 0, 0)), tz=NY_TZ).tz_convert("UTC")
        return int(ts.value) - 1
    ts = pd.Timestamp(datetime.combine(day, dtime(0, 0, 0)), tz=NY_TZ).tz_convert("UTC")
    return int(ts.value)


def _coerce_day_bound_ns(value: date | datetime | str | pd.Timestamp, is_end: bool) -> int:
    """Convert a date/string/timestamp bound to UTC nanoseconds covering the ET day."""
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            raise ValueError("Invalid NaT date bound")
        ts = value
    elif isinstance(value, datetime):
        ts = pd.Timestamp(value)
    elif isinstance(value, date):
        return _day_bound_ns(value, is_end=is_end)
    else:
        text = value.strip()
        if not text:
            raise ValueError("Empty date bound string")
        parsed = pd.Timestamp(text)
        if not isinstance(parsed, pd.Timestamp) or pd.isna(parsed):
            raise ValueError(f"Invalid date bound: {value!r}")
        if len(text) <= 10:
            day_val = parsed.date()
            if not isinstance(day_val, date):
                raise ValueError(f"Invalid date bound: {value!r}")
            return _day_bound_ns(day_val, is_end=is_end)
        ts = parsed

    if ts.tzinfo is None:
        ts = ts.tz_localize(NY_TZ)
    return int(ts.tz_convert("UTC").value)


def filter_session_df(df: pd.DataFrame, session: SessionMode) -> pd.DataFrame:
    """Vectorized filter returning RTH (09:30–16:00 ET) or ETH rows."""
    if df.empty or session == "eth":
        return df
    ts = df["timestamp"]
    mins = ts.dt.hour * 60 + ts.dt.minute
    secs = ts.dt.second
    in_rth = (mins >= 9 * 60 + 30) & ((mins < 16 * 60) | ((mins == 16 * 60) & (secs == 0)))
    return df.loc[in_rth].reset_index(drop=True)


def load_bars_df(
    catalog_path: str | Path,
    bar_type_str: str,
    start: date | datetime | str | pd.Timestamp | None = None,
    end: date | datetime | str | pd.Timestamp | None = None,
    session: SessionMode | None = None,
) -> pd.DataFrame:
    """Load bars directly via PyArrow with filename interval pruning and vectorized decoding.

    When `session` is None, returns all loaded rows (ETH) in America/New_York so callers can
    cache the frame and toggle RTH/ETH instantaneously with `filter_session_df()`.
    """
    base_dir = (Path(catalog_path) / "data" / "bar").resolve()
    bar_dir = (base_dir / bar_type_str).resolve()
    if not bar_dir.is_relative_to(base_dir) or not bar_dir.is_dir():
        return pd.DataFrame(columns=_EMPTY_COLS)

    norm_start = None if (isinstance(start, str) and not start.strip()) else start
    norm_end = None if (isinstance(end, str) and not end.strip()) else end
    start_ns = _coerce_day_bound_ns(norm_start, is_end=False) if norm_start is not None else None
    end_ns = _coerce_day_bound_ns(norm_end, is_end=True) if norm_end is not None else None

    matching_files: list[Path] = []
    for path in sorted(bar_dir.glob("*.parquet")):
        interval = _parse_interval_filename(path.name)
        if interval is not None:
            f_start, f_end = interval
            if start_ns is not None and f_end < start_ns:
                continue
            if end_ns is not None and f_start > end_ns:
                continue
        matching_files.append(path)

    if not matching_files:
        return pd.DataFrame(columns=_EMPTY_COLS)

    tables = [pq.read_table(p, columns=_READ_COLS) for p in matching_files]
    table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    if table.num_rows == 0:
        return pd.DataFrame(columns=_EMPTY_COLS)

    ts_ns = table["ts_event"].to_numpy(zero_copy_only=False)
    if start_ns is not None or end_ns is not None:
        mask = np.ones(len(ts_ns), dtype=bool)
        if start_ns is not None:
            mask &= ts_ns >= start_ns
        if end_ns is not None:
            mask &= ts_ns <= end_ns
        if not np.any(mask):
            return pd.DataFrame(columns=_EMPTY_COLS)
        if not np.all(mask):
            table = table.filter(pa.array(mask))
            ts_ns = ts_ns[mask]

    o = _decode_fixed128_column(table["open"], signed=True)
    h = _decode_fixed128_column(table["high"], signed=True)
    l = _decode_fixed128_column(table["low"], signed=True)
    c = _decode_fixed128_column(table["close"], signed=True)
    v = _decode_fixed128_column(table["volume"], signed=False)

    order = np.argsort(ts_ns, kind="mergesort")
    if not np.all(order == np.arange(len(ts_ns))):
        ts_ns = ts_ns[order]
        o = o[order]
        h = h[order]
        l = l[order]
        c = c[order]
        v = v[order]

    timestamps = pd.to_datetime(ts_ns, unit="ns", utc=True).tz_convert(NY_TZ)
    df = pd.DataFrame(
        {
            "ts_ns": ts_ns,
            "timestamp": timestamps,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
        }
    )

    if session is not None:
        return filter_session_df(df, session)
    return df
