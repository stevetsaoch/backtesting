"""Streaming multi-month screener aggregation, filtering, and export helpers."""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
from loguru import logger

from gui.models import (
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
    SUMMARY_SESSIONS,
    SummarySession,
    SummaryTimeframe,
)
from gui.summary.discovery import (
    discover_summary_months,
    read_month_with_sidecar,
    select_month_range,
)
from gui.summary.registry import (
    FILTER_OPERATORS,
    SCREENER_CORE_COLUMNS,
    SCREENER_METRIC_MAP,
    SCREENER_METRIC_REGISTRY,
    format_bound,
)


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
            df, extra_cols = read_month_with_sidecar(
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

    # 2. Extensible FilterRule list (for future indicator/sidecar metrics)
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
