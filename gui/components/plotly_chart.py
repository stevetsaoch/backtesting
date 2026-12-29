"""Plotly candlestick + optional volume chart component."""

from typing import Literal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from nicegui import ui
from plotly.subplots import make_subplots

from gui.components.ui_helpers import (
    ACCENT_ROSE,
    ACCENT_TEAL,
    FONT_MONO,
    FONT_SANS,
    SURFACE_CANVAS,
    SURFACE_HOVER,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)
from gui.models import AxisMode

BG_COLOR = SURFACE_CANVAS
GRID_COLOR = "rgba(255, 255, 255, 0.05)"
TEXT_COLOR = TEXT_PRIMARY
COLOR_UP = ACCENT_TEAL
COLOR_DOWN = ACCENT_ROSE
COLOR_UP_FILL = "rgba(45, 212, 191, 0.88)"
COLOR_DOWN_FILL = "rgba(244, 63, 94, 0.88)"


def _to_naive_et_series(values: pd.Series) -> pd.Series:
    """Convert timestamps to naive America/New_York wall-clock times for Plotly."""
    if values.empty:
        return values
    s = pd.to_datetime(values)
    if s.dt.tz is not None:
        s = s.dt.tz_convert("America/New_York").dt.tz_localize(None)
    return s


def _build_rangebreaks(session: Literal["rth", "eth"]) -> list[dict]:
    rangebreaks: list[dict] = [dict(bounds=["sat", "mon"])]
    if session == "rth":
        rangebreaks.append(dict(bounds=[16 + 1 / 3600, 9.5], pattern="hour"))
    return rangebreaks


def deduplicate_axis_labels(labels: list[str]) -> list[str]:
    """Ensure categorical x-axis labels are strictly unique (guards DST repeats)."""
    counts: dict[str, int] = {}
    out: list[str] = []
    for label in labels:
        seen = counts.get(label, 0) + 1
        counts[label] = seen
        out.append(label if seen == 1 else f"{label} ({seen})")
    return out


def build_plotly_figure(
    df: pd.DataFrame,
    show_volume: bool = True,
    session: Literal["rth", "eth"] = "rth",
    title: str = "",
    axis_mode: AxisMode = "compact",
) -> go.Figure:
    """Build a dark-theme Plotly figure with candlesticks and optional volume subplot."""
    if df.empty:
        fig = go.Figure()
        fig.update_layout(
            template="plotly_dark",
            paper_bgcolor=BG_COLOR,
            plot_bgcolor=BG_COLOR,
            font=dict(color=TEXT_COLOR, family=FONT_SANS),
            height=640,
            annotations=[
                dict(
                    text="No bars loaded — choose a symbol and date range, then click Load.",
                    x=0.5,
                    y=0.5,
                    xref="paper",
                    yref="paper",
                    showarrow=False,
                    font=dict(size=15, color=TEXT_SECONDARY, family=FONT_SANS),
                )
            ],
            xaxis=dict(visible=False),
            yaxis=dict(visible=False),
        )
        return fig

    et_vals = _to_naive_et_series(pd.Series(df["timestamp"]))
    if axis_mode == "compact":
        x_vals: object = deduplicate_axis_labels(
            [pd.Timestamp(t).strftime("%Y-%m-%d %H:%M") for t in et_vals]
        )
    else:
        x_vals = et_vals
    rows = 2 if show_volume else 1
    row_heights = [0.76, 0.24] if show_volume else [1.0]

    fig = make_subplots(
        rows=rows,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=row_heights,
    )

    hover_texts = [
        f"<b>{pd.Timestamp(t).strftime('%b %-d, %Y, %H:%M')}</b><br>"
        f"open: {o:.2f}<br>"
        f"high: {h:.2f}<br>"
        f"low: {l:.2f}<br>"
        f"close: {c:.2f}<br>"
        f"volume: {v:,.0f}"
        for t, o, h, l, c, v in zip(
            et_vals,
            df["open"].to_numpy(),
            df["high"].to_numpy(),
            df["low"].to_numpy(),
            df["close"].to_numpy(),
            df["volume"].to_numpy(),
        )
    ]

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
            name="",
            showlegend=False,
        ),
        row=1,
        col=1,
    )
    fig.update_yaxes(title_text="Price", gridcolor=GRID_COLOR, row=1, col=1)

    if show_volume:
        vol_colors = np.where(
            df["close"].to_numpy() >= df["open"].to_numpy(),
            COLOR_UP,
            COLOR_DOWN,
        )
        fig.add_trace(
            go.Bar(
                x=x_vals,
                y=df["volume"],
                name="Volume",
                marker_color=vol_colors,
                opacity=0.8,
                hoverinfo="skip",
                showlegend=False,
            ),
            row=2,
            col=1,
        )
        fig.update_yaxes(title_text="Vol", gridcolor=GRID_COLOR, row=2, col=1)

    rangebreaks = _build_rangebreaks(session)
    for row_idx in range(1, rows + 1):
        if axis_mode == "compact":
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
                gridcolor=GRID_COLOR,
                rangebreaks=rangebreaks,
                rangeslider_visible=False,
                autorange=True,
                type="date",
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
        uirevision=f"{title}:{session}:{axis_mode}",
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
        height=680 if show_volume else 620,
        margin=dict(l=55, r=24, t=42 if title else 18, b=36),
        xaxis_rangeslider_visible=False,
    )
    return fig


class PlotlyChart:
    """Thin NiceGUI wrapper around `ui.plotly`."""

    def __init__(self, initial_figure: go.Figure | None = None) -> None:
        fig = initial_figure or build_plotly_figure(pd.DataFrame())
        self.plot = ui.plotly(fig).classes("w-full")

    def update(self, fig: go.Figure) -> None:
        self.plot.update_figure(fig)

    def reset_zoom(self) -> None:
        self.plot.run_plot_method("relayout", {"xaxis.autorange": True, "yaxis.autorange": True})
