"""Plotly timeline builder for visualizing an order or full trade-group lifetime."""

from __future__ import annotations

import datetime
from collections.abc import Sequence

import plotly.graph_objects as go

from gui.components.plotly_chart import BG_COLOR, GRID_COLOR, TEXT_COLOR
from gui.components.ui_helpers import (
    ACCENT_AMBER,
    ACCENT_CYAN,
    ACCENT_ROSE,
    ACCENT_TEAL,
    ACCENT_VIOLET,
    FONT_MONO,
    FONT_SANS,
    SURFACE_CARD,
    SURFACE_HOVER,
    TEXT_SECONDARY,
)
from gui.event_loader import ET_TZ, format_duration
from gui.models import OrderSummary, TradePositionSpan

PANEL_BG_COLOR = SURFACE_CARD

STEP_COLORS: dict[str, str] = {
    "order_created": "#90a4ae",
    "order_submitted": ACCENT_CYAN,
    "order_accepted": "#22d3ee",
    "order_partially_filled": ACCENT_AMBER,
    "order_filled": ACCENT_TEAL,
    "order_canceled": "#fb923c",
    "order_rejected": ACCENT_ROSE,
    "order_expired": ACCENT_ROSE,
    "position_opened": ACCENT_VIOLET,
    "position_closed": ACCENT_TEAL,
}

STATUS_LINE_COLORS: dict[str, str] = {
    "CREATED": "#90a4ae",
    "SUBMITTED": ACCENT_CYAN,
    "ACCEPTED": "#22d3ee",
    "PARTIALLY_FILLED": ACCENT_AMBER,
    "FILLED": ACCENT_TEAL,
    "CANCELED": "#fb923c",
    "REJECTED": ACCENT_ROSE,
    "EXPIRED": ACCENT_ROSE,
}

POSITION_COLOR = ACCENT_VIOLET
POSITION_WIN_COLOR = ACCENT_TEAL
POSITION_LOSS_COLOR = ACCENT_ROSE
CONNECTOR_COLOR = "#90a4ae"


def _position_bar_color(pos: TradePositionSpan) -> str:
    if pos.status == "OPEN" or pos.realized_pnl is None:
        return POSITION_COLOR
    try:
        return POSITION_WIN_COLOR if float(pos.realized_pnl) >= 0.0 else POSITION_LOSS_COLOR
    except ValueError:
        return POSITION_COLOR


def _epoch_ms_to_et_dt(epoch_ms: int) -> datetime.datetime:
    """Convert UTC epoch milliseconds into a naive ET datetime for Plotly axes."""
    return (
        datetime.datetime.fromtimestamp(epoch_ms / 1000.0, tz=datetime.timezone.utc)
        .astimezone(ET_TZ)
        .replace(tzinfo=None)
    )


def _lane_label(order: OrderSummary, *, is_selected: bool) -> str:
    prefix = "▶ " if is_selected else ""
    short_id = order.client_order_id.split("-")[-1] if "-" in order.client_order_id else order.client_order_id
    return f"{prefix}{order.order_role} {order.order_side} {order.order_type} (#{short_id})"


def _empty_lifetime_figure(message: str, *, height: int) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=PANEL_BG_COLOR,
        plot_bgcolor=PANEL_BG_COLOR,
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


def build_order_lifetime_figure(
    order: OrderSummary | None,
    *,
    sibling_orders: Sequence[OrderSummary] = (),
    position_spans: Sequence[TradePositionSpan] = (),
    show_trade_group: bool = False,
    height: int = 300,
) -> go.Figure:
    """Build a dark-theme Plotly timeline for a single order or its correlated trade group."""
    if order is None:
        return _empty_lifetime_figure(
            "Select an order above to visualize its lifetime.", height=height
        )

    if show_trade_group and sibling_orders:
        orders_to_plot: list[OrderSummary] = list(sibling_orders)
        if all(o.client_order_id != order.client_order_id for o in orders_to_plot):
            orders_to_plot.insert(0, order)
    else:
        orders_to_plot = [order]

    # Collect swimlanes (top-to-bottom order; reversed for Plotly y-axis categories)
    lanes: list[tuple[str, OrderSummary | None, TradePositionSpan | None]] = []
    for o in orders_to_plot:
        lanes.append(
            (_lane_label(o, is_selected=(o.client_order_id == order.client_order_id)), o, None)
        )

    # Include Position lanes:
    # - In Full Trade Group mode: all position spans for the trade
    # - In Single Order mode: auto-connect directly linked position when this order filled
    positions_to_plot: list[TradePositionSpan] = []
    if show_trade_group:
        positions_to_plot = list(position_spans)
    elif (
        order.terminal_status in ("FILLED", "PARTIALLY_FILLED")
        and order.position_role in ("opens", "closes")
    ):
        positions_to_plot = [
            pos
            for pos in position_spans
            if pos.opening_order_id == order.client_order_id
            or pos.closing_order_id == order.client_order_id
        ]

    for pos in positions_to_plot:
        pos_label = f"Position {pos.side} ({pos.symbol})"
        lanes.append((pos_label, None, pos))

    # Reverse so the first order appears at the top
    lanes.reverse()

    all_epochs_ms: list[int] = []
    for _, o, pos in lanes:
        if o is not None:
            all_epochs_ms.extend(step.timestamp_epoch_ms for step in o.steps)
        elif pos is not None:
            all_epochs_ms.append(pos.opened_epoch_ms)
            if pos.closed_epoch_ms is not None:
                all_epochs_ms.append(pos.closed_epoch_ms)

    if not all_epochs_ms:
        return _empty_lifetime_figure(
            "Selected order has no lifecycle events.", height=height
        )

    min_ms = min(all_epochs_ms)
    max_ms = max(all_epochs_ms)
    span_ms = max_ms - min_ms

    # Handle instant-fill / zero-duration orders cleanly by padding the time axis
    if span_ms == 0:
        pad_ms = 2_000
    else:
        pad_ms = max(1_000, int(span_ms * 0.08))

    x_start = _epoch_ms_to_et_dt(min_ms - pad_ms)
    x_end = _epoch_ms_to_et_dt(max_ms + pad_ms)

    fig = go.Figure()
    lane_names = [lane[0] for lane in lanes]
    order_fill_anchor: dict[str, tuple[datetime.datetime, str]] = {}
    position_anchors: list[
        tuple[TradePositionSpan, str, datetime.datetime, datetime.datetime | None]
    ] = []
    annotations: list[dict[str, object]] = []

    # Threshold below which two events on the same lane would visually collide on the x-axis
    total_plot_ms = max(1, (max_ms + pad_ms) - (min_ms - pad_ms))
    cluster_tol_ms = max(1_000, int(total_plot_ms * 0.04))
    label_close_tol_ms = max(2_000, int(total_plot_ms * 0.14))

    for lane_name, o, pos in lanes:
        if o is not None and o.steps:
            line_color = STATUS_LINE_COLORS.get(o.terminal_status, "#90a4ae")
            first_ms = o.steps[0].timestamp_epoch_ms
            last_ms = o.steps[-1].timestamp_epoch_ms

            # Duration bar connecting first -> terminal event
            if last_ms > first_ms:
                fig.add_trace(
                    go.Scatter(
                        x=[_epoch_ms_to_et_dt(first_ms), _epoch_ms_to_et_dt(last_ms)],
                        y=[lane_name, lane_name],
                        mode="lines",
                        line=dict(color=line_color, width=6),
                        opacity=0.45,
                        hoverinfo="skip",
                        showlegend=False,
                    )
                )

            # Group visually co-located steps into clusters so labels never overlap
            clusters: list[list[int]] = []
            for idx, step in enumerate(o.steps):
                if (
                    clusters
                    and (
                        step.timestamp_epoch_ms
                        - o.steps[clusters[-1][0]].timestamp_epoch_ms
                    )
                    <= cluster_tol_ms
                ):
                    clusters[-1].append(idx)
                else:
                    clusters.append([idx])

            step_xs: list[datetime.datetime] = []
            step_ys: list[str] = []
            step_colors: list[str] = []
            step_hovers: list[str] = []

            n_steps = len(o.steps)
            # Only spread markers horizontally when the entire figure is zero-span
            same_ts_global = span_ms == 0 and n_steps > 1
            for idx, step in enumerate(o.steps):
                if same_ts_global:
                    offset_ms = int(((idx / (n_steps - 1)) - 0.5) * 1_200)
                    plot_dt = _epoch_ms_to_et_dt(step.timestamp_epoch_ms + offset_ms)
                else:
                    plot_dt = _epoch_ms_to_et_dt(step.timestamp_epoch_ms)

                if step.event_type in ("order_filled", "order_partially_filled"):
                    order_fill_anchor[o.client_order_id] = (plot_dt, lane_name)

                step_xs.append(plot_dt)
                step_ys.append(lane_name)
                step_colors.append(STEP_COLORS.get(step.event_type, "#90a4ae"))
                step_hovers.append(
                    f"<b>{step.status_label}</b> (seq #{step.seq})<br>"
                    f"Order: {o.client_order_id}<br>"
                    f"Time (ET): {step.timestamp_et}<br>"
                    f"Elapsed: +{format_duration(step.elapsed_s)} (Δ +{format_duration(step.delta_s)})<br>"
                    f"{step.summary}"
                )

            fig.add_trace(
                go.Scatter(
                    x=step_xs,
                    y=step_ys,
                    mode="markers",
                    marker=dict(
                        size=12 if o.client_order_id == order.client_order_id else 10,
                        color=step_colors,
                        line=dict(color=BG_COLOR, width=1.5),
                    ),
                    hovertext=step_hovers,
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
                )
            )

            # Build non-overlapping pill annotations per cluster
            if same_ts_global:
                # Markers are visually spread across the padded axis; alternate above/below
                for idx, step in enumerate(o.steps):
                    yshift = 20 if idx % 2 == 0 else -22
                    annotations.append(
                        dict(
                            x=step_xs[idx],
                            y=lane_name,
                            text=step.status_label,
                            showarrow=False,
                            yshift=yshift,
                            font=dict(size=11, color="#e6edf3"),
                            bgcolor="rgba(24, 28, 39, 0.85)",
                            borderpad=3,
                        )
                    )
            else:
                prev_cluster_ms: int | None = None
                prev_above = False
                for c_idx, idxs in enumerate(clusters):
                    # In trade-group mode, label first & last cluster to keep chart crisp
                    if show_trade_group and c_idx not in (0, len(clusters) - 1):
                        continue
                    labels = [o.steps[i].status_label for i in idxs]
                    # Deduplicate consecutive identical labels (e.g. multiple partial fills)
                    deduped: list[str] = []
                    for lbl in labels:
                        if not deduped or deduped[-1] != lbl:
                            deduped.append(lbl)
                    merged_text = " → ".join(deduped)
                    anchor_idx = idxs[-1]
                    anchor_ms = o.steps[anchor_idx].timestamp_epoch_ms
                    too_close = (
                        prev_cluster_ms is not None
                        and (anchor_ms - prev_cluster_ms) <= label_close_tol_ms
                    )
                    place_above = (not prev_above) if too_close else True
                    yshift = 22 if place_above else -24
                    annotations.append(
                        dict(
                            x=step_xs[anchor_idx],
                            y=lane_name,
                            text=merged_text,
                            showarrow=False,
                            yshift=yshift,
                            font=dict(size=11, color="#e6edf3"),
                            bgcolor="rgba(24, 28, 39, 0.88)",
                            borderpad=3,
                        )
                    )
                    prev_cluster_ms = anchor_ms
                    prev_above = place_above
        elif pos is not None:
            open_dt = _epoch_ms_to_et_dt(pos.opened_epoch_ms)
            close_dt = (
                _epoch_ms_to_et_dt(pos.closed_epoch_ms)
                if pos.closed_epoch_ms is not None
                else None
            )
            bar_color = _position_bar_color(pos)
            pnl_str = f"PnL={pos.realized_pnl}" if pos.realized_pnl is not None else "OPEN"
            dur_str = format_duration(pos.duration_s) if pos.duration_s is not None else "open"
            qty_str = f"qty={pos.quantity} | " if pos.quantity else ""
            hover = (
                f"<b>Position {pos.side}</b> ({pos.position_id})<br>"
                f"{qty_str}Entry: {pos.entry_px or '—'} → Exit: {pos.exit_px or '—'}<br>"
                f"{pnl_str} | MAE={pos.mae or '—'} | MFE={pos.mfe or '—'}<br>"
                f"Opened (ET): {pos.opened_at_et}<br>"
                f"Closed (ET): {pos.closed_at_et or '—'} ({dur_str})"
            )
            end_dt = close_dt if close_dt is not None else x_end
            end_label = (
                f"Closed ({pos.realized_pnl})"
                if pos.status == "CLOSED" and pos.realized_pnl is not None
                else ("Closed" if pos.status == "CLOSED" else "Open")
            )
            fig.add_trace(
                go.Scatter(
                    x=[open_dt, end_dt],
                    y=[lane_name, lane_name],
                    mode="lines+markers",
                    line=dict(color=bar_color, width=8),
                    marker=dict(size=11, color=bar_color, symbol="diamond"),
                    hovertext=[hover, hover],
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
                )
            )

            end_ms = pos.closed_epoch_ms if pos.closed_epoch_ms is not None else (max_ms + pad_ms)
            if (end_ms - pos.opened_epoch_ms) <= cluster_tol_ms:
                annotations.append(
                    dict(
                        x=open_dt,
                        y=lane_name,
                        text=f"Opened → {end_label}",
                        showarrow=False,
                        yshift=-24,
                        font=dict(size=11, color="#e6edf3"),
                        bgcolor="rgba(24, 28, 39, 0.88)",
                        borderpad=3,
                    )
                )
            else:
                close_yshift = (
                    -24
                    if (end_ms - pos.opened_epoch_ms) <= label_close_tol_ms
                    else 22
                )
                annotations.append(
                    dict(
                        x=open_dt,
                        y=lane_name,
                        text="Opened",
                        showarrow=False,
                        yshift=22,
                        font=dict(size=11, color="#e6edf3"),
                        bgcolor="rgba(24, 28, 39, 0.88)",
                        borderpad=3,
                    )
                )
                annotations.append(
                    dict(
                        x=end_dt,
                        y=lane_name,
                        text=end_label,
                        showarrow=False,
                        yshift=close_yshift,
                        font=dict(size=11, color="#e6edf3"),
                        bgcolor="rgba(24, 28, 39, 0.88)",
                        borderpad=3,
                    )
                )
            position_anchors.append((pos, lane_name, open_dt, close_dt))

    # Draw dashed handoff connectors linking Filled Order -> Position Opened / Closed
    for pos, pos_lane, open_dt, close_dt in position_anchors:
        if pos.opening_order_id in order_fill_anchor:
            fill_dt, ord_lane = order_fill_anchor[pos.opening_order_id]
            fig.add_trace(
                go.Scatter(
                    x=[fill_dt, open_dt],
                    y=[ord_lane, pos_lane],
                    mode="lines",
                    line=dict(color=POSITION_WIN_COLOR, width=2, dash="dot"),
                    hovertext=[
                        f"Order Filled ({pos.opening_order_id}) → Position Opened ({pos.position_id})",
                        f"Order Filled ({pos.opening_order_id}) → Position Opened ({pos.position_id})",
                    ],
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
                )
            )
        if (
            pos.closing_order_id is not None
            and close_dt is not None
            and pos.closing_order_id in order_fill_anchor
        ):
            close_fill_dt, close_ord_lane = order_fill_anchor[pos.closing_order_id]
            fig.add_trace(
                go.Scatter(
                    x=[close_fill_dt, close_dt],
                    y=[close_ord_lane, pos_lane],
                    mode="lines",
                    line=dict(color=CONNECTOR_COLOR, width=2, dash="dot"),
                    hovertext=[
                        f"Closing Order Filled ({pos.closing_order_id}) → Position Closed ({pos.position_id})",
                        f"Closing Order Filled ({pos.closing_order_id}) → Position Closed ({pos.position_id})",
                    ],
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
                )
            )

    computed_height = min(520, max(height, 180 + len(lanes) * 76))

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=PANEL_BG_COLOR,
        plot_bgcolor=PANEL_BG_COLOR,
        font=dict(color=TEXT_COLOR, size=11, family=FONT_SANS),
        hoverlabel=dict(
            bgcolor=SURFACE_HOVER,
            bordercolor="rgba(255, 255, 255, 0.14)",
            font=dict(color=TEXT_COLOR, size=11, family=FONT_MONO),
        ),
        height=computed_height,
        margin=dict(l=185 if show_trade_group else 165, r=40, t=48, b=48),
        annotations=annotations,
        xaxis=dict(
            range=[x_start, x_end],
            gridcolor=GRID_COLOR,
            zeroline=False,
            title=dict(text="Time (ET)", font=dict(size=11, color=TEXT_SECONDARY)),
        ),
        yaxis=dict(
            categoryorder="array",
            categoryarray=lane_names,
            range=[-0.65, len(lanes) - 0.35],
            gridcolor="rgba(255,255,255,0.04)",
            automargin=True,
        ),
        showlegend=False,
    )
    return fig
