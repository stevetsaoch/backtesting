from __future__ import annotations

import datetime
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

_FILENAME_YM_RE = re.compile(r"^(\d{4})-(\d{2})-\d{2}_\d{2}:\d{2}:\d{2}\|.*\.parquet$")
_TIMEFRAME_RE = re.compile(r"^(\d+)\s*([a-zA-Z]+)$")
_UNSET: Any = object()
_UNIT_MAP: dict[str, Any] = {
    "min": TimeFrameUnit.Minute,
    "minute": TimeFrameUnit.Minute,
    "minutes": TimeFrameUnit.Minute,
    "hour": TimeFrameUnit.Hour,
    "hours": TimeFrameUnit.Hour,
    "hr": TimeFrameUnit.Hour,
    "day": TimeFrameUnit.Day,
    "days": TimeFrameUnit.Day,
    "week": TimeFrameUnit.Week,
    "weeks": TimeFrameUnit.Week,
    "month": TimeFrameUnit.Month,
    "months": TimeFrameUnit.Month,
}


def parse_timeframe(value: str | TimeFrame) -> TimeFrame:
    if isinstance(value, TimeFrame):
        return value
    m = _TIMEFRAME_RE.match(value.strip())
    if not m:
        raise ValueError(f"Unsupported timeframe string: {value!r}")
    amount = int(m.group(1))
    unit_key = m.group(2).lower()
    unit = _UNIT_MAP.get(unit_key)
    if unit is None:
        raise ValueError(f"Unsupported timeframe unit: {m.group(2)!r}")
    return TimeFrame(amount, unit)


def parse_feed(value: str | DataFeed) -> DataFeed:
    if isinstance(value, DataFeed):
        return value
    return DataFeed(value.lower())


def parse_adjustment(value: str | Adjustment) -> Adjustment:
    if isinstance(value, Adjustment):
        return value
    return Adjustment(value.lower())


def parse_asof(value: str | None) -> str | None:
    """Validate and normalize Alpaca's `asof` parameter ('-', 'YYYY-MM-DD', or None)."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned == "" or cleaned.lower() == "none":
        return None
    if cleaned == "-":
        return "-"
    try:
        return datetime.date.fromisoformat(cleaned).isoformat()
    except ValueError as exc:
        raise ValueError(
            f"Invalid asof value {value!r}; expected '-', 'YYYY-MM-DD', or 'none'."
        ) from exc


MARKET_TZ = ZoneInfo("America/New_York")


def start_of_day_et_utc(now_utc: datetime.datetime) -> datetime.datetime:
    """Return ``00:00:00`` America/New_York for ``now_utc``'s ET date as UTC."""
    if now_utc.tzinfo is None or now_utc.tzinfo.utcoffset(now_utc) is None:
        aware_utc = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        aware_utc = now_utc.astimezone(datetime.timezone.utc)
    et_date = aware_utc.astimezone(MARKET_TZ).date()
    return datetime.datetime(
        et_date.year, et_date.month, et_date.day, tzinfo=MARKET_TZ
    ).astimezone(datetime.timezone.utc)


def month_bounds_utc(year: int, month: int) -> tuple[datetime.datetime, datetime.datetime]:
    start = datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    else:
        end = datetime.datetime(year, month + 1, 1, tzinfo=datetime.timezone.utc)
    return start, end


def canonical_filename(year: int, month: int) -> str:
    start, end = month_bounds_utc(year, month)
    s_str = start.replace(tzinfo=None).isoformat(sep="_", timespec="seconds")
    e_str = end.replace(tzinfo=None).isoformat(sep="_", timespec="seconds")
    return f"{s_str}|{e_str}.parquet"


def scan_existing_month_files(symbol_tf_dir: Path) -> dict[tuple[int, int], list[Path]]:
    """Scan a symbol/timeframe directory and group parquet files by (year, month)."""
    by_ym: dict[tuple[int, int], list[Path]] = {}
    if not symbol_tf_dir.is_dir():
        return by_ym
    for entry in symbol_tf_dir.iterdir():
        if not entry.is_file():
            continue
        m = _FILENAME_YM_RE.match(entry.name)
        if not m:
            continue
        ym = (int(m.group(1)), int(m.group(2)))
        by_ym.setdefault(ym, []).append(entry)
    return by_ym


def normalize_bars_df(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.reset_index() if "timestamp" not in df.columns else df.copy()
    ts = pd.to_datetime(out["timestamp"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("UTC").dt.tz_localize(None)
    out["timestamp"] = ts
    return out.sort_values("timestamp").reset_index(drop=True)


def filter_bars_to_window(
    df: pd.DataFrame,
    start: datetime.datetime,
    end: datetime.datetime,
) -> pd.DataFrame:
    """Filter normalized bars to the half-open UTC window ``[start, end)``."""
    if df.empty:
        return df
    normalized = normalize_bars_df(df)
    start_ts = pd.Timestamp(_to_naive_utc(start))
    end_ts = pd.Timestamp(_to_naive_utc(end))
    ts = pd.to_datetime(normalized["timestamp"])
    mask = (ts >= start_ts) & (ts < end_ts)
    return normalized.loc[mask].reset_index(drop=True)


def _values_equal(a: Any, b: Any) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    if isinstance(a, (pd.Timestamp, datetime.datetime)) or isinstance(
        b, (pd.Timestamp, datetime.datetime)
    ):
        return pd.Timestamp(a) == pd.Timestamp(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    return bool(a == b)


def bars_match_first_and_last(
    local_df: pd.DataFrame,
    remote_df: pd.DataFrame,
) -> tuple[bool, str]:
    """Compare row count and all fields of the first and last bars."""
    local = normalize_bars_df(local_df)
    remote = normalize_bars_df(remote_df)

    if local.empty and remote.empty:
        return True, ""
    if local.empty or remote.empty:
        return False, f"empty mismatch: local={len(local)}, remote={len(remote)}"
    if len(local) != len(remote):
        return False, f"row count mismatch: local={len(local)}, remote={len(remote)}"

    common_cols = [c for c in remote.columns if c in local.columns]
    if "timestamp" not in common_cols:
        return False, "missing 'timestamp' column in local or remote data"

    for label, idx in (("first", 0), ("last", -1)):
        local_row = local.iloc[idx]
        remote_row = remote.iloc[idx]
        for col in common_cols:
            lv = local_row[col]
            rv = remote_row[col]
            if not _values_equal(lv, rv):
                return (
                    False,
                    f"{label} bar '{col}' mismatch: local={lv!r} vs remote={rv!r}",
                )

    return True, ""


def _write_parquet_atomic(df: pd.DataFrame, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".bar_",
        suffix=".parquet.tmp",
        dir=str(target_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        df.to_parquet(
            path=tmp_path,
            engine="pyarrow",
            compression="snappy",
            index=False,
        )
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _to_naive_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        return dt
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
