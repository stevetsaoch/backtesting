"""Parquet-only footer discovery, cached month inspection, and sidecar reading."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from gui.models import (
    SUMMARY_SESSIONS,
    SUMMARY_TIMEFRAMES,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummaryTimeframe,
)
from gui.summary.registry import BASE_SUMMARY_COLUMNS, MONTH_FILE_RE

# Process-level cache keyed by (file_path_str, mtime_ns, file_size_bytes)
_MONTH_DETAIL_CACHE: dict[tuple[str, int, int], SummaryMonthDetail] = {}
_MONTH_SYMBOLS_CACHE: dict[tuple[str, int, int], tuple[str, ...]] = {}


def clear_summary_caches() -> None:
    """Clear in-process caches for month details and symbol lists."""
    _MONTH_DETAIL_CACHE.clear()
    _MONTH_SYMBOLS_CACHE.clear()


def is_numeric_arrow_type(arrow_type: pa.DataType) -> bool:
    """Return True when ``arrow_type`` is integer, floating, or decimal."""
    return bool(
        pa.types.is_integer(arrow_type)
        or pa.types.is_floating(arrow_type)
        or pa.types.is_decimal(arrow_type)
    )


def discover_extra_numeric_columns(schema: pa.Schema) -> list[str]:
    """Return sorted numeric columns present in ``schema`` beyond base summary columns."""
    extras: list[str] = []
    for field in schema:
        if field.name not in BASE_SUMMARY_COLUMNS and is_numeric_arrow_type(field.type):
            extras.append(field.name)
    return sorted(extras)


def sidecar_path(
    summary_dir: Path,
    timeframe: SummaryTimeframe,
    month_key: str,
) -> Path | None:
    """Return optional pre-computed sidecar Parquet path if present on disk.

    Future derived indicator jobs can write ``summary/indicators_1Day/YYYY-MM.parquet``
    or ``summary/indicators_1Hour/YYYY-MM.parquet`` without altering base OHLCV files.
    """
    candidate = summary_dir / f"indicators_{timeframe}" / f"{month_key}.parquet"
    return candidate if candidate.is_file() else None


def read_month_with_sidecar(
    summary_dir: Path,
    meta: SummaryMonthMeta,
    *,
    columns: Sequence[str] | None,
    filters: list[tuple[str, str, object]] | None,
) -> tuple[pd.DataFrame, list[str]]:
    """Read a monthly Parquet slice and left-join optional sidecar numeric columns."""
    schema = pq.read_schema(meta.file_path)
    extra_cols = discover_extra_numeric_columns(schema)
    if columns is None:
        read_cols = list(schema.names)
    else:
        wanted = list(dict.fromkeys([*columns, *extra_cols]))
        read_cols = [c for c in wanted if c in schema.names]

    table = pq.read_table(meta.file_path, columns=read_cols, filters=filters)
    df = table.to_pandas()

    sidecar = sidecar_path(summary_dir, meta.timeframe, meta.month_key)
    if sidecar is not None and not df.empty:
        try:
            sc_schema = pq.read_schema(sidecar)
            sc_extras = discover_extra_numeric_columns(sc_schema)
            join_keys = (
                ["symbol", "date", "session"]
                if meta.timeframe == "1Day"
                else ["symbol", "started_at_et", "session"]
            )
            if (
                sc_extras
                and all(k in sc_schema.names for k in join_keys)
                and all(k in df.columns for k in join_keys)
            ):
                sc_filters: list[tuple[str, str, object]] | None = None
                if filters:
                    sc_filters = [f for f in filters if f[0] in sc_schema.names] or None
                sc_table = pq.read_table(
                    sidecar,
                    columns=[*join_keys, *sc_extras],
                    filters=sc_filters,
                )
                sc_df = sc_table.to_pandas()
                if not sc_df.empty:
                    df = df.merge(sc_df, on=join_keys, how="left", suffixes=("", "_sc"))
                    for col in sc_extras:
                        if col not in extra_cols:
                            extra_cols.append(col)
        except (OSError, pa.ArrowException, ValueError) as exc:
            logger.warning("Failed joining sidecar {}: {}", sidecar, exc)

    return df, sorted(set(extra_cols))


def discover_summary_months(
    summary_dir: Path | str,
    timeframe: SummaryTimeframe | None = None,
) -> list[SummaryMonthMeta]:
    """Scan ``summary_dir/{1Day,1Hour}/*.parquet`` using fast Parquet footer reads."""
    root = Path(summary_dir)
    if not root.is_dir():
        return []

    timeframes: tuple[SummaryTimeframe, ...] = (
        (timeframe,) if timeframe is not None else SUMMARY_TIMEFRAMES
    )
    results: list[SummaryMonthMeta] = []

    for tf in timeframes:
        tf_dir = root / tf
        if not tf_dir.is_dir():
            continue
        for path in sorted(tf_dir.glob("*.parquet")):
            match = MONTH_FILE_RE.match(path.name)
            if match is None:
                continue
            year = int(match.group(1))
            month = int(match.group(2))
            if month < 1 or month > 12:
                continue
            try:
                stat = path.stat()
                meta = pq.read_metadata(path)
                row_count = int(meta.num_rows)
            except (OSError, pa.ArrowException) as exc:
                logger.warning("Skipping unreadable summary Parquet {}: {}", path, exc)
                continue
            results.append(
                SummaryMonthMeta(
                    timeframe=tf,
                    year=year,
                    month=month,
                    month_key=f"{year:04d}-{month:02d}",
                    file_path=path,
                    file_size_bytes=int(stat.st_size),
                    row_count=row_count,
                    mtime_ns=int(stat.st_mtime_ns),
                )
            )

    results.sort(key=lambda m: (m.timeframe, m.year, m.month))
    return results


def inspect_summary_month(
    meta: SummaryMonthMeta,
    *,
    force_refresh: bool = False,
) -> SummaryMonthDetail:
    """Inspect a monthly Parquet file for exact unique symbol & session counts."""
    cache_key = (str(meta.file_path), meta.mtime_ns, meta.file_size_bytes)
    if not force_refresh and cache_key in _MONTH_DETAIL_CACHE:
        return _MONTH_DETAIL_CACHE[cache_key]

    schema = pq.read_schema(meta.file_path)
    extra_cols = discover_extra_numeric_columns(schema)
    available_cols = [c for c in ("symbol", "session", "date") if c in schema.names]
    table = pq.read_table(meta.file_path, columns=available_cols)
    df = table.to_pandas()

    unique_symbols = 0
    if "symbol" in df.columns and not df.empty:
        sym_tuple = tuple(sorted(str(v) for v in df["symbol"].dropna().unique()))
        unique_symbols = len(sym_tuple)
        _MONTH_SYMBOLS_CACHE[cache_key] = sym_tuple
    else:
        _MONTH_SYMBOLS_CACHE[cache_key] = ()

    session_counts: dict[str, int] = {s: 0 for s in SUMMARY_SESSIONS}
    if "session" in df.columns and not df.empty:
        for val, cnt in df["session"].value_counts().items():
            if val is not None:
                session_counts[str(val)] = int(cnt)

    date_min: str | None = None
    date_max: str | None = None
    if "date" in df.columns and not df.empty:
        non_null_dates = df["date"].dropna()
        if not non_null_dates.empty:
            date_min = str(non_null_dates.min())
            date_max = str(non_null_dates.max())

    detail = SummaryMonthDetail(
        timeframe=meta.timeframe,
        month_key=meta.month_key,
        unique_symbols=unique_symbols,
        session_counts=session_counts,
        date_min=date_min,
        date_max=date_max,
        extra_columns=extra_cols,
    )
    _MONTH_DETAIL_CACHE[cache_key] = detail
    return detail


def inspect_all_summary_months(
    metas: Sequence[SummaryMonthMeta],
    *,
    force_refresh: bool = False,
) -> dict[tuple[SummaryTimeframe, str], SummaryMonthDetail]:
    """Run cached deep inspection across all provided monthly Parquet files."""
    out: dict[tuple[SummaryTimeframe, str], SummaryMonthDetail] = {}
    for meta in metas:
        try:
            out[(meta.timeframe, meta.month_key)] = inspect_summary_month(
                meta, force_refresh=force_refresh
            )
        except (OSError, pa.ArrowException) as exc:
            logger.warning("Deep inspect failed for {}: {}", meta.file_path, exc)
    return out


def list_symbols_for_months(metas: Sequence[SummaryMonthMeta]) -> list[str]:
    """Return sorted unique symbols across the given monthly Parquet files."""
    symbols: set[str] = set()
    for meta in metas:
        cache_key = (str(meta.file_path), meta.mtime_ns, meta.file_size_bytes)
        cached = _MONTH_SYMBOLS_CACHE.get(cache_key)
        if cached is not None:
            symbols.update(cached)
            continue
        try:
            table = pq.read_table(meta.file_path, columns=["symbol"])
            if table.num_rows > 0:
                sym_series = table.to_pandas()["symbol"].dropna()
                sym_tuple = tuple(sorted(str(v) for v in sym_series.unique()))
            else:
                sym_tuple = ()
            _MONTH_SYMBOLS_CACHE[cache_key] = sym_tuple
            symbols.update(sym_tuple)
        except (OSError, pa.ArrowException) as exc:
            logger.warning("Symbol scan failed for {}: {}", meta.file_path, exc)
    return sorted(symbols)


def select_month_range(
    metas: Sequence[SummaryMonthMeta],
    start_month: str | None,
    end_month: str | None,
) -> list[SummaryMonthMeta]:
    """Filter and sort ``metas`` to those within ``[start_month, end_month]``."""
    selected = [
        m
        for m in metas
        if (start_month is None or m.month_key >= start_month)
        and (end_month is None or m.month_key <= end_month)
    ]
    selected.sort(key=lambda m: (m.year, m.month))
    return selected
