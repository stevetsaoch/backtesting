"""Postgres-free single-symbol preview sandbox for Indicator & Signal Studio."""

from __future__ import annotations

import datetime
import math
import types
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from plotly.subplots import make_subplots
from pydantic import BaseModel, ConfigDict, Field

from gui.bar_loader import filter_session_df, load_bars_df
from gui.components.plotly_chart import BG_COLOR
from gui.discovery import list_bar_types
from indicator.contract import (
    IndicatorPlugin,
    IndicatorValue,
    _INDICATOR_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    _INDICATOR_REGISTRY_LOCK,  # pyright: ignore[reportPrivateUsage]
)
from indicator.plugins.registry import get_indicator_plugin
from indicator.runtime import IndicatorBinding, IndicatorRuntimeHub, IndicatorView
from indicator.validator import PluginDiagnostic, validate_indicator_source
from trading_signal.contract import (
    PositionContext,
    SessionContext,
    SignalContext,
    SignalPlugin,
    _SIGNAL_PLUGINS,  # pyright: ignore[reportPrivateUsage]
    _SIGNAL_REGISTRY_LOCK,  # pyright: ignore[reportPrivateUsage]
    validate_signal_source,
)
from watchlist.engine import WatchlistEngine, WatchlistSnapshotView
from watchlist.schemas import WatchlistSpec


class CatalogPreviewRequest(BaseModel):
    """Validated request for loading single-symbol catalog bars for Studio preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    catalog_path: Path
    bar_type_str: str = Field(min_length=1)
    start_date: str | None = None
    end_date: str | None = None
    session: Literal["rth", "eth"] = "rth"


class IndicatorPreviewResult(BaseModel):
    """Structured result returned by ``run_indicator_preview``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    plugin_names: tuple[str, ...] = ()
    selected_plugin: str = ""
    trace_names: tuple[str, ...] = ()
    bar_count: int = Field(default=0, ge=0)
    non_null_counts: dict[str, int] = Field(default_factory=dict)
    latest_values: dict[str, float | None] = Field(default_factory=dict)
    figure_dict: dict[str, Any] = Field(default_factory=dict)
    diagnostics: tuple[PluginDiagnostic, ...] = ()


class SignalPreviewResult(BaseModel):
    """Structured result returned by ``run_signal_preview``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    plugin_names: tuple[str, ...] = ()
    selected_plugin: str = ""
    entry_count: int = Field(default=0, ge=0)
    exit_count: int = Field(default=0, ge=0)
    trace_names: tuple[str, ...] = ()
    bar_count: int = Field(default=0, ge=0)
    figure_dict: dict[str, Any] = Field(default_factory=dict)
    diagnostics: tuple[PluginDiagnostic, ...] = ()


def load_catalog_preview_bars(request: CatalogPreviewRequest) -> pd.DataFrame:
    """Load bars from a local Nautilus Parquet catalog without PostgreSQL."""
    available = {ref.bar_type_str for ref in list_bar_types(request.catalog_path)}
    if request.bar_type_str not in available:
        raise ValueError(
            f"Bar type {request.bar_type_str!r} not found in catalog {request.catalog_path}."
        )
    df = load_bars_df(
        request.catalog_path,
        request.bar_type_str,
        start=request.start_date,
        end=request.end_date,
        session=None,
    )
    if df.empty:
        return df
    return filter_session_df(df, request.session)


def load_bars_from_parquet(
    parquet_path: Path,
    *,
    start_utc: datetime.datetime | None = None,
    end_utc: datetime.datetime | None = None,
) -> pd.DataFrame:
    """Load local OHLCV Parquet bars without any PostgreSQL dependency."""
    df = pd.read_parquet(parquet_path)
    if df.empty:
        return df
    out = df.copy()
    if "timestamp" not in out.columns:
        for alt in ("ts_event", "datetime", "date"):
            if alt in out.columns:
                out["timestamp"] = pd.to_datetime(out[alt], utc=True)
                break
        else:
            out["timestamp"] = pd.to_datetime(out.index, utc=True)
    else:
        out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True)

    if start_utc is not None:
        s_ts = pd.Timestamp(start_utc)
        if s_ts.tzinfo is None:
            s_ts = s_ts.tz_localize("UTC")
        out = out.loc[out["timestamp"] >= s_ts]
    if end_utc is not None:
        e_ts = pd.Timestamp(end_utc)
        if e_ts.tzinfo is None:
            e_ts = e_ts.tz_localize("UTC")
        out = out.loc[out["timestamp"] <= e_ts]
    return out.sort_values("timestamp").reset_index(drop=True)


def _df_to_bars(df: pd.DataFrame, symbol: str) -> tuple[list[datetime.datetime], list[Bar]]:
    bar_type = BarType.from_str(f"{symbol}-1-MINUTE-LAST-EXTERNAL")
    timestamps: list[datetime.datetime] = []
    bars: list[Bar] = []
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    vols = (
        df["volume"].to_numpy(dtype=float)
        if "volume" in df.columns
        else [0.0] * len(df)
    )
    raw_ts_list = df["timestamp"].tolist()
    for raw_t, o_px, h_px, l_px, c_px, vol in zip(
        raw_ts_list, opens, highs, lows, closes, vols, strict=True
    ):
        raw_ts = pd.Timestamp(str(raw_t)).to_pydatetime()
        if not isinstance(raw_ts, datetime.datetime):
            continue
        if raw_ts.tzinfo is None:
            raw_ts = raw_ts.replace(tzinfo=datetime.timezone.utc)
        ts_ns = int(raw_ts.timestamp() * 1_000_000_000)
        bars.append(
            Bar(
                bar_type=bar_type,
                open=Price.from_str(f"{float(o_px):.4f}"),
                high=Price.from_str(f"{float(h_px):.4f}"),
                low=Price.from_str(f"{float(l_px):.4f}"),
                close=Price.from_str(f"{float(c_px):.4f}"),
                volume=Quantity.from_str(f"{max(0.0, float(vol)):.0f}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
        timestamps.append(raw_ts)
    return timestamps, bars


def _base_candlestick_fig(
    df: pd.DataFrame,
    timestamps: Sequence[datetime.datetime],
    symbol: str,
    *,
    has_sub_pane: bool,
) -> go.Figure:
    rows = 2 if has_sub_pane else 1
    row_heights = [0.7, 0.3] if has_sub_pane else [1.0]
    fig = make_subplots(
        rows=rows,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
        row_heights=row_heights,
    )
    fig.add_trace(
        go.Candlestick(
            x=list(timestamps),
            open=df["open"].to_numpy(dtype=float).tolist(),
            high=df["high"].to_numpy(dtype=float).tolist(),
            low=df["low"].to_numpy(dtype=float).tolist(),
            close=df["close"].to_numpy(dtype=float).tolist(),
            name=symbol,
        ),
        row=1,
        col=1,
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=BG_COLOR,
        plot_bgcolor=BG_COLOR,
        xaxis_rangeslider_visible=False,
        margin=dict(l=40, r=20, t=30, b=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    return fig


def _float_or_none(value: IndicatorValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def run_indicator_preview(
    source: str,
    bars_df: pd.DataFrame,
    *,
    symbol: str = "AAPL.SIM",
    plugin_name: str | None = None,
    params_override: Mapping[str, object] | None = None,
    market_tz: str = "America/New_York",
    upstream_values: Mapping[str, float] | None = None,
    upstream_bindings: Sequence[IndicatorBinding] = (),
    input_bindings: Mapping[str, str] | None = None,
) -> IndicatorPreviewResult:
    """Validate and preview an indicator plugin source on local OHLCV bars."""
    report = validate_indicator_source(source, filename="<studio_indicator>")
    if not report.ok:
        return IndicatorPreviewResult(
            ok=False,
            diagnostics=report.diagnostics,
        )

    selected_name = plugin_name if plugin_name is not None else report.plugin_names[0]
    if selected_name not in report.plugin_names:
        return IndicatorPreviewResult(
            ok=False,
            plugin_names=report.plugin_names,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    message=(
                        f"Plugin {selected_name!r} not found in source. "
                        f"Available: {list(report.plugin_names)}"
                    ),
                ),
            ),
        )

    if bars_df.empty:
        return IndicatorPreviewResult(
            ok=True,
            plugin_names=report.plugin_names,
            selected_plugin=selected_name,
            bar_count=0,
            figure_dict=go.Figure().to_dict(),
        )

    tz = ZoneInfo(market_tz)
    loaded: dict[str, IndicatorPlugin[Any]] = {}
    with _INDICATOR_REGISTRY_LOCK:
        snapshot = dict(_INDICATOR_PLUGINS)
        try:
            _INDICATOR_PLUGINS.clear()
            mod = types.ModuleType("_studio_indicator_preview")
            exec(compile(source, "<studio_indicator>", "exec"), mod.__dict__)  # noqa: S102
            loaded = dict(_INDICATOR_PLUGINS)
        finally:
            _INDICATOR_PLUGINS.clear()
            _INDICATOR_PLUGINS.update(snapshot)

    plugin = loaded[selected_name]
    params = plugin.params_model.model_validate(dict(params_override or {}))
    outputs = plugin.outputs_for(params)
    has_sub = any(out.pane == "sub" for out in outputs)
    timestamps, bars = _df_to_bars(bars_df, symbol)

    series_by_out: dict[str, list[float | None]] = {out.name: [] for out in outputs}
    use_hub = bool(upstream_bindings or input_bindings) or not plugin.upstream_slots
    if use_hub:
        def _lookup(name: str) -> IndicatorPlugin[Any]:
            if name in loaded:
                return loaded[name]
            return get_indicator_plugin(name)

        try:
            target_binding = IndicatorBinding(
                id=selected_name,
                plugin_name=selected_name,
                params=dict(params_override or {}),
                input_bindings=dict(input_bindings or {}),
            )
            hub = IndicatorRuntimeHub(
                (*upstream_bindings, target_binding),
                market_tz=tz,
                plugin_lookup=_lookup,
            )
        except (KeyError, ValueError) as exc:
            return IndicatorPreviewResult(
                ok=False,
                plugin_names=report.plugin_names,
                selected_plugin=selected_name,
                diagnostics=(
                    PluginDiagnostic(level="error", message=str(exc)),
                ),
            )
        for bar in bars:
            view = hub.on_event(symbol, bar)
            for out in outputs:
                series_by_out[out.name].append(
                    _float_or_none(view.get(f"{selected_name}.{out.name}"))
                )
    else:
        state = plugin.create_state(params, tz)
        upstream = dict(upstream_values or {})
        for bar in bars:
            res = state.on_event(bar, upstream)
            for out in outputs:
                series_by_out[out.name].append(_float_or_none(res.get(out.name)))

    non_null_counts: dict[str, int] = {}
    latest_values: dict[str, float | None] = {}
    for out in outputs:
        vals = series_by_out[out.name]
        finite_vals = [v for v in vals if v is not None]
        non_null_counts[out.name] = len(finite_vals)
        latest_values[out.name] = finite_vals[-1] if finite_vals else None

    fig = _base_candlestick_fig(bars_df, timestamps, symbol, has_sub_pane=has_sub)
    trace_names: list[str] = [symbol]
    for out in outputs:
        target_row = 1 if out.pane == "main" else 2
        trace_name = f"{plugin.name}.{out.name}"
        trace_names.append(trace_name)
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=series_by_out[out.name],
                mode="lines",
                name=trace_name,
                line=dict(color=out.color) if out.color else None,
            ),
            row=target_row,
            col=1,
        )

    return IndicatorPreviewResult(
        ok=True,
        plugin_names=report.plugin_names,
        selected_plugin=selected_name,
        trace_names=tuple(trace_names),
        bar_count=len(bars),
        non_null_counts=non_null_counts,
        latest_values=latest_values,
        figure_dict=fig.to_dict(),
        diagnostics=report.diagnostics,
    )


def run_signal_preview(
    source: str,
    bars_df: pd.DataFrame,
    *,
    symbol: str = "AAPL.SIM",
    plugin_name: str | None = None,
    params_override: Mapping[str, object] | None = None,
    market_tz: str = "America/New_York",
    indicator_bindings: Sequence[IndicatorBinding] = (),
    watchlist_spec: WatchlistSpec | None = None,
) -> SignalPreviewResult:
    """Validate and preview a signal plugin source on local OHLCV bars."""
    report = validate_signal_source(source, filename="<studio_signal>")
    if not report.ok:
        return SignalPreviewResult(ok=False, diagnostics=report.diagnostics)

    selected_name = plugin_name if plugin_name is not None else report.plugin_names[0]
    if selected_name not in report.plugin_names:
        return SignalPreviewResult(
            ok=False,
            plugin_names=report.plugin_names,
            diagnostics=(
                PluginDiagnostic(
                    level="error",
                    message=(
                        f"Signal {selected_name!r} not found in source. "
                        f"Available: {list(report.plugin_names)}"
                    ),
                ),
            ),
        )

    if bars_df.empty:
        return SignalPreviewResult(
            ok=True,
            plugin_names=report.plugin_names,
            selected_plugin=selected_name,
            bar_count=0,
            figure_dict=go.Figure().to_dict(),
        )

    tz = ZoneInfo(market_tz)
    loaded: dict[str, SignalPlugin[Any]] = {}
    with _SIGNAL_REGISTRY_LOCK:
        snapshot = dict(_SIGNAL_PLUGINS)
        try:
            _SIGNAL_PLUGINS.clear()
            mod = types.ModuleType("_studio_signal_preview")
            exec(compile(source, "<studio_signal>", "exec"), mod.__dict__)  # noqa: S102
            loaded = dict(_SIGNAL_PLUGINS)
        finally:
            _SIGNAL_PLUGINS.clear()
            _SIGNAL_PLUGINS.update(snapshot)

    plugin = loaded[selected_name]
    params = plugin.params_model.model_validate(dict(params_override or {}))
    state = plugin.create_state(params)
    hub = (
        IndicatorRuntimeHub(indicator_bindings, market_tz=tz)
        if indicator_bindings
        else None
    )
    wl_engine = (
        WatchlistEngine(watchlist_spec, market_tz=tz)
        if watchlist_spec is not None
        else None
    )

    timestamps, bars = _df_to_bars(bars_df, symbol)
    entry_x: list[datetime.datetime] = []
    entry_y: list[float] = []
    exit_x: list[datetime.datetime] = []
    exit_y: list[float] = []
    stop_y: list[float | None] = []
    tp_y: list[float | None] = []
    factor_series: dict[str, list[float | None]] = {
        fname: [] for fname in plugin.factor_names
    }

    last_pos: PositionContext | None = None
    for ts_utc, bar in zip(timestamps, bars, strict=True):
        local_dt = ts_utc.astimezone(tz)
        ind_view = (
            hub.on_event(symbol, bar)
            if hub is not None
            else IndicatorView({})
        )
        if wl_engine is not None:
            _, wl_view = wl_engine.maybe_update(ts_utc, {symbol: ind_view.as_dict()})
        else:
            wl_view = WatchlistSnapshotView(
                ranked_symbols=(symbol,),
                snapshot_time_utc=ts_utc,
                rows={symbol: ind_view.as_dict()},
            )

        ctx = SignalContext(
            event=bar,
            timestamp_utc=ts_utc,
            local_dt=local_dt,
            instrument_id=symbol,
            indicators=ind_view,
            watchlist=wl_view,
            session=SessionContext(trading_date_local=local_dt.date(), market_tz=market_tz),
            position=last_pos if plugin.role in {"exit", "both"} else None,
        )
        result = state.evaluate(ctx)
        close_px = bar.close.as_double()
        if result.entry_triggered:
            entry_x.append(ts_utc)
            entry_y.append(close_px)
            if plugin.role == "both":
                last_pos = PositionContext(
                    instrument_id=symbol,
                    side="long",
                    quantity=Decimal("10"),
                    avg_entry_price=Decimal(str(close_px)),
                    opened_at_utc=ts_utc,
                )
        if result.exit_triggered:
            exit_x.append(ts_utc)
            exit_y.append(close_px)
            last_pos = None

        st = result.stop_target
        stop_y.append(float(st.stop_price) if st and st.stop_price is not None else None)
        tp_y.append(
            float(st.take_profit_price)
            if st and st.take_profit_price is not None
            else None
        )
        for fname in plugin.factor_names:
            factor_series[fname].append(_float_or_none(result.factor_scores.get(fname)))

    has_sub = bool(plugin.factor_names)
    fig = _base_candlestick_fig(bars_df, timestamps, symbol, has_sub_pane=has_sub)
    trace_names: list[str] = [symbol]

    if entry_x:
        fig.add_trace(
            go.Scatter(
                x=entry_x,
                y=entry_y,
                mode="markers",
                name="Entry",
                marker=dict(symbol="triangle-up", size=11, color="#26a69a"),
            ),
            row=1,
            col=1,
        )
        trace_names.append("Entry")
    if exit_x:
        fig.add_trace(
            go.Scatter(
                x=exit_x,
                y=exit_y,
                mode="markers",
                name="Exit",
                marker=dict(symbol="triangle-down", size=11, color="#ef5350"),
            ),
            row=1,
            col=1,
        )
        trace_names.append("Exit")
    if any(v is not None for v in stop_y):
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=stop_y,
                mode="lines",
                name="Stop Price",
                line=dict(color="#ef5350", dash="dash", shape="hv"),
            ),
            row=1,
            col=1,
        )
        trace_names.append("Stop Price")
    if any(v is not None for v in tp_y):
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=tp_y,
                mode="lines",
                name="Take Profit",
                line=dict(color="#26a69a", dash="dash", shape="hv"),
            ),
            row=1,
            col=1,
        )
        trace_names.append("Take Profit")
    for fname, vals in factor_series.items():
        fig.add_trace(
            go.Scatter(
                x=timestamps,
                y=vals,
                mode="lines",
                name=f"factor.{fname}",
            ),
            row=2,
            col=1,
        )
        trace_names.append(f"factor.{fname}")

    return SignalPreviewResult(
        ok=True,
        plugin_names=report.plugin_names,
        selected_plugin=selected_name,
        entry_count=len(entry_x),
        exit_count=len(exit_x),
        trace_names=tuple(trace_names),
        bar_count=len(bars),
        figure_dict=fig.to_dict(),
        diagnostics=report.diagnostics,
    )


__all__ = [
    "CatalogPreviewRequest",
    "IndicatorPreviewResult",
    "SignalPreviewResult",
    "load_bars_from_parquet",
    "load_catalog_preview_bars",
    "run_indicator_preview",
    "run_signal_preview",
]
