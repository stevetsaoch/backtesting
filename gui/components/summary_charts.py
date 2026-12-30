"""Dark-theme Plotly figure builders for the /summary dashboard page."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Literal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from gui.components.plotly_chart import (
    BG_COLOR,
    COLOR_DOWN,
    COLOR_DOWN_FILL,
    COLOR_UP,
    COLOR_UP_FILL,
    GRID_COLOR,
    TEXT_COLOR,
    deduplicate_axis_labels,
)
from gui.components.ui_helpers import (
    FONT_MONO,
    FONT_SANS,
    SURFACE_CARD,
    SURFACE_HOVER,
    TEXT_SECONDARY,
)
from gui.models import (
    AxisMode,
    IndicatorSeries,
    ScreenerFunnelStage,
    ScreenerSymbolRow,
    SummaryMonthDetail,
    SummaryMonthMeta,
    SummaryTimeframe,
)
from market_data.summary.timeframes import get_timeframe_spec
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    timezone_display_label,
)

CARD_BG = SURFACE_CARD
MONTH_LABELS: tuple[str, ...] = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
SUBPANE_LABELS: dict[str, str] = {
    "volume": "Volume",
    "dollar_volume": "Dollar Vol ($)",
    "trade_count": "Trades",
    "bar_count": "1m Bars",
}
SESSION_SHORT_BADGE: dict[str, str] = {
    "overnight": "ON",
    "pre": "PRE",
    "rth": "RTH",
    "post": "POST",
}


def _empty_figure(message: str, *, height: int = 260, bg: str = CARD_BG) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=bg,
        plot_bgcolor=bg,
        font=dict(color=TEXT_COLOR, family=FONT_SANS),
        height=height,
        margin=dict(l=16, r=16, t=16, b=16),
        annotations=[
            dict(
                text=message,
                x=0.5,
                y=0.5,
                xref="paper",
                yref="paper",
                showarrow=False,
                font=dict(size=13, color=TEXT_SECONDARY, family=FONT_SANS),
            )
        ],
        xaxis=dict(visible=False),
        yaxis=dict(visible=False),
    )
    return fig


def build_coverage_heatmap_figure(
    metas: Sequence[SummaryMonthMeta],
    details: dict[tuple[SummaryTimeframe, str], SummaryMonthDetail],
    timeframe: SummaryTimeframe,
    *,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
    color_by: Literal["rows", "size_mb", "symbols"] = "rows",
    height: int = 270,
) -> go.Figure:
    """Build a Year x Month coverage heatmap for the selected summary timeframe & timezone."""
    tz_label = timezone_display_label(timezone)
    tf_metas = [m for m in metas if m.timeframe == timeframe]
    if not tf_metas:
        return _empty_figure(
            f"No {timeframe} ({tz_label}) summary Parquet files found in summary directory.",
            height=height,
        )

    years = sorted({m.year for m in tf_metas})
    meta_by_ym: dict[tuple[int, int], SummaryMonthMeta] = {
        (m.year, m.month): m for m in tf_metas
    }

    z_matrix: list[list[float | None]] = []
    text_matrix: list[list[str]] = []
    hover_matrix: list[list[str]] = []

    for yr in years:
        z_row: list[float | None] = []
        txt_row: list[str] = []
        hov_row: list[str] = []
        for mo in range(1, 13):
            meta = meta_by_ym.get((yr, mo))
            if meta is None:
                z_row.append(None)
                txt_row.append("")
                hov_row.append(
                    f"<b>{yr:04d}-{mo:02d} ({timeframe} · {tz_label})</b><br>Not built"
                )
                continue

            size_mb = meta.file_size_bytes / (1024.0 * 1024.0)
            detail = details.get((timeframe, meta.month_key))
            if color_by == "rows":
                z_val: float | None = float(meta.row_count)
                cell_txt = (
                    f"{meta.row_count / 1_000:.1f}k"
                    if meta.row_count >= 10_000
                    else f"{meta.row_count:,}"
                )
            elif color_by == "size_mb":
                z_val = size_mb
                cell_txt = f"{size_mb:.2f}M" if size_mb >= 0.1 else f"{meta.file_size_bytes / 1024:.0f}K"
            else:
                z_val = float(detail.unique_symbols) if detail is not None else None
                cell_txt = f"{detail.unique_symbols:,}" if detail is not None else "?"

            z_row.append(z_val)
            txt_row.append(cell_txt)

            hover_lines = [
                f"<b>{meta.month_key} ({timeframe} · {tz_label})</b>",
                f"Rows: {meta.row_count:,}",
                f"File size: {size_mb:.2f} MB ({meta.file_size_bytes:,} B)",
            ]
            if detail is not None:
                hover_lines.append(f"Unique symbols: {detail.unique_symbols:,}")
                sess_parts = [
                    f"{k}:{v:,}" for k, v in detail.session_counts.items() if v > 0
                ]
                if sess_parts:
                    hover_lines.append("Sessions: " + ", ".join(sess_parts))
                if detail.date_min and detail.date_max:
                    hover_lines.append(f"Dates: {detail.date_min} → {detail.date_max}")
            else:
                hover_lines.append("Symbols: click row or Scan All to inspect")
            hov_row.append("<br>".join(hover_lines))

        z_matrix.append(z_row)
        text_matrix.append(txt_row)
        hover_matrix.append(hov_row)

    cbar_titles = {
        "rows": "Rows",
        "size_mb": "Size (MB)",
        "symbols": "Symbols",
    }

    fig = go.Figure(
        data=[
            go.Heatmap(
                z=z_matrix,
                x=list(MONTH_LABELS),
                y=[str(y) for y in years],
                text=text_matrix,
                texttemplate="%{text}",
                textfont=dict(size=10, color="#e6e9ef"),
                customdata=hover_matrix,
                hovertemplate="%{customdata}<extra></extra>",
                colorscale=[
                    [0.0, "#1c3144"],
                    [0.5, "#1f6f78"],
                    [1.0, "#26a69a"],
                ],
                xgap=3,
                ygap=3,
                showscale=True,
                colorbar=dict(
                    title=dict(text=cbar_titles[color_by], font=dict(size=11)),
                    thickness=12,
                    len=0.88,
                ),
            )
        ]
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=CARD_BG,
        plot_bgcolor=BG_COLOR,
        font=dict(color=TEXT_COLOR, size=11, family=FONT_SANS),
        hoverlabel=dict(
            bgcolor=SURFACE_HOVER,
            bordercolor="rgba(255, 255, 255, 0.14)",
            font=dict(color=TEXT_COLOR, size=11, family=FONT_MONO),
        ),
        height=max(height, 140 + 30 * len(years)),
        margin=dict(l=52, r=16, t=12, b=28),
        xaxis=dict(side="top", fixedrange=True),
        yaxis=dict(autorange="reversed", fixedrange=True),
    )
    return fig


def build_screener_funnel_figure(
    stages: Sequence[ScreenerFunnelStage],
    *,
    height: int = 260,
) -> go.Figure:
    """Build a horizontal filter-funnel bar chart showing symbols remaining per rule."""
    if not stages or stages[0].remaining == 0:
        return _empty_figure("Run the screener to view the filter funnel.", height=height)

    ordered = list(reversed(stages))
    labels = [s.label for s in ordered]
    values = [s.remaining for s in ordered]
    total = max(stages[0].remaining, 1)

    palette = [
        "#5dade2",
        "#4ea8de",
        "#38b2ac",
        "#26a69a",
        "#2ecc71",
        "#f5b041",
        "#ab47bc",
    ]
    colors = [
        palette[min(idx, len(palette) - 1)]
        for idx in reversed(range(len(ordered)))
    ]
    hover = [
        f"<b>{s.label}</b><br>Remaining: {s.remaining:,} ({s.remaining / total * 100:.1f}%)"
        + (f"<br>Eliminated: -{s.eliminated:,}" if s.eliminated > 0 else "")
        for s in ordered
    ]

    max_val = max(values) if values else 1
    fig = go.Figure(
        data=[
            go.Bar(
                x=values,
                y=labels,
                orientation="h",
                marker=dict(color=colors, line=dict(width=0)),
                text=[f"{v:,} ({v / total * 100:.0f}%)" for v in values],
                textposition="outside",
                cliponaxis=False,
                customdata=hover,
                hovertemplate="%{customdata}<extra></extra>",
            )
        ]
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=CARD_BG,
        plot_bgcolor=CARD_BG,
        font=dict(color=TEXT_COLOR, size=11, family=FONT_SANS),
        height=height,
        margin=dict(l=160, r=72, t=8, b=24),
        xaxis=dict(
            range=[0, max(1.0, max_val * 1.24)],
            gridcolor=GRID_COLOR,
            zeroline=False,
        ),
        yaxis=dict(gridcolor="rgba(0,0,0,0)", automargin=True),
        showlegend=False,
    )
    return fig


def build_screener_scatter_figure(
    rows: Sequence[ScreenerSymbolRow],
    *,
    height: int = 260,
) -> go.Figure:
    """Build a WebGL log-log scatter of Last Close vs. Avg Daily Dollar Volume."""
    valid = [
        r for r in rows if r.last_close > 0.0 and r.avg_daily_dollar_volume > 0.0
    ]
    if not valid:
        return _empty_figure(
            "No positive price & dollar-volume symbols to plot.", height=height
        )

    failed = [r for r in valid if not r.passed]
    passed = [r for r in valid if r.passed]

    fig = go.Figure()
    if failed:
        fig.add_trace(
            go.Scattergl(
                x=[r.last_close for r in failed],
                y=[r.avg_daily_dollar_volume for r in failed],
                mode="markers",
                name=f"Filtered Out ({len(failed):,})",
                marker=dict(color="rgba(120, 132, 152, 0.45)", size=5),
                text=[
                    f"<b>{r.symbol}</b> (Filtered Out)<br>"
                    f"Close: ${r.last_close:,.2f}<br>"
                    f"Avg Daily $ Vol: ${r.avg_daily_dollar_volume:,.0f}<br>"
                    f"Return: {r.return_pct:+.2f}% | Range: {r.avg_range_pct:.2f}%<br>"
                    f"Active Days: {r.active_days}"
                    for r in failed
                ],
                hoverinfo="text",
            )
        )
    if passed:
        fig.add_trace(
            go.Scattergl(
                x=[r.last_close for r in passed],
                y=[r.avg_daily_dollar_volume for r in passed],
                mode="markers",
                name=f"Passed ({len(passed):,})",
                marker=dict(
                    color=COLOR_UP,
                    size=7,
                    line=dict(color=BG_COLOR, width=0.5),
                ),
                text=[
                    f"<b>{r.symbol}</b> (Passed)<br>"
                    f"Close: ${r.last_close:,.2f}<br>"
                    f"Avg Daily $ Vol: ${r.avg_daily_dollar_volume:,.0f}<br>"
                    f"Return: {r.return_pct:+.2f}% | Range: {r.avg_range_pct:.2f}%<br>"
                    f"Active Days: {r.active_days}"
                    for r in passed
                ],
                hoverinfo="text",
            )
        )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=CARD_BG,
        plot_bgcolor=BG_COLOR,
        font=dict(color=TEXT_COLOR, size=11, family=FONT_SANS),
        height=height,
        margin=dict(l=58, r=14, t=28, b=36),
        xaxis=dict(
            title="Last Close ($)",
            type="log",
            gridcolor=GRID_COLOR,
        ),
        yaxis=dict(
            title="Avg Daily $ Vol ($)",
            type="log",
            gridcolor=GRID_COLOR,
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1.0,
            font=dict(size=10),
        ),
    )
    return fig


def _format_bar_category_label(row_ts: datetime, session: str) -> str:
    badge = SESSION_SHORT_BADGE.get(session, session.upper())
    return f"{row_ts.strftime('%Y-%m-%d')} {badge}"


def build_symbol_summary_figure(
    df: pd.DataFrame,
    *,
    timeframe: SummaryTimeframe,
    combined_daily: bool,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
    overlays: Sequence[IndicatorSeries] = (),
    sub_indicators: Sequence[IndicatorSeries] = (),
    subpane_metric: str = "volume",
    title: str = "",
    axis_mode: AxisMode = "compact",
    height: int = 620,
) -> go.Figure:
    """Build the Symbol Inspector candlestick + overlay + switchable sub-pane chart."""
    if df.empty:
        return _empty_figure(
            "Select a symbol and click Load to inspect summary bars.",
            height=height,
            bg=BG_COLOR,
        )

    spec = get_timeframe_spec(timeframe)
    tz_label = timezone_display_label(timezone)
    raw_bar_label = "1s Bars" if spec.source_timeframe == "1Sec" else "1m Bars"
    is_daily_plus = spec.kind in ("daily", "weekly", "monthly")

    ts_list: list[datetime] = []
    for v in df["timestamp"]:
        dt = pd.Timestamp(v).to_pydatetime()
        if isinstance(dt, datetime):
            ts_list.append(dt)
    is_per_session_daily = (
        is_daily_plus
        and not combined_daily
        and "session" in df.columns
        and df["session"].nunique() > 1
    )
    use_category_x = (axis_mode == "compact") or is_per_session_daily

    if use_category_x:
        if is_per_session_daily:
            raw_labels = [
                _format_bar_category_label(ts, str(sess))
                for ts, sess in zip(ts_list, df["session"])
            ]
        elif is_daily_plus:
            raw_labels = [ts.strftime("%Y-%m-%d") for ts in ts_list]
        elif spec.kind == "subminute":
            raw_labels = [ts.strftime("%Y-%m-%d %H:%M:%S") for ts in ts_list]
        else:
            raw_labels = [ts.strftime("%Y-%m-%d %H:%M") for ts in ts_list]
        x_vals: list[object] = list(deduplicate_axis_labels(raw_labels))
        ts_to_x: dict[datetime, object] = dict(zip(ts_list, x_vals))
    else:
        x_vals = list(ts_list)
        ts_to_x = {ts: ts for ts in ts_list}

    has_subpane = subpane_metric in df.columns
    plottable_subs: list[tuple[IndicatorSeries, list[object], list[float]]] = []
    for sub in sub_indicators:
        sub_x = [ts_to_x[t] for t in sub.timestamps if t in ts_to_x]
        sub_y = [v for t, v in zip(sub.timestamps, sub.values) if t in ts_to_x]
        if len(sub_x) >= 2:
            plottable_subs.append((sub, sub_x, sub_y))
    extra_sub_count = len(plottable_subs)
    total_rows = 1 + (1 if has_subpane else 0) + extra_sub_count

    if total_rows == 1:
        row_heights = [1.0]
    elif total_rows == 2:
        row_heights = [0.74, 0.26]
    else:
        sub_share = min(0.45, 0.18 * (total_rows - 1))
        main_share = 1.0 - sub_share
        each_sub = sub_share / (total_rows - 1)
        row_heights = [main_share, *([each_sub] * (total_rows - 1))]

    fig = make_subplots(
        rows=total_rows,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=row_heights,
    )

    hover_texts: list[str] = []
    vwap_list: list[float] = (
        pd.Series(pd.to_numeric(df["vwap"], errors="coerce"), dtype="float64")
        .to_numpy(dtype=np.float64)
        .tolist()
        if "vwap" in df.columns
        else [float("nan")] * len(df)
    )
    dv_list: list[float] = (
        df["dollar_volume"].to_numpy(dtype=np.float64).tolist()
        if "dollar_volume" in df.columns
        else [0.0] * len(df)
    )
    trades_list: list[int] = (
        df["trade_count"].to_numpy(dtype=np.int64).tolist()
        if "trade_count" in df.columns
        else [0] * len(df)
    )
    bars_list: list[int] = (
        df["bar_count"].to_numpy(dtype=np.int64).tolist()
        if "bar_count" in df.columns
        else [0] * len(df)
    )
    sessions_arr = (
        df["session"].astype(str).tolist()
        if "session" in df.columns
        else [""] * len(df)
    )

    for ts, sess, o, h, l, c, v, vw, dv, tr, bc in zip(
        ts_list,
        sessions_arr,
        df["open"].to_numpy(dtype=np.float64).tolist(),
        df["high"].to_numpy(dtype=np.float64).tolist(),
        df["low"].to_numpy(dtype=np.float64).tolist(),
        df["close"].to_numpy(dtype=np.float64).tolist(),
        df["volume"].to_numpy(dtype=np.float64).tolist(),
        vwap_list,
        dv_list,
        trades_list,
        bars_list,
    ):
        if is_daily_plus and not is_per_session_daily:
            hdr_time = ts.strftime("%Y-%m-%d")
        elif spec.kind == "subminute":
            hdr_time = ts.strftime("%Y-%m-%d %H:%M:%S")
        else:
            hdr_time = ts.strftime("%Y-%m-%d %H:%M")
        vw_str = f"{vw:.2f}" if np.isfinite(vw) else "—"
        hover_texts.append(
            f"<b>{hdr_time}</b> [{sess}] · {tz_label}<br>"
            f"O: {o:.2f}  H: {h:.2f}  L: {l:.2f}  C: {c:.2f}<br>"
            f"VWAP: {vw_str} | Vol: {v:,.0f}<br>"
            f"$ Vol: ${dv:,.0f} | Trades: {tr:,} | {raw_bar_label}: {bc:,}"
        )

    fig.add_trace(
        go.Candlestick(
            x=x_vals,
            open=df["open"],
            high=df["high"],
            low=df["low"],
            close=df["close"],
            increasing=dict(line=dict(color=COLOR_UP), fillcolor=COLOR_UP_FILL),
            decreasing=dict(line=dict(color=COLOR_DOWN), fillcolor=COLOR_DOWN_FILL),
            text=hover_texts,
            hoverinfo="text",
            name="Price",
            showlegend=False,
        ),
        row=1,
        col=1,
    )

    # Main-pane indicator overlays (VWAP, SMA, EMA, or any future registered plugin)
    # Require >= 2 display points so a line trace never renders a lone dot on insufficient data.
    for ov in overlays:
        ov_x = [ts_to_x[t] for t in ov.timestamps if t in ts_to_x]
        ov_y = [v for t, v in zip(ov.timestamps, ov.values) if t in ts_to_x]
        if len(ov_x) < 2:
            continue
        fig.add_trace(
            go.Scatter(
                x=ov_x,
                y=ov_y,
                mode="lines",
                name=ov.label or ov.name,
                line=dict(color=ov.color, width=1.6),
                hovertemplate=f"{ov.label or ov.name}: %{{y:.2f}}<extra></extra>",
            ),
            row=1,
            col=1,
        )

    fig.update_yaxes(title_text="Price ($)", gridcolor=GRID_COLOR, row=1, col=1)

    next_row = 2
    if has_subpane:
        sub_label = (
            raw_bar_label
            if subpane_metric == "bar_count"
            else SUBPANE_LABELS.get(subpane_metric, subpane_metric)
        )
        sub_vals = pd.Series(
            pd.to_numeric(df[subpane_metric], errors="coerce"), dtype="float64"
        ).fillna(0.0)
        if subpane_metric in SUBPANE_LABELS:
            bar_colors = np.where(
                df["close"].to_numpy(dtype=float) >= df["open"].to_numpy(dtype=float),
                COLOR_UP,
                COLOR_DOWN,
            )
            fig.add_trace(
                go.Bar(
                    x=x_vals,
                    y=sub_vals,
                    name=sub_label,
                    marker_color=bar_colors,
                    opacity=0.8,
                    hovertemplate=f"{sub_label}: %{{y:,.2f}}<extra></extra>",
                    showlegend=False,
                ),
                row=next_row,
                col=1,
            )
        else:
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=sub_vals,
                    mode="lines",
                    name=sub_label,
                    line=dict(color="#5dade2", width=1.6),
                    hovertemplate=f"{sub_label}: %{{y:,.4f}}<extra></extra>",
                    showlegend=False,
                ),
                row=next_row,
                col=1,
            )
        fig.update_yaxes(title_text=sub_label, gridcolor=GRID_COLOR, row=next_row, col=1)
        next_row += 1

    # Additional pane="sub" indicator plugins (extensible for RSI, ATR, MACD, etc.)
    for sub, sub_x, sub_y in plottable_subs:
        fig.add_trace(
            go.Scatter(
                x=sub_x,
                y=sub_y,
                mode="lines",
                name=sub.label or sub.name,
                line=dict(color=sub.color, width=1.5),
                hovertemplate=f"{sub.label or sub.name}: %{{y:.4f}}<extra></extra>",
                showlegend=False,
            ),
            row=next_row,
            col=1,
        )
        fig.update_yaxes(
            title_text=sub.label or sub.name,
            gridcolor=GRID_COLOR,
            row=next_row,
            col=1,
        )
        next_row += 1

    for row_idx in range(1, total_rows + 1):
        if use_category_x:
            fig.update_xaxes(
                type="category",
                nticks=10,
                tickangle=0,
                gridcolor=GRID_COLOR,
                rangeslider_visible=False,
                autorange=True,
                showspikes=True,
                spikemode="across",
                spikesnap="cursor",
                spikedash="dot",
                spikethickness=1,
                spikecolor="#758696",
                row=row_idx,
                col=1,
            )
        else:
            fig.update_xaxes(
                type="date",
                rangebreaks=[dict(bounds=["sat", "mon"])],
                gridcolor=GRID_COLOR,
                rangeslider_visible=False,
                autorange=True,
                showspikes=True,
                spikemode="across",
                spikesnap="cursor",
                spikedash="dot",
                spikethickness=1,
                spikecolor="#758696",
                row=row_idx,
                col=1,
            )

    fig.update_layout(
        template="plotly_dark",
        title=title or None,
        uirevision=f"{title}:{timezone}:{timeframe}:{combined_daily}:{subpane_metric}:{axis_mode}",
        paper_bgcolor=BG_COLOR,
        plot_bgcolor=BG_COLOR,
        font=dict(color=TEXT_COLOR, size=12, family=FONT_SANS),
        hovermode="x",
        hoverlabel=dict(
            bgcolor=SURFACE_HOVER,
            bordercolor="rgba(255, 255, 255, 0.14)",
            font=dict(color=TEXT_COLOR, size=12, family=FONT_MONO),
            align="left",
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.01,
            xanchor="right",
            x=1.0,
            font=dict(size=11),
        ),
        height=height + max(0, extra_sub_count * 120),
        margin=dict(l=60, r=24, t=42 if title else 24, b=36),
        xaxis_rangeslider_visible=False,
    )
    return fig
