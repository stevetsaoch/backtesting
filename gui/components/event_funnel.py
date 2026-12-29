"""Plotly horizontal bar chart for the mission opportunity funnel."""

from __future__ import annotations

import plotly.graph_objects as go

from gui.components.plotly_chart import BG_COLOR, GRID_COLOR, TEXT_COLOR
from gui.components.ui_helpers import (
    ACCENT_AMBER,
    ACCENT_CYAN,
    ACCENT_ROSE,
    ACCENT_TEAL,
    ACCENT_VIOLET,
    FONT_SANS,
    SURFACE_CARD,
    TEXT_SECONDARY,
)
from gui.models import FunnelTotals

FUNNEL_BAR_COLORS: tuple[str, ...] = (
    ACCENT_CYAN,   # Universe
    "#60a5fa",     # Watchlist Passed
    ACCENT_TEAL,   # Signals Triggered
    "#34d399",     # Pre-Val Passed
    "#2dd4bf",     # Post-Val Passed
    ACCENT_ROSE,   # Opportunities Dropped
    ACCENT_AMBER,  # Orders Filled
    ACCENT_VIOLET, # Positions Closed
)


def build_event_funnel_figure(funnel: FunnelTotals, *, height: int = 260) -> go.Figure:
    """Build a dark-theme horizontal bar chart from aggregated FunnelTotals."""
    if funnel.is_empty:
        fig = go.Figure()
        fig.update_layout(
            template="plotly_dark",
            paper_bgcolor=BG_COLOR,
            plot_bgcolor=BG_COLOR,
            font=dict(color=TEXT_COLOR, family=FONT_SANS),
            height=height,
            margin=dict(l=16, r=16, t=16, b=16),
            annotations=[
                dict(
                    text="No funnel events loaded for this mission.",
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

    stages: list[tuple[str, int, str]] = [
        ("Universe", funnel.universe_size, FUNNEL_BAR_COLORS[0]),
        ("Watchlist Passed", funnel.watchlist_passed, FUNNEL_BAR_COLORS[1]),
        ("Signals Triggered", funnel.signals_triggered, FUNNEL_BAR_COLORS[2]),
        ("Pre-Val Passed", funnel.pre_validated_passed, FUNNEL_BAR_COLORS[3]),
        ("Post-Val Passed", funnel.post_validated_passed, FUNNEL_BAR_COLORS[4]),
        ("Opportunities Dropped", funnel.opportunities_dropped, FUNNEL_BAR_COLORS[5]),
        ("Orders Filled", funnel.orders_filled, FUNNEL_BAR_COLORS[6]),
        ("Positions Closed", funnel.positions_closed, FUNNEL_BAR_COLORS[7]),
    ]
    # Reverse so Universe sits at the top of the horizontal bar chart
    stages.reverse()
    labels = [s[0] for s in stages]
    values = [s[1] for s in stages]
    colors = [s[2] for s in stages]

    fig = go.Figure(
        data=[
            go.Bar(
                x=values,
                y=labels,
                orientation="h",
                marker=dict(color=colors, line=dict(width=0)),
                text=[f"{v:,}" for v in values],
                textposition="outside",
                cliponaxis=False,
                hovertemplate="%{y}: %{x:,}<extra></extra>",
            )
        ]
    )
    max_val = max(values) if values else 0
    x_upper = max(1.0, max_val * 1.18)

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=SURFACE_CARD,
        plot_bgcolor=SURFACE_CARD,
        font=dict(color=TEXT_COLOR, size=12, family=FONT_SANS),
        height=height,
        margin=dict(l=140, r=48, t=10, b=24),
        xaxis=dict(
            range=[0, x_upper],
            gridcolor=GRID_COLOR,
            zeroline=False,
            showticklabels=True,
        ),
        yaxis=dict(
            gridcolor="rgba(0,0,0,0)",
            automargin=True,
        ),
        showlegend=False,
    )
    return fig
