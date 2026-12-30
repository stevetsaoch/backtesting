from __future__ import annotations

import datetime
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
from loguru import logger
from nautilus_trader.model import Bar, BarType
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import Equity, Instrument
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from market_data.schemas import NautilusTransformStatus

_TIMEFRAME_RE = re.compile(r"^(\d+)\s*([a-zA-Z]+)$")
_CATALOG_INTERVAL_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(\d{9})Z_"
    r"(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(\d{9})Z\.parquet$"
)
_SPANNING_ERROR_PREFIX = "existing catalog file(s) span outside month window:"
MAX_SPANNING_MONTHS_AUTO_REPAIR = 3
_EPOCH_UTC = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_OHLC_COLS = ("open", "high", "low", "close")
_REQUIRED_BAR_COLS = ("timestamp", "open", "high", "low", "close", "volume")

_UNIT_SPECS: dict[str, str] = {
    "min": "MINUTE",
    "minute": "MINUTE",
    "minutes": "MINUTE",
    "hour": "HOUR",
    "hours": "HOUR",
    "hr": "HOUR",
    "day": "DAY",
    "days": "DAY",
}


@dataclass(frozen=True)
class MonthTransformOutcome:
    status: NautilusTransformStatus
    catalog_file_path: str | None = None
    raw_bar_count: int | None = None
    raw_first_bar_at: datetime.datetime | None = None
    raw_last_bar_at: datetime.datetime | None = None
    catalog_bar_count: int | None = None
    catalog_first_bar_at: datetime.datetime | None = None
    catalog_last_bar_at: datetime.datetime | None = None
    mismatch_reason: str | None = None
    error_message: str | None = None


def dt_to_epoch_ns(dt: datetime.datetime) -> int:
    """Convert a datetime (naive treated as UTC) to exact UNIX epoch nanoseconds."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        aware = dt.replace(tzinfo=datetime.timezone.utc)
    else:
        aware = dt.astimezone(datetime.timezone.utc)
    delta = aware - _EPOCH_UTC
    return (
        delta.days * 86_400 + delta.seconds
    ) * 1_000_000_000 + delta.microseconds * 1_000


def epoch_ns_to_naive_utc(ns: int) -> datetime.datetime:
    """Convert UNIX epoch nanoseconds to timezone-naive UTC datetime."""
    seconds, rem_ns = divmod(int(ns), 1_000_000_000)
    micros = rem_ns // 1_000
    return (_EPOCH_UTC + datetime.timedelta(seconds=seconds, microseconds=micros)).replace(
        tzinfo=None
    )


def resolve_bar_spec(timeframe: str) -> tuple[int, str, datetime.timedelta]:
    """Parse a raw timeframe string (e.g. '1Min', '5Min', '1Hour', '1Day').

    Returns ``(step, nautilus_unit, bar_step_timedelta)``.
    """
    m = _TIMEFRAME_RE.match(timeframe.strip())
    if not m:
        raise ValueError(f"Unsupported timeframe string: {timeframe!r}")
    step = int(m.group(1))
    if step <= 0:
        raise ValueError(f"Timeframe step must be positive: {timeframe!r}")
    unit_key = m.group(2).lower()
    nautilus_unit = _UNIT_SPECS.get(unit_key)
    if nautilus_unit is None:
        raise ValueError(f"Unsupported timeframe unit for Nautilus transform: {m.group(2)!r}")

    if nautilus_unit == "MINUTE":
        delta = datetime.timedelta(minutes=step)
    elif nautilus_unit == "HOUR":
        delta = datetime.timedelta(hours=step)
    else:
        delta = datetime.timedelta(days=step)
    return step, nautilus_unit, delta


def build_bar_type(
    symbol: str,
    venue: str,
    timeframe: str,
) -> tuple[BarType, datetime.timedelta]:
    """Build a Nautilus external LAST BarType and its bar-close shift timedelta."""
    step, unit, delta = resolve_bar_spec(timeframe)
    bt_str = f"{symbol.upper()}.{venue.upper()}-{step}-{unit}-LAST-EXTERNAL"
    return BarType.from_str(bt_str), delta


def build_equity_instrument(symbol: str, venue: str) -> Equity:
    """Build a Nautilus Equity instrument matching existing catalog conventions."""
    sym = symbol.upper()
    ven = venue.upper()
    return Equity(
        instrument_id=InstrumentId.from_str(f"{sym}.{ven}"),
        raw_symbol=Symbol(sym),
        currency=USD,
        price_precision=2,
        price_increment=Price.from_str("0.01"),
        lot_size=Quantity.from_int(1),
        ts_event=0,
        ts_init=0,
    )


def month_bounds_utc_ns(year: int, month: int) -> tuple[int, int]:
    """Return ``(month_start_ns, month_end_ns)`` in UTC epoch nanoseconds."""
    start = datetime.datetime(year, month, 1, tzinfo=datetime.timezone.utc)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    else:
        end = datetime.datetime(year, month + 1, 1, tzinfo=datetime.timezone.utc)
    return dt_to_epoch_ns(start), dt_to_epoch_ns(end)


def filter_raw_bars_to_month(
    df: pd.DataFrame,
    *,
    month_start_ns: int,
    month_end_ns: int,
) -> tuple[pd.DataFrame, int]:
    """Filter raw bars to the half-open UTC window ``[month_start_ns, month_end_ns)``.

    Operates on raw open timestamps prior to the close shift in ``prepare_bars_df``.
    Returns ``(filtered_df, dropped_count)``.
    """
    if df.empty:
        return df, 0

    out = df.reset_index() if "timestamp" not in df.columns else df.copy()
    if "timestamp" not in out.columns:
        return df, 0

    ts = pd.to_datetime(out["timestamp"])
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize("UTC")
    else:
        ts = ts.dt.tz_convert("UTC")
    ts_ns = pd.DatetimeIndex(ts).as_unit("ns").asi8
    mask = (ts_ns >= month_start_ns) & (ts_ns < month_end_ns)
    dropped = int((~mask).sum())
    if dropped == 0:
        return df, 0
    return out.loc[mask].reset_index(drop=True), dropped


def prepare_bars_df(
    df: pd.DataFrame,
    bar_step: datetime.timedelta,
    *,
    price_precision: int = 2,
) -> pd.DataFrame:
    """Normalize raw Alpaca bars into a close-timestamped DataFrame for BarDataWrangler.

    - Converts timestamps to UTC, sorts ascending, and rejects duplicates.
    - Shifts timestamps forward by ``bar_step`` so ``ts_event == ts_init == close``.
    - Rounds OHLC columns to ``price_precision`` decimals.
    - Allocates writable float64 arrays to prevent pandas 3.0 Copy-on-Write
      ``ValueError: buffer source array is read-only`` inside Cython wranglers.
    """
    if df.empty:
        return pd.DataFrame(
            columns=list(_OHLC_COLS) + ["volume"],
            index=pd.DatetimeIndex([], tz="UTC", name="timestamp"),
        )

    out = df.reset_index() if "timestamp" not in df.columns else df.copy()
    missing = [c for c in _REQUIRED_BAR_COLS if c not in out.columns]
    if missing:
        raise ValueError(f"Raw bar DataFrame missing required columns: {missing}")

    ts = pd.to_datetime(out["timestamp"])
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize("UTC")
    else:
        ts = ts.dt.tz_convert("UTC")
    out["timestamp"] = ts
    out = out.sort_values("timestamp").reset_index(drop=True)

    dup_count = int(out["timestamp"].duplicated().sum())
    if dup_count > 0:
        raise ValueError(f"Raw bar DataFrame contains {dup_count} duplicate timestamp(s)")

    shifted_index = pd.DatetimeIndex(
        out["timestamp"] + pd.Timedelta(bar_step),
        name="timestamp",
    ).as_unit("ns")

    data: dict[str, np.ndarray] = {}
    for col in _OHLC_COLS:
        arr = np.round(out[col].to_numpy(dtype=np.float64, copy=True), price_precision)
        arr.setflags(write=True)
        data[col] = arr

    vol = out["volume"].to_numpy(dtype=np.float64, copy=True)
    vol.setflags(write=True)
    data["volume"] = vol

    return pd.DataFrame(data, index=shifted_index)


def _bars_from_prepared_df(
    bars_df: pd.DataFrame,
    bar_type: BarType,
    instrument: Instrument,
) -> list[Bar]:
    """Build Nautilus ``Bar`` objects via ``Bar.from_raw_arrays_to_list``.

    Avoids ``BarDataWrangler.process`` failing with
    ``ValueError: buffer source array is read-only`` under pandas >= 3.0 Copy-on-Write.
    Sets ``ts_event == ts_init == close`` (matching ``time_bars_timestamp_on_close=True``).
    """
    ts_index = pd.DatetimeIndex(bars_df.index)
    if ts_index.tz is None:
        ts_index = ts_index.tz_localize("UTC")
    else:
        ts_index = ts_index.tz_convert("UTC")
    ts_ns = np.ascontiguousarray(ts_index.as_unit("ns").asi8.astype(np.uint64, copy=True))
    ts_ns.setflags(write=True)

    def _col(name: str) -> np.ndarray:
        arr = np.ascontiguousarray(bars_df[name].to_numpy(dtype=np.float64, copy=True))
        arr.setflags(write=True)
        return arr

    return Bar.from_raw_arrays_to_list(
        bar_type=bar_type,
        price_prec=instrument.price_precision,
        size_prec=instrument.size_precision,
        opens=_col("open"),
        highs=_col("high"),
        lows=_col("low"),
        closes=_col("close"),
        volumes=_col("volume"),
        ts_events=ts_ns,
        ts_inits=ts_ns,
    )


def expected_bar_summary(
    bars_df: pd.DataFrame,
) -> tuple[int, datetime.datetime, datetime.datetime, int, int]:
    """Return ``(count, first_naive_utc, last_naive_utc, first_ns, last_ns)``."""
    count = len(bars_df)
    if count == 0:
        raise ValueError("Cannot summarize an empty bars DataFrame")
    ts_idx = pd.DatetimeIndex(bars_df.index)
    if ts_idx.tz is None:
        ts_idx = ts_idx.tz_localize("UTC")
    else:
        ts_idx = ts_idx.tz_convert("UTC")
    ts_ns = ts_idx.as_unit("ns").asi8
    first_ns = int(ts_ns[0])
    last_ns = int(ts_ns[-1])
    first_dt = epoch_ns_to_naive_utc(first_ns)
    last_dt = epoch_ns_to_naive_utc(last_ns)
    return count, first_dt, last_dt, first_ns, last_ns


def parse_catalog_interval_ns(filename: str) -> tuple[int, int] | None:
    """Parse a Nautilus catalog parquet interval filename into ``(start_ns, end_ns)``."""
    m = _CATALOG_INTERVAL_RE.match(filename)
    if not m:
        return None
    s_dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H-%M-%S").replace(
        tzinfo=datetime.timezone.utc
    )
    e_dt = datetime.datetime.strptime(m.group(3), "%Y-%m-%dT%H-%M-%S").replace(
        tzinfo=datetime.timezone.utc
    )
    s_ns = dt_to_epoch_ns(s_dt) + int(m.group(2))
    e_ns = dt_to_epoch_ns(e_dt) + int(m.group(4))
    return s_ns, e_ns


def catalog_file_covered_months(
    filename: str,
    bar_step: datetime.timedelta,
) -> list[tuple[int, int]] | None:
    """Return sorted ``(year, month)`` pairs covered by a close-shifted catalog file.

    Subtracts ``bar_step`` from both interval endpoints to map close timestamps back
    to raw open timestamps before enumerating calendar months.
    """
    parsed = parse_catalog_interval_ns(filename)
    if parsed is None:
        return None
    bar_step_ns = int(bar_step.total_seconds() * 1_000_000_000)
    start_open_ns = parsed[0] - bar_step_ns
    end_open_ns = parsed[1] - bar_step_ns
    if end_open_ns < start_open_ns:
        return None
    s_dt = epoch_ns_to_naive_utc(start_open_ns)
    e_dt = epoch_ns_to_naive_utc(end_open_ns)
    months: list[tuple[int, int]] = []
    cur_y, cur_m = s_dt.year, s_dt.month
    end_ym = (e_dt.year, e_dt.month)
    while (cur_y, cur_m) <= end_ym:
        months.append((cur_y, cur_m))
        if cur_m == 12:
            cur_y += 1
            cur_m = 1
        else:
            cur_m += 1
    return months


def parse_spanning_filenames_from_error(error_message: str | None) -> list[str]:
    """Extract parquet filenames from a cross-month spanning catalog error message."""
    if not error_message:
        return []
    lower = error_message.lower()
    idx = lower.find(_SPANNING_ERROR_PREFIX)
    if idx < 0:
        return []
    tail = error_message[idx + len(_SPANNING_ERROR_PREFIX) :].strip()
    if not tail:
        return []
    return [part.strip() for part in tail.split(",") if part.strip().endswith(".parquet")]


def find_month_catalog_files(
    bar_dir: Path,
    *,
    expected_first_ns: int,
    expected_last_ns: int,
    month_start_ns: int,
    month_end_ns: int,
    bar_step_ns: int,
) -> tuple[list[Path], list[Path]]:
    """Classify catalog parquet files matching a target month.

    Returns ``(in_month_files, cross_month_files)``.
    The close-shifted UTC window for a calendar month is
    ``[month_start_ns + bar_step_ns, month_end_ns]`` so adjacent months are disjoint
    even when a raw bar sits at ``23:59:00`` UTC on the last day of a month.
    """
    if not bar_dir.is_dir():
        return [], []

    window_start_ns = month_start_ns + bar_step_ns
    window_end_ns = month_end_ns

    in_month: list[Path] = []
    cross_month: list[Path] = []

    for entry in sorted(bar_dir.iterdir()):
        if not entry.is_file() or entry.suffix != ".parquet":
            continue
        parsed = parse_catalog_interval_ns(entry.name)
        if parsed is None:
            continue
        file_start_ns, file_end_ns = parsed

        # Strictly contained within this month's close-shifted window
        if file_start_ns >= window_start_ns and file_end_ns <= window_end_ns:
            in_month.append(entry)
            continue

        # Overlaps the expected bars while extending outside this month's window
        if file_start_ns <= expected_last_ns and file_end_ns >= expected_first_ns:
            cross_month.append(entry)

    return in_month, cross_month


def inspect_catalog_files(
    files: Sequence[Path],
) -> tuple[int, datetime.datetime | None, datetime.datetime | None]:
    """Read only ``ts_event`` and metadata row counts from catalog parquet files."""
    total_rows = 0
    min_ns: int | None = None
    max_ns: int | None = None

    for path in files:
        pf = pq.ParquetFile(path)
        num_rows = pf.metadata.num_rows
        total_rows += num_rows
        if num_rows == 0:
            continue
        col = pf.read(columns=["ts_event"])["ts_event"]
        mm = pc.min_max(col).as_py()  # type: ignore[attr-defined]
        f_min = mm.get("min")
        f_max = mm.get("max")
        if f_min is not None:
            f_min_int = int(f_min)
            min_ns = f_min_int if min_ns is None else min(min_ns, f_min_int)
        if f_max is not None:
            f_max_int = int(f_max)
            max_ns = f_max_int if max_ns is None else max(max_ns, f_max_int)

    first_dt = epoch_ns_to_naive_utc(min_ns) if min_ns is not None else None
    last_dt = epoch_ns_to_naive_utc(max_ns) if max_ns is not None else None
    return total_rows, first_dt, last_dt


def compare_bar_summaries(
    *,
    raw_count: int,
    raw_first: datetime.datetime,
    raw_last: datetime.datetime,
    catalog_count: int,
    catalog_first: datetime.datetime | None,
    catalog_last: datetime.datetime | None,
) -> tuple[bool, str | None]:
    """Compare strictly bar count, first bar timestamp, and last bar timestamp."""
    reasons: list[str] = []
    if raw_count != catalog_count:
        reasons.append(
            f"bar_count mismatch: raw={raw_count} vs catalog={catalog_count}"
        )
    if raw_first != catalog_first:
        reasons.append(
            f"first_bar_at mismatch: raw={raw_first} vs catalog={catalog_first}"
        )
    if raw_last != catalog_last:
        reasons.append(
            f"last_bar_at mismatch: raw={raw_last} vs catalog={catalog_last}"
        )
    if reasons:
        return False, "; ".join(reasons)
    return True, None


class CatalogDataTransformer:
    def __init__(self, catalog_path: Path):
        self._catalog_path = Path(catalog_path)
        self._catalog = ParquetDataCatalog(self._catalog_path)

    @property
    def catalog_path(self) -> Path:
        return self._catalog_path

    def bar_dir(self, bar_type: BarType) -> Path:
        return self._catalog_path / "data" / "bar" / str(bar_type)

    def equity_dir(self, instrument: Instrument) -> Path:
        return self._catalog_path / "data" / "equity" / str(instrument.id)

    def has_instrument(self, instrument: Instrument) -> bool:
        eq_dir = self.equity_dir(instrument)
        if not eq_dir.is_dir():
            return False
        return any(p.suffix == ".parquet" and p.is_file() for p in eq_dir.iterdir())

    def ensure_instrument(self, instrument: Instrument) -> None:
        if not self.has_instrument(instrument):
            self._catalog.write_data([instrument])

    def transfer(
        self,
        df: pd.DataFrame,
        bar_type: BarType,
        instrument: Instrument,
    ) -> None:
        """Legacy helper: transform a 1-minute raw DataFrame and write to catalog."""
        bars_df = prepare_bars_df(df, datetime.timedelta(minutes=1))
        bars = _bars_from_prepared_df(bars_df, bar_type, instrument)
        self.ensure_instrument(instrument)
        self._catalog.write_data(bars)

    def transform_and_audit_month(
        self,
        df: pd.DataFrame,
        *,
        year: int,
        month: int,
        bar_type: BarType,
        instrument: Instrument,
        bar_step: datetime.timedelta,
        dry_run: bool = False,
    ) -> MonthTransformOutcome:
        """Transform a single audited monthly raw DataFrame, auditing/replacing if present."""
        if df.empty:
            return MonthTransformOutcome(status="skipped_empty", raw_bar_count=0)

        month_start_ns, month_end_ns = month_bounds_utc_ns(year, month)
        filtered_df, dropped_count = filter_raw_bars_to_month(
            df,
            month_start_ns=month_start_ns,
            month_end_ns=month_end_ns,
        )
        if dropped_count > 0:
            logger.warning(
                "Dropped {} out-of-window raw bar(s) outside {:04d}-{:02d} UTC [month_start, month_end) for {}",
                dropped_count,
                year,
                month,
                bar_type,
            )
        if filtered_df.empty:
            return MonthTransformOutcome(status="skipped_empty", raw_bar_count=0)

        bars_df = prepare_bars_df(filtered_df, bar_step)
        raw_count, raw_first, raw_last, first_ns, last_ns = expected_bar_summary(bars_df)
        bar_step_ns = int(bar_step.total_seconds() * 1_000_000_000)

        target_bar_dir = self.bar_dir(bar_type)
        in_month_files, cross_month_files = find_month_catalog_files(
            target_bar_dir,
            expected_first_ns=first_ns,
            expected_last_ns=last_ns,
            month_start_ns=month_start_ns,
            month_end_ns=month_end_ns,
            bar_step_ns=bar_step_ns,
        )

        # Cross-month spanning file guard: never delete data belonging to another month
        if cross_month_files:
            names = ", ".join(p.name for p in cross_month_files)
            return MonthTransformOutcome(
                status="failed",
                catalog_file_path=str(cross_month_files[0]),
                raw_bar_count=raw_count,
                raw_first_bar_at=raw_first,
                raw_last_bar_at=raw_last,
                error_message=(
                    f"Existing catalog file(s) span outside month window: {names}"
                ),
            )

        if in_month_files:
            cat_count, cat_first, cat_last = inspect_catalog_files(in_month_files)
            is_match, reason = compare_bar_summaries(
                raw_count=raw_count,
                raw_first=raw_first,
                raw_last=raw_last,
                catalog_count=cat_count,
                catalog_first=cat_first,
                catalog_last=cat_last,
            )
            existing_path_str = (
                str(in_month_files[0])
                if len(in_month_files) == 1
                else ";".join(str(p) for p in in_month_files)
            )
            if is_match:
                return MonthTransformOutcome(
                    status="audited_match",
                    catalog_file_path=existing_path_str,
                    raw_bar_count=raw_count,
                    raw_first_bar_at=raw_first,
                    raw_last_bar_at=raw_last,
                    catalog_bar_count=cat_count,
                    catalog_first_bar_at=cat_first,
                    catalog_last_bar_at=cat_last,
                )

            logger.warning(
                "Catalog mismatch for {} {:04d}-{:02d} ({}); {} old file(s)",
                bar_type,
                year,
                month,
                reason,
                "would replace" if dry_run else "replacing",
            )
            if dry_run:
                return MonthTransformOutcome(
                    status="replaced",
                    catalog_file_path=existing_path_str,
                    raw_bar_count=raw_count,
                    raw_first_bar_at=raw_first,
                    raw_last_bar_at=raw_last,
                    catalog_bar_count=cat_count,
                    catalog_first_bar_at=cat_first,
                    catalog_last_bar_at=cat_last,
                    mismatch_reason=reason,
                )

            bars = _bars_from_prepared_df(bars_df, bar_type, instrument)

            backups: list[tuple[Path, Path]] = []
            try:
                for old_file in in_month_files:
                    backup_path = old_file.with_suffix(old_file.suffix + ".bak")
                    old_file.rename(backup_path)
                    backups.append((old_file, backup_path))
                self.ensure_instrument(instrument)
                self._catalog.write_data(bars)
            except Exception:
                for orig_path, backup_path in backups:
                    if backup_path.exists() and not orig_path.exists():
                        backup_path.rename(orig_path)
                raise
            else:
                for _, backup_path in backups:
                    backup_path.unlink(missing_ok=True)

            written_files, _ = find_month_catalog_files(
                target_bar_dir,
                expected_first_ns=first_ns,
                expected_last_ns=last_ns,
                month_start_ns=month_start_ns,
                month_end_ns=month_end_ns,
                bar_step_ns=bar_step_ns,
            )
            written_path_str = str(written_files[0]) if written_files else None
            if written_files:
                post_count, post_first, post_last = inspect_catalog_files(written_files)
            else:
                post_count, post_first, post_last = raw_count, raw_first, raw_last
            return MonthTransformOutcome(
                status="replaced",
                catalog_file_path=written_path_str,
                raw_bar_count=raw_count,
                raw_first_bar_at=raw_first,
                raw_last_bar_at=raw_last,
                catalog_bar_count=post_count,
                catalog_first_bar_at=post_first,
                catalog_last_bar_at=post_last,
                mismatch_reason=reason,
            )

        # No existing catalog files for this month -> fresh transform
        if dry_run:
            return MonthTransformOutcome(
                status="transformed",
                raw_bar_count=raw_count,
                raw_first_bar_at=raw_first,
                raw_last_bar_at=raw_last,
            )

        bars = _bars_from_prepared_df(bars_df, bar_type, instrument)
        self.ensure_instrument(instrument)
        self._catalog.write_data(bars)

        written_files, _ = find_month_catalog_files(
            target_bar_dir,
            expected_first_ns=first_ns,
            expected_last_ns=last_ns,
            month_start_ns=month_start_ns,
            month_end_ns=month_end_ns,
            bar_step_ns=bar_step_ns,
        )
        written_path_str = str(written_files[0]) if written_files else None
        return MonthTransformOutcome(
            status="transformed",
            catalog_file_path=written_path_str,
            raw_bar_count=raw_count,
            raw_first_bar_at=raw_first,
            raw_last_bar_at=raw_last,
            catalog_bar_count=raw_count,
            catalog_first_bar_at=raw_first,
            catalog_last_bar_at=raw_last,
        )
