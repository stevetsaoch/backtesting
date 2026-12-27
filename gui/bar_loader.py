"""Fast PyArrow reader for NautilusTrader Parquet bars with ET conversion and session filtering."""

import re
from datetime import date, datetime, time as dtime, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

NY_TZ = ZoneInfo("America/New_York")
RTH_START = dtime(9, 30)
RTH_END = dtime(16, 0)
FIXED_POINT_SCALE = 1e16
TWO_POW_64 = 18446744073709551616.0  # 2**64

SessionMode = Literal["rth", "eth"]

_INTERVAL_RE = re.compile(
    r"^(?P<s_dt>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(?P<s_ns>\d{9})Z_"
    r"(?P<e_dt>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(?P<e_ns>\d{9})Z\.parquet$"
)
_EMPTY_COLS = ["ts_ns", "timestamp", "open", "high", "low", "close", "volume"]
_READ_COLS = ["ts_event", "open", "high", "low", "close", "volume"]


def _coerce_day_bound(value: date | datetime | str | pd.Timestamp, is_end: bool) -> pd.Timestamp:
    """Convert a date/string/timestamp bound to a UTC pd.Timestamp covering the ET day."""
    if isinstance(value, pd.Timestamp):
        ts = value
    elif isinstance(value, datetime):
        ts = pd.Timestamp(value)
    elif isinstance(value, date):
        t = dtime(23, 59, 59, 999999) if is_end else dtime(0, 0, 0)
        ts = pd.Timestamp(datetime.combine(value, t), tz=NY_TZ)
        return ts.tz_convert("UTC")
    else:
        parsed = pd.Timestamp(value)
        if isinstance(value, str) and len(value.strip()) <= 10:
            t = dtime(23, 59, 59, 999999) if is_end else dtime(0, 0, 0)
            ts = pd.Timestamp(datetime.combine(parsed.date(), t), tz=NY_TZ)
            return ts.tz_convert("UTC")
        ts = parsed

    if ts.tzinfo is None:
        ts = ts.tz_localize(NY_TZ)
    return ts.tz_convert("UTC")


def _parse_iso_ns(dt_part: str, ns_part: str) -> int:
    dt = datetime.strptime(dt_part, "%Y-%m-%dT%H-%M-%S").replace(tzinfo=timezone.utc)
    return int(dt.timestamp()) * 1_000_000_000 + int(ns_part)


def _parse_interval_filename(filename: str) -> tuple[int, int] | None:
    """Extract (start_ns, end_ns) UTC from a Nautilus catalog Parquet filename."""
    match = _INTERVAL_RE.match(filename)
    if not match:
        return None
    return (
        _parse_iso_ns(match.group("s_dt"), match.group("s_ns")),
        _parse_iso_ns(match.group("e_dt"), match.group("e_ns")),
    )


def _decode_fixed128_column(col: pa.Array | pa.ChunkedArray, *, signed: bool) -> np.ndarray:
    """Vectorized decode of Nautilus fixed_size_binary[16] little-endian fixed-point values."""
    arr = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    buf = arr.buffers()[1]
    if buf is None:
        return np.full(n, np.nan, dtype=np.float64)

    # Respect potential array offset (in 16-byte elements)
    raw_u64 = np.frombuffer(buf, dtype=np.uint64, offset=arr.offset * 16, count=n * 2).reshape(n, 2)
    low = raw_u64[:, 0].astype(np.float64)
    high_dtype = np.int64 if signed else np.uint64
    high = raw_u64[:, 1].view(high_dtype).astype(np.float64)
    return (low + high * TWO_POW_64) / FIXED_POINT_SCALE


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
    bar_dir = Path(catalog_path) / "data" / "bar" / bar_type_str
    if not bar_dir.is_dir():
        return pd.DataFrame(columns=_EMPTY_COLS)

    start_ns = int(_coerce_day_bound(start, is_end=False).value) if start is not None else None
    end_ns = int(_coerce_day_bound(end, is_end=True).value) if end is not None else None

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
