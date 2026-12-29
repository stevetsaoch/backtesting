"""Parquet-only discovery, streaming screener, and symbol loader for /summary.

Strictly read-only and independent of Postgres (per ``gui/AGENTS.md``).
Designed to stay fast and low-memory across up to 10,000 symbols on both
``1Day`` and ``1Hour`` summary Parquet files via PyArrow predicate pushdown
and month-by-month streaming reduction.
"""

from __future__ import annotations

import csv
import io
import math
import operator
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from gui.models import (
    FilterOperator,
    FilterRule,
    IndicatorSeries,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
    SUMMARY_SESSIONS,
    SUMMARY_TIMEFRAMES,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummarySession,
    SummaryTimeframe,
)
from gui.summary_indicators import (
    IndicatorRequest,
    compute_indicator_series,
    max_warmup_bars,
)

MONTH_FILE_RE = re.compile(r"^(\d{4})-(\d{2})\.parquet$")

BASE_SUMMARY_COLUMNS: frozenset[str] = frozenset(
    {
        "symbol",
        "date",
        "started_at_et",
        "ended_at_et",
        "started_at_utc",
        "ended_at_utc",
        "session",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "vwap",
        "dollar_volume",
        "trade_count",
        "bar_count",
    }
)

SCREENER_CORE_COLUMNS: tuple[str, ...] = (
    "symbol",
    "date",
    "started_at_et",
    "session",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "dollar_volume",
    "trade_count",
    "bar_count",
)

_FILTER_OPERATORS: dict[FilterOperator, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}

# Process-level cache keyed by (file_path_str, mtime_ns, file_size_bytes)
_MONTH_DETAIL_CACHE: dict[tuple[str, int, int], SummaryMonthDetail] = {}
_MONTH_SYMBOLS_CACHE: dict[tuple[str, int, int], tuple[str, ...]] = {}


def clear_summary_caches() -> None:
    """Clear in-process caches for month details and symbol lists."""
    _MONTH_DETAIL_CACHE.clear()
    _MONTH_SYMBOLS_CACHE.clear()


@dataclass(frozen=True)
class ScreenerMetricDef:
    """Declarative registry entry for a screener metric & its filter bounds."""

    key: str
    label: str
    unit: str
    format_kind: Literal["price", "currency", "integer", "percent", "float"]
    min_spec_field: str | None = None
    max_spec_field: str | None = None
    higher_is_better: bool = True


SCREENER_METRIC_REGISTRY: tuple[ScreenerMetricDef, ...] = (
    ScreenerMetricDef(
        key="last_close",
        label="Last Close",
        unit="$",
        format_kind="price",
        min_spec_field="min_close",
        max_spec_field="max_close",
    ),
    ScreenerMetricDef(
        key="avg_daily_dollar_volume",
        label="Avg Daily $ Vol",
        unit="$",
        format_kind="currency",
        min_spec_field="min_avg_dollar_volume",
        max_spec_field="max_avg_dollar_volume",
    ),
    ScreenerMetricDef(
        key="avg_volume",
        label="Avg Bar Vol",
        unit="",
        format_kind="integer",
        min_spec_field="min_avg_volume",
    ),
    ScreenerMetricDef(
        key="active_days",
        label="Active Days",
        unit="d",
        format_kind="integer",
        min_spec_field="min_active_days",
    ),
    ScreenerMetricDef(
        key="active_bars",
        label="Active Bars",
        unit="",
        format_kind="integer",
        min_spec_field="min_active_bars",
    ),
    ScreenerMetricDef(
        key="avg_trade_count",
        label="Avg Trades",
        unit="",
        format_kind="integer",
        min_spec_field="min_avg_trade_count",
    ),
    ScreenerMetricDef(
        key="avg_bar_count",
        label="Avg 1m Bars",
        unit="",
        format_kind="float",
        min_spec_field="min_avg_bar_count",
    ),
    ScreenerMetricDef(
        key="return_pct",
        label="Period Return %",
        unit="%",
        format_kind="percent",
        min_spec_field="min_return_pct",
        max_spec_field="max_return_pct",
    ),
    ScreenerMetricDef(
        key="avg_range_pct",
        label="Avg Range %",
        unit="%",
        format_kind="percent",
        min_spec_field="min_avg_range_pct",
        max_spec_field="max_avg_range_pct",
    ),
)

SCREENER_METRIC_MAP: dict[str, ScreenerMetricDef] = {
    m.key: m for m in SCREENER_METRIC_REGISTRY
}


@dataclass(frozen=True)
class SymbolSummaryLoadResult:
    """Loaded symbol bar DataFrame, indicators, and warm-up metadata."""

    symbol: str
    timeframe: SummaryTimeframe
    display_df: pd.DataFrame
    overlays: list[IndicatorSeries]
    sub_indicators: list[IndicatorSeries]
    extra_columns: tuple[str, ...]
    loaded_months: tuple[str, ...]
    warmup_months: tuple[str, ...]
    combined_daily: bool


def _is_numeric_arrow_type(arrow_type: pa.DataType) -> bool:
    return bool(
        pa.types.is_integer(arrow_type)
        or pa.types.is_floating(arrow_type)
        or pa.types.is_decimal(arrow_type)
    )


def _discover_extra_numeric_columns(schema: pa.Schema) -> list[str]:
    extras: list[str] = []
    for field in schema:
        if field.name not in BASE_SUMMARY_COLUMNS and _is_numeric_arrow_type(field.type):
            extras.append(field.name)
    return sorted(extras)


def _sidecar_path(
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
    extra_cols = _discover_extra_numeric_columns(schema)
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


def _read_month_with_sidecar(
    summary_dir: Path,
    meta: SummaryMonthMeta,
    *,
    columns: Sequence[str] | None,
    filters: list[tuple[str, str, object]] | None,
) -> tuple[pd.DataFrame, list[str]]:
    """Read a monthly Parquet slice and left-join optional sidecar numeric columns."""
    schema = pq.read_schema(meta.file_path)
    extra_cols = _discover_extra_numeric_columns(schema)
    if columns is None:
        read_cols = list(schema.names)
    else:
        wanted = list(dict.fromkeys([*columns, *extra_cols]))
        read_cols = [c for c in wanted if c in schema.names]

    table = pq.read_table(meta.file_path, columns=read_cols, filters=filters)
    df = table.to_pandas()

    sidecar = _sidecar_path(summary_dir, meta.timeframe, meta.month_key)
    if sidecar is not None and not df.empty:
        try:
            sc_schema = pq.read_schema(sidecar)
            sc_extras = _discover_extra_numeric_columns(sc_schema)
            join_keys = (
                ["symbol", "date", "session"]
                if meta.timeframe == "1Day"
                else ["symbol", "started_at_et", "session"]
            )
            if sc_extras and all(k in sc_schema.names for k in join_keys) and all(
                k in df.columns for k in join_keys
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


def aggregate_screener_universe(
    summary_dir: Path | str,
    timeframe: SummaryTimeframe,
    start_month: str | None,
    end_month: str | None,
    sessions: Sequence[SummarySession],
) -> tuple[list[ScreenerSymbolRow], list[str]]:
    """Stream monthly summary Parquets into compact per-symbol screener stats.

    Because each ET calendar month file contains a disjoint set of ``date`` values,
    per-file ``nunique(date)`` sums cleanly across months without holding raw rows
    in memory—keeping peak RAM small even for 10,000 symbols on ``1Hour``.
    """
    active_sessions = [s for s in sessions if s in SUMMARY_SESSIONS]
    if not active_sessions:
        return [], []

    root = Path(summary_dir)
    all_metas = discover_summary_months(root, timeframe=timeframe)
    metas = select_month_range(all_metas, start_month, end_month)
    if not metas:
        return [], []

    accumulators: dict[str, _SymbolAccumulator] = {}
    all_extra_metrics: set[str] = set()

    for meta in metas:
        try:
            df, extra_cols = _read_month_with_sidecar(
                root,
                meta,
                columns=SCREENER_CORE_COLUMNS,
                filters=[("session", "in", active_sessions)],
            )
        except (OSError, pa.ArrowException) as exc:
            logger.warning("Screener skipped unreadable file {}: {}", meta.file_path, exc)
            continue
        if df.empty:
            continue

        all_extra_metrics.update(extra_cols)
        df = df.sort_values(["symbol", "started_at_et"], kind="mergesort")

        close_arr = df["close"].to_numpy(dtype=float)
        high_arr = df["high"].to_numpy(dtype=float)
        low_arr = df["low"].to_numpy(dtype=float)
        range_pct_arr = np.where(close_arr > 0.0, (high_arr - low_arr) / close_arr, 0.0)
        df["_range_pct"] = np.clip(range_pct_arr, 0.0, None)

        agg_spec: dict[str, tuple[str, str]] = {
            "first_ts": ("started_at_et", "first"),
            "first_open": ("open", "first"),
            "last_ts": ("started_at_et", "last"),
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
    return rows, sorted(all_extra_metrics)


def _metric_value_for_row(row: ScreenerSymbolRow, key: str) -> float | None:
    if key in SCREENER_METRIC_MAP:
        return float(getattr(row, key))
    if key in row.extra_metrics:
        val = row.extra_metrics[key]
        return float(val) if math.isfinite(val) else None
    return None


def _format_bound(metric: ScreenerMetricDef, bound: float) -> str:
    if metric.format_kind == "currency":
        if abs(bound) >= 1_000_000:
            return f"${bound / 1_000_000:,.2f}M"
        if abs(bound) >= 1_000:
            return f"${bound / 1_000:,.1f}K"
        return f"${bound:,.0f}"
    if metric.format_kind == "price":
        return f"${bound:,.2f}"
    if metric.format_kind == "percent":
        return f"{bound:,.2f}%"
    if metric.format_kind == "integer":
        return f"{bound:,.0f}"
    return f"{bound:,.2f}"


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
            parts.append(f">= {_format_bound(metric, float(min_val))}")
        if max_val is not None:
            parts.append(f"<= {_format_bound(metric, float(max_val))}")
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

    # 2. Extensible FilterRule list (for future indicator/sidecar metrics)
    for rule in spec.extra_rules:
        if not rule.enabled:
            continue
        op_fn = _FILTER_OPERATORS.get(rule.operator)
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


def _estimate_warmup_months(
    warmup_bars: int,
    timeframe: SummaryTimeframe,
) -> int:
    """Conservatively estimate prior calendar months needed to satisfy ``warmup_bars``."""
    if warmup_bars <= 0:
        return 0
    if timeframe == "1Day":
        # Conservative ~18 trading days/month + 1 safety month
        return math.ceil(warmup_bars / 18) + 1
    # 1Hour RTH has ~120+ hourly bars/month + 1 safety month
    return math.ceil(warmup_bars / 120) + 1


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

    ordered = df.sort_values(["date", "started_at_et"], kind="mergesort")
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
            "started_at_et": grp["started_at_et"].iloc[0],
            "ended_at_et": grp["ended_at_et"].iloc[-1],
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
    combine_daily: bool = True,
    indicator_requests: Sequence[IndicatorRequest] = (),
) -> SymbolSummaryLoadResult:
    """Load one symbol across a month range with automatic indicator warm-up lookback.

    Uses PyArrow predicate pushdown on ``symbol`` and ``session`` so reading even
    10+ warm-up months from 10,000-symbol Parquets stays fast.
    """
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
        )

    root = Path(summary_dir)
    all_metas = discover_summary_months(root, timeframe=timeframe)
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
            part_df, part_extras = _read_month_with_sidecar(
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
        )

    extra_columns = tuple(sorted(extra_cols_set))
    full_df = pd.concat(frames, ignore_index=True)
    full_df = full_df.sort_values(["started_at_et", "date"], kind="mergesort").reset_index(
        drop=True
    )

    should_combine = (
        timeframe == "1Day" and combine_daily and len(active_sessions) > 1
    )
    if should_combine:
        full_df = combine_daily_sessions_df(full_df, extra_columns=extra_columns)
    elif timeframe == "1Day" and len(active_sessions) == 1:
        full_df["timestamp"] = pd.to_datetime(full_df["date"])
    else:
        full_df["timestamp"] = pd.to_datetime(full_df["started_at_et"])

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
    )
