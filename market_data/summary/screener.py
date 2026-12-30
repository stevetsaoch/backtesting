"""Pure-Python summary Parquet discovery, streaming aggregation, and screening engine."""

from __future__ import annotations

import csv
import datetime
import io
import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from market_data.summary.screener_models import (
    SUMMARY_SESSIONS,
    SUMMARY_TIMEFRAMES,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummarySession,
    SummaryTimeframe,
)
from market_data.summary.screener_registry import (
    BASE_SUMMARY_COLUMNS,
    FILTER_OPERATORS,
    MONTH_FILE_RE,
    SCREENER_CORE_COLUMNS,
    SCREENER_METRIC_MAP,
    SCREENER_METRIC_REGISTRY,
    format_bound,
)
from market_data.summary.screeners.protocol import ScreenerContext
from market_data.summary.screeners.registry import (
    get_screener,
    list_custom_metrics,
)
from market_data.summary.timeframes import (
    get_timeframe_spec,
    normalize_summary_timeframe,
)
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    MarketTimezoneInfo,
    normalize_market_timezone,
    resolve_market_timezone,
    slug_to_timezone,
    timezone_to_slug,
)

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


def _normalize_legacy_local_columns(df: pd.DataFrame) -> pd.DataFrame:
    """In-memory compatibility alias mapping legacy ``*_et`` columns to ``*_local``."""
    renames: dict[str, str] = {}
    if "started_at_local" not in df.columns and "started_at_et" in df.columns:
        renames["started_at_et"] = "started_at_local"
    if "ended_at_local" not in df.columns and "ended_at_et" in df.columns:
        renames["ended_at_et"] = "ended_at_local"
    return df.rename(columns=renames) if renames else df


def sidecar_path(
    summary_dir: Path,
    timeframe: SummaryTimeframe,
    month_key: str,
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> Path | None:
    """Return optional pre-computed sidecar Parquet path if present on disk.

    Primary layout: ``<summary_dir>/<tz_slug>/indicators_<timeframe>/<YYYY>-<MM>.parquet``.
    Falls back to legacy flat ``<summary_dir>/indicators_<timeframe>/<YYYY>-<MM>.parquet``
    when ``timezone`` is ``America/New_York``.
    """
    tz_name = normalize_market_timezone(timezone)
    tz_slug = timezone_to_slug(tz_name)
    primary = summary_dir / tz_slug / f"indicators_{timeframe}" / f"{month_key}.parquet"
    if primary.is_file():
        return primary
    if tz_name == DEFAULT_MARKET_TIMEZONE:
        legacy = summary_dir / f"indicators_{timeframe}" / f"{month_key}.parquet"
        if legacy.is_file():
            return legacy
    return None


def read_month_with_sidecar(
    summary_dir: Path,
    meta: SummaryMonthMeta,
    *,
    columns: Sequence[str] | None,
    filters: list[tuple[str, str, object]] | None,
) -> tuple[pd.DataFrame, list[str]]:
    """Read a monthly Parquet slice, normalize legacy columns, and left-join optional sidecars."""
    schema = pq.read_schema(meta.file_path)
    extra_cols = discover_extra_numeric_columns(schema)
    spec = get_timeframe_spec(meta.timeframe)
    if columns is None:
        read_cols = list(schema.names)
    else:
        wanted_list = [*columns, *spec.sidecar_join_keys, *extra_cols]
        # Ensure legacy *_et columns are also read if *_local was requested on an old Parquet.
        if "started_at_local" in wanted_list and "started_at_et" in schema.names:
            wanted_list.append("started_at_et")
        if "ended_at_local" in wanted_list and "ended_at_et" in schema.names:
            wanted_list.append("ended_at_et")
        wanted = list(dict.fromkeys(wanted_list))
        read_cols = [c for c in wanted if c in schema.names]

    table = pq.read_table(meta.file_path, columns=read_cols, filters=filters)
    df = _normalize_legacy_local_columns(table.to_pandas())

    sidecar = sidecar_path(
        summary_dir, meta.timeframe, meta.month_key, timezone=meta.timezone
    )
    if sidecar is not None and not df.empty:
        try:
            sc_schema = pq.read_schema(sidecar)
            sc_extras = discover_extra_numeric_columns(sc_schema)
            preferred_keys = list(spec.sidecar_join_keys)
            join_keys: list[str] | None = None
            sc_rename_for_join: dict[str, str] = {}

            if all(k in sc_schema.names for k in preferred_keys) and all(
                k in df.columns for k in preferred_keys
            ):
                join_keys = preferred_keys
            elif spec.kind in ("subminute", "intraday"):
                # Fallback for legacy sidecars lacking started_at_utc
                if "started_at_local" in sc_schema.names and "started_at_local" in df.columns:
                    join_keys = ["symbol", "started_at_local", "session"]
                elif "started_at_et" in sc_schema.names and "started_at_local" in df.columns:
                    join_keys = ["symbol", "started_at_local", "session"]
                    sc_rename_for_join = {"started_at_et": "started_at_local"}

            if sc_extras and join_keys is not None:
                sc_read_keys = [
                    "started_at_et"
                    if (k == "started_at_local" and "started_at_et" in sc_rename_for_join)
                    else k
                    for k in join_keys
                ]
                sc_filters: list[tuple[str, str, object]] | None = None
                if filters:
                    sc_filters = [f for f in filters if f[0] in sc_schema.names] or None
                sc_table = pq.read_table(
                    sidecar,
                    columns=[*sc_read_keys, *sc_extras],
                    filters=sc_filters,
                )
                sc_df = sc_table.to_pandas()
                if sc_rename_for_join:
                    sc_df = sc_df.rename(columns=sc_rename_for_join)
                if not sc_df.empty:
                    df = df.merge(sc_df, on=join_keys, how="left", suffixes=("", "_sc"))
                    for col in sc_extras:
                        if col not in extra_cols:
                            extra_cols.append(col)
        except (OSError, pa.ArrowException, ValueError) as exc:
            logger.warning("Failed joining sidecar {}: {}", sidecar, exc)

    return df, sorted(set(extra_cols))


def _dir_has_summary_parquets(directory: Path) -> bool:
    for tf in SUMMARY_TIMEFRAMES:
        tf_dir = directory / tf
        if tf_dir.is_dir():
            for path in tf_dir.glob("*.parquet"):
                if MONTH_FILE_RE.match(path.name) is not None:
                    return True
    return False


def discover_summary_timezones(summary_dir: Path | str) -> list[MarketTimezoneInfo]:
    """Discover available market timezone folders under ``summary_dir``.

    Scans ``<summary_dir>/<tz_slug>/`` folders whose slug resolves to a valid IANA
    timezone and contains at least one summary Parquet file. Falls back gracefully
    to ``America/New_York`` if legacy flat ``<summary_dir>/<timeframe>/*.parquet``
    files exist directly under ``summary_dir``.
    """
    root = Path(summary_dir)
    if not root.is_dir():
        return []

    found: dict[str, MarketTimezoneInfo] = {}
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.name in SUMMARY_TIMEFRAMES or child.name.startswith("indicators_"):
            continue
        try:
            iana = slug_to_timezone(child.name)
        except ValueError:
            continue
        if _dir_has_summary_parquets(child):
            info = resolve_market_timezone(iana)
            found[info.iana_name] = info

    if DEFAULT_MARKET_TIMEZONE not in found and _dir_has_summary_parquets(root):
        info = resolve_market_timezone(DEFAULT_MARKET_TIMEZONE)
        found[info.iana_name] = info

    return sorted(
        found.values(),
        key=lambda info: (0 if info.iana_name == DEFAULT_MARKET_TIMEZONE else 1, info.slug),
    )


def discover_summary_months(
    summary_dir: Path | str,
    timeframe: SummaryTimeframe | str | None = None,
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> list[SummaryMonthMeta]:
    """Scan ``<summary_dir>/<tz_slug>/<timeframe>/*.parquet`` using fast Parquet footer reads.

    Falls back to legacy flat ``<summary_dir>/<timeframe>/*.parquet`` when ``timezone``
    is ``America/New_York`` and ``<summary_dir>/new_york/<timeframe>`` does not exist.
    """
    root = Path(summary_dir)
    if not root.is_dir():
        return []

    tz_name = normalize_market_timezone(timezone)
    tz_slug = timezone_to_slug(tz_name)

    timeframes: tuple[SummaryTimeframe, ...] = (
        (normalize_summary_timeframe(timeframe),)
        if timeframe is not None
        else SUMMARY_TIMEFRAMES
    )
    results: list[SummaryMonthMeta] = []

    for tf in timeframes:
        tf_dir = root / tz_slug / tf
        if not tf_dir.is_dir():
            if tz_name == DEFAULT_MARKET_TIMEZONE and (root / tf).is_dir():
                tf_dir = root / tf
            else:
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
                    timezone=tz_name,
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

    tf_order = {tf: idx for idx, tf in enumerate(SUMMARY_TIMEFRAMES)}
    results.sort(key=lambda m: (tf_order.get(m.timeframe, 999), m.year, m.month))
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
        timezone=meta.timezone,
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


@dataclass
class _SymbolAccumulator:
    first_ts: pd.Timestamp
    first_open: float
    last_ts: pd.Timestamp
    last_close: float
    sum_close: float
    sum_dollar_volume: float
    sum_volume: float
    sum_trade_count: float
    sum_bar_count: float
    sum_range_pct: float
    active_days: int
    active_bars: int
    extra_sums: dict[str, float]
    extra_counts: dict[str, int]


def _effective_month_bounds(
    start_month: str | None,
    end_month: str | None,
    start_date: datetime.date | None,
    end_date: datetime.date | None,
) -> tuple[str | None, str | None]:
    """Combine optional ``YYYY-MM`` bounds with optional exact date bounds."""
    eff_start = start_month
    if start_date is not None:
        date_start_month = f"{start_date.year:04d}-{start_date.month:02d}"
        eff_start = (
            max(eff_start, date_start_month)
            if eff_start is not None
            else date_start_month
        )

    eff_end = end_month
    if end_date is not None:
        date_end_month = f"{end_date.year:04d}-{end_date.month:02d}"
        eff_end = (
            min(eff_end, date_end_month)
            if eff_end is not None
            else date_end_month
        )

    return eff_start, eff_end


def _apply_custom_metric_plugins(
    rows: list[ScreenerSymbolRow],
    all_extra_metrics: set[str],
) -> list[ScreenerSymbolRow]:
    """Compute registered ``CustomMetricPlugin`` values and merge finite floats."""
    custom_metrics = list_custom_metrics()
    if not custom_metrics or not rows:
        return rows

    per_symbol_updates: dict[str, dict[str, float]] = {}
    for plugin in custom_metrics:
        all_extra_metrics.add(plugin.key)
        computed = plugin.compute(rows)
        for sym, raw_val in computed.items():
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val):
                continue
            per_symbol_updates.setdefault(sym, {})[plugin.key] = val

    if not per_symbol_updates:
        return rows

    updated_rows: list[ScreenerSymbolRow] = []
    for row in rows:
        additions = per_symbol_updates.get(row.symbol)
        if not additions:
            updated_rows.append(row)
            continue
        merged_extras = {**row.extra_metrics, **additions}
        updated_rows.append(row.model_copy(update={"extra_metrics": merged_extras}))
    return updated_rows


def aggregate_screener_universe(
    summary_dir: Path | str,
    timeframe: SummaryTimeframe,
    start_month: str | None,
    end_month: str | None,
    sessions: Sequence[SummarySession],
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    symbols: Collection[str] | None = None,
    include_custom_metrics: bool = True,
) -> tuple[list[ScreenerSymbolRow], list[str]]:
    """Stream monthly summary Parquets into compact per-symbol screener stats.

    Because each ET calendar month file contains a disjoint set of ``date`` values,
    per-file ``nunique(date)`` sums cleanly across months without holding raw rows
    in memory—keeping peak RAM small even for 10,000 symbols on ``1Hour``.

    When ``start_date`` / ``end_date`` are provided, only overlapping ``YYYY-MM``
    files are opened and exact row-level date predicates are pushed down to PyArrow.
    When ``symbols`` is provided, symbol pushdown filters rows during Parquet reads.
    """
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError(
            f"start_date ({start_date.isoformat()}) must be <= end_date ({end_date.isoformat()})."
        )

    active_sessions = [s for s in sessions if s in SUMMARY_SESSIONS]
    if not active_sessions:
        return [], []

    symbol_whitelist: list[str] | None = None
    if symbols is not None:
        symbol_whitelist = sorted({str(s) for s in symbols})
        if not symbol_whitelist:
            return [], []

    eff_start_month, eff_end_month = _effective_month_bounds(
        start_month, end_month, start_date, end_date
    )
    if (
        eff_start_month is not None
        and eff_end_month is not None
        and eff_start_month > eff_end_month
    ):
        return [], []

    root = Path(summary_dir)
    tz_name = normalize_market_timezone(timezone)
    all_metas = discover_summary_months(root, timeframe=timeframe, timezone=tz_name)
    metas = select_month_range(all_metas, eff_start_month, eff_end_month)
    if not metas:
        return [], []

    filters: list[tuple[str, str, object]] = [("session", "in", active_sessions)]
    if start_date is not None:
        filters.append(("date", ">=", start_date))
    if end_date is not None:
        filters.append(("date", "<=", end_date))
    if symbol_whitelist is not None:
        filters.append(("symbol", "in", symbol_whitelist))

    accumulators: dict[str, _SymbolAccumulator] = {}
    all_extra_metrics: set[str] = set()

    for meta in metas:
        try:
            df, extra_cols = read_month_with_sidecar(
                root,
                meta,
                columns=SCREENER_CORE_COLUMNS,
                filters=filters,
            )
        except (OSError, pa.ArrowException) as exc:
            logger.warning("Screener skipped unreadable file {}: {}", meta.file_path, exc)
            continue
        if df.empty:
            continue

        all_extra_metrics.update(extra_cols)
        ts_col = (
            "started_at_utc"
            if "started_at_utc" in df.columns
            else ("started_at_local" if "started_at_local" in df.columns else "started_at_et")
        )
        df = df.sort_values(["symbol", ts_col], kind="mergesort")

        close_arr = df["close"].to_numpy(dtype=float)
        high_arr = df["high"].to_numpy(dtype=float)
        low_arr = df["low"].to_numpy(dtype=float)
        range_pct_arr = np.where(close_arr > 0.0, (high_arr - low_arr) / close_arr, 0.0)
        df["_range_pct"] = np.clip(range_pct_arr, 0.0, None)

        agg_spec: dict[str, tuple[str, str]] = {
            "first_ts": (ts_col, "first"),
            "first_open": ("open", "first"),
            "last_ts": (ts_col, "last"),
            "last_close": ("close", "last"),
            "sum_close": ("close", "sum"),
            "sum_dollar_volume": ("dollar_volume", "sum"),
            "sum_volume": ("volume", "sum"),
            "sum_trade_count": ("trade_count", "sum"),
            "sum_bar_count": ("bar_count", "sum"),
            "sum_range_pct": ("_range_pct", "sum"),
            "active_days": ("date", "nunique"),
            "active_bars": ("close", "size"),
        }
        for ec in extra_cols:
            if ec in df.columns:
                agg_spec[f"__ex_sum_{ec}"] = (ec, "sum")
                agg_spec[f"__ex_cnt_{ec}"] = (ec, "count")

        grouped = df.groupby("symbol", sort=False).agg(**agg_spec).reset_index()
        grouped_records = grouped.to_dict(orient="records")

        for rec in grouped_records:
            sym = str(rec["symbol"])
            first_ts_raw = pd.Timestamp(str(rec["first_ts"]))
            last_ts_raw = pd.Timestamp(str(rec["last_ts"]))
            if not isinstance(first_ts_raw, pd.Timestamp) or not isinstance(
                last_ts_raw, pd.Timestamp
            ):
                continue
            first_ts: pd.Timestamp = first_ts_raw
            last_ts: pd.Timestamp = last_ts_raw
            first_open = float(str(rec["first_open"]))
            last_close = float(str(rec["last_close"]))
            sum_close = float(str(rec["sum_close"]))
            sum_dv = float(str(rec["sum_dollar_volume"]))
            sum_vol = float(str(rec["sum_volume"]))
            sum_trades = float(str(rec["sum_trade_count"]))
            sum_bars_cnt = float(str(rec["sum_bar_count"]))
            sum_rpct = float(str(rec["sum_range_pct"]))
            a_days = int(float(str(rec["active_days"])))
            a_bars = int(float(str(rec["active_bars"])))

            existing = accumulators.get(sym)
            if existing is None:
                ex_sums: dict[str, float] = {}
                ex_cnts: dict[str, int] = {}
                for ec in extra_cols:
                    raw_cnt = rec.get(f"__ex_cnt_{ec}")
                    cnt = int(float(str(raw_cnt))) if raw_cnt is not None else 0
                    if cnt > 0:
                        ex_sums[ec] = float(str(rec[f"__ex_sum_{ec}"]))
                        ex_cnts[ec] = cnt
                accumulators[sym] = _SymbolAccumulator(
                    first_ts=first_ts,
                    first_open=first_open,
                    last_ts=last_ts,
                    last_close=last_close,
                    sum_close=sum_close,
                    sum_dollar_volume=sum_dv,
                    sum_volume=sum_vol,
                    sum_trade_count=sum_trades,
                    sum_bar_count=sum_bars_cnt,
                    sum_range_pct=sum_rpct,
                    active_days=a_days,
                    active_bars=a_bars,
                    extra_sums=ex_sums,
                    extra_counts=ex_cnts,
                )
            else:
                if first_ts < existing.first_ts:
                    existing.first_ts = first_ts
                    existing.first_open = first_open
                if last_ts >= existing.last_ts:
                    existing.last_ts = last_ts
                    existing.last_close = last_close
                existing.sum_close += sum_close
                existing.sum_dollar_volume += sum_dv
                existing.sum_volume += sum_vol
                existing.sum_trade_count += sum_trades
                existing.sum_bar_count += sum_bars_cnt
                existing.sum_range_pct += sum_rpct
                existing.active_days += a_days
                existing.active_bars += a_bars
                for ec in extra_cols:
                    raw_cnt = rec.get(f"__ex_cnt_{ec}")
                    cnt = int(float(str(raw_cnt))) if raw_cnt is not None else 0
                    if cnt > 0:
                        existing.extra_sums[ec] = existing.extra_sums.get(ec, 0.0) + float(
                            str(rec[f"__ex_sum_{ec}"])
                        )
                        existing.extra_counts[ec] = existing.extra_counts.get(ec, 0) + cnt

    rows: list[ScreenerSymbolRow] = []
    for sym, acc in accumulators.items():
        bars = max(acc.active_bars, 1)
        days = max(acc.active_days, 1)
        ret_pct = (
            ((acc.last_close - acc.first_open) / acc.first_open) * 100.0
            if acc.first_open > 0.0
            else 0.0
        )
        extras_out = {
            k: acc.extra_sums[k] / acc.extra_counts[k]
            for k in acc.extra_sums
            if acc.extra_counts.get(k, 0) > 0
        }
        rows.append(
            ScreenerSymbolRow(
                symbol=sym,
                last_close=acc.last_close,
                first_open=acc.first_open,
                avg_close=acc.sum_close / bars,
                avg_daily_dollar_volume=acc.sum_dollar_volume / days,
                total_dollar_volume=acc.sum_dollar_volume,
                avg_volume=acc.sum_volume / bars,
                total_volume=acc.sum_volume,
                active_days=acc.active_days,
                active_bars=acc.active_bars,
                avg_trade_count=acc.sum_trade_count / bars,
                avg_bar_count=acc.sum_bar_count / bars,
                return_pct=ret_pct,
                avg_range_pct=(acc.sum_range_pct / bars) * 100.0,
                extra_metrics=extras_out,
                passed=True,
            )
        )

    rows.sort(key=lambda r: (-r.avg_daily_dollar_volume, r.symbol))
    if include_custom_metrics and rows:
        rows = _apply_custom_metric_plugins(rows, all_extra_metrics)
    return rows, sorted(all_extra_metrics)


def aggregate_screener_date_range(
    summary_dir: Path | str,
    timeframe: SummaryTimeframe,
    start_date: datetime.date,
    end_date: datetime.date,
    sessions: Sequence[SummarySession],
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
    symbols: Collection[str] | None = None,
    include_custom_metrics: bool = True,
) -> tuple[list[ScreenerSymbolRow], list[str]]:
    """Aggregate summary Parquets strictly across ``[start_date, end_date]``."""
    return aggregate_screener_universe(
        summary_dir=summary_dir,
        timeframe=timeframe,
        start_month=None,
        end_month=None,
        sessions=sessions,
        timezone=timezone,
        start_date=start_date,
        end_date=end_date,
        symbols=symbols,
        include_custom_metrics=include_custom_metrics,
    )


def _metric_value_for_row(row: ScreenerSymbolRow, key: str) -> float | None:
    if key in SCREENER_METRIC_MAP:
        val = float(getattr(row, key))
        return val if math.isfinite(val) else None
    if key in row.extra_metrics:
        val = float(row.extra_metrics[key])
        return val if math.isfinite(val) else None
    return None


def apply_screener_filters(
    rows: Sequence[ScreenerSymbolRow],
    spec: ScreenerFilterSpec,
    *,
    available_extra_metrics: Sequence[str] = (),
) -> ScreenerResult:
    """Evaluate all registry bounds & extra ``FilterRule`` predicates in memory."""
    total = len(rows)
    active_mask = [True] * total
    funnel: list[ScreenerFunnelStage] = [
        ScreenerFunnelStage(label="Universe", remaining=total, eliminated=0)
    ]

    # 1. Registry-driven metric min/max bounds
    for metric in SCREENER_METRIC_REGISTRY:
        min_val: float | None = (
            getattr(spec, metric.min_spec_field) if metric.min_spec_field else None
        )
        max_val: float | None = (
            getattr(spec, metric.max_spec_field) if metric.max_spec_field else None
        )
        if min_val is None and max_val is None:
            continue

        parts: list[str] = []
        if min_val is not None:
            parts.append(f">= {format_bound(metric, float(min_val))}")
        if max_val is not None:
            parts.append(f"<= {format_bound(metric, float(max_val))}")
        stage_label = f"{metric.label} {' & '.join(parts)}"

        prev_remaining = sum(active_mask)
        for idx, row in enumerate(rows):
            if not active_mask[idx]:
                continue
            val = _metric_value_for_row(row, metric.key)
            if val is None or not math.isfinite(val):
                active_mask[idx] = False
                continue
            if min_val is not None and val < float(min_val):
                active_mask[idx] = False
                continue
            if max_val is not None and val > float(max_val):
                active_mask[idx] = False
        new_remaining = sum(active_mask)
        funnel.append(
            ScreenerFunnelStage(
                label=stage_label,
                remaining=new_remaining,
                eliminated=prev_remaining - new_remaining,
            )
        )

    # 2. Extensible FilterRule list (for sidecar & custom plugin metrics)
    for rule in spec.extra_rules:
        if not rule.enabled:
            continue
        op_fn = FILTER_OPERATORS.get(rule.operator)
        if op_fn is None:
            continue
        prev_remaining = sum(active_mask)
        for idx, row in enumerate(rows):
            if not active_mask[idx]:
                continue
            val = _metric_value_for_row(row, rule.field)
            if val is None or not math.isfinite(val) or not op_fn(val, rule.threshold):
                active_mask[idx] = False
        new_remaining = sum(active_mask)
        funnel.append(
            ScreenerFunnelStage(
                label=f"{rule.field} {rule.operator} {rule.threshold:g}",
                remaining=new_remaining,
                eliminated=prev_remaining - new_remaining,
            )
        )

    evaluated_rows = [
        row.model_copy(update={"passed": active_mask[idx]})
        for idx, row in enumerate(rows)
    ]
    evaluated_rows.sort(
        key=lambda r: (0 if r.passed else 1, -r.avg_daily_dollar_volume, r.symbol)
    )
    passed_count = sum(active_mask)

    return ScreenerResult(
        spec=spec,
        total_symbols=total,
        passed_symbols=passed_count,
        rows=evaluated_rows,
        funnel=funnel,
        available_extra_metrics=list(available_extra_metrics),
    )


def run_screener(
    summary_dir: Path | str,
    spec: ScreenerFilterSpec,
    *,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    symbols: Collection[str] | None = None,
    rows: Sequence[ScreenerSymbolRow] | None = None,
    available_extra_metrics: Sequence[str] | None = None,
    include_custom_metrics: bool = True,
) -> ScreenerResult:
    """Execute either the built-in declarative rule screener or a named custom plugin."""
    if rows is None:
        loaded_rows, extra_metrics = aggregate_screener_universe(
            summary_dir=summary_dir,
            timeframe=spec.timeframe,
            start_month=spec.start_month,
            end_month=spec.end_month,
            sessions=spec.sessions,
            timezone=spec.timezone,
            start_date=start_date,
            end_date=end_date,
            symbols=symbols,
            include_custom_metrics=include_custom_metrics,
        )
    else:
        loaded_rows = list(rows)
        extra_metrics = (
            list(available_extra_metrics) if available_extra_metrics is not None else []
        )

    if spec.screener_name is None:
        return apply_screener_filters(
            loaded_rows,
            spec,
            available_extra_metrics=extra_metrics,
        )

    plugin = get_screener(spec.screener_name)
    merged_params: dict[str, Any] = {**plugin.default_params, **spec.screener_params}
    candidate_tuple = (
        tuple(sorted({str(s) for s in symbols})) if symbols is not None else None
    )
    context = ScreenerContext(
        summary_dir=Path(summary_dir),
        timeframe=spec.timeframe,
        start_date=start_date,
        end_date=end_date,
        sessions=tuple(spec.sessions),
        candidate_symbols=candidate_tuple,
        rows=tuple(loaded_rows),
        available_extra_metrics=tuple(extra_metrics),
        spec=spec,
    )
    return plugin.screen(context, merged_params)


def export_screener_spec_json(spec: ScreenerFilterSpec) -> str:
    """Serialize ``ScreenerFilterSpec`` to pretty-printed JSON for universe pre-filters."""
    return spec.model_dump_json(indent=2, exclude_none=True)


def export_screener_rows_csv(
    rows: Sequence[ScreenerSymbolRow],
    *,
    passed_only: bool = True,
) -> str:
    """Serialize screener rows to CSV text."""
    filtered = [r for r in rows if (r.passed or not passed_only)]
    extra_keys = sorted({k for r in filtered for k in r.extra_metrics})

    fieldnames = [
        "symbol",
        "passed",
        "last_close",
        "first_open",
        "avg_close",
        "avg_daily_dollar_volume",
        "total_dollar_volume",
        "avg_volume",
        "total_volume",
        "active_days",
        "active_bars",
        "avg_trade_count",
        "avg_bar_count",
        "return_pct",
        "avg_range_pct",
        *extra_keys,
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for r in filtered:
        record: dict[str, object] = {
            "symbol": r.symbol,
            "passed": r.passed,
            "last_close": round(r.last_close, 4),
            "first_open": round(r.first_open, 4),
            "avg_close": round(r.avg_close, 4),
            "avg_daily_dollar_volume": round(r.avg_daily_dollar_volume, 2),
            "total_dollar_volume": round(r.total_dollar_volume, 2),
            "avg_volume": round(r.avg_volume, 2),
            "total_volume": round(r.total_volume, 2),
            "active_days": r.active_days,
            "active_bars": r.active_bars,
            "avg_trade_count": round(r.avg_trade_count, 2),
            "avg_bar_count": round(r.avg_bar_count, 2),
            "return_pct": round(r.return_pct, 4),
            "avg_range_pct": round(r.avg_range_pct, 4),
        }
        for k in extra_keys:
            val = r.extra_metrics.get(k)
            record[k] = round(val, 6) if val is not None else ""
        writer.writerow(record)
    return buf.getvalue()
