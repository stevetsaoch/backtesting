"""Plotly timeline builder for visualizing an order or full trade-group lifetime."""

from __future__ import annotations

import datetime
from collections.abc import Sequence

import plotly.graph_objects as go

from gui.components.plotly_chart import BG_COLOR, GRID_COLOR, TEXT_COLOR
from gui.event_loader import ET_TZ, format_duration
from gui.models import OrderSummary, TradePositionSpan

PANEL_BG_COLOR = "#181c27"

STEP_COLORS: dict[str, str] = {
    "order_created": "#90a4ae",
    "order_submitted": "#42a5f5",
    "order_accepted": "#26c6da",
    "order_partially_filled": "#ffa726",
    "order_filled": "#26a69a",
    "order_canceled": "#ff7043",
    "order_rejected": "#ef5350",
    "order_expired": "#ef5350",
    "position_opened": "#ab47bc",
    "position_closed": "#26a69a",
}

STATUS_LINE_COLORS: dict[str, str] = {
    "CREATED": "#90a4ae",
    "SUBMITTED": "#42a5f5",
    "ACCEPTED": "#26c6da",
    "PARTIALLY_FILLED": "#ffa726",
    "FILLED": "#26a69a",
    "CANCELED": "#ff7043",
    "REJECTED": "#ef5350",
    "EXPIRED": "#ef5350",
}

POSITION_COLOR = "#ab47bc"
POSITION_WIN_COLOR = "#26a69a"
POSITION_LOSS_COLOR = "#ef5350"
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
        font=dict(color=TEXT_COLOR),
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
                font=dict(size=13, color="#8b949e"),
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
    height: int = 240,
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

            # Plot milestone markers (slightly spread visual x if multiple steps share identical ms)
            step_xs: list[datetime.datetime] = []
            step_ys: list[str] = []
            step_colors: list[str] = []
            step_texts: list[str] = []
            step_hovers: list[str] = []

            n_steps = len(o.steps)
            same_ts = last_ms == first_ms and n_steps > 1
            for idx, step in enumerate(o.steps):
                if same_ts:
                    # Spread within +/- 600ms visually while hover shows exact timestamp_et
                    offset_ms = int(((idx / (n_steps - 1)) - 0.5) * 1_200)
                    plot_dt = _epoch_ms_to_et_dt(step.timestamp_epoch_ms + offset_ms)
                else:
                    plot_dt = _epoch_ms_to_et_dt(step.timestamp_epoch_ms)

                if step.event_type in ("order_filled", "order_partially_filled"):
                    order_fill_anchor[o.client_order_id] = (plot_dt, lane_name)

                step_xs.append(plot_dt)
                step_ys.append(lane_name)
                step_colors.append(STEP_COLORS.get(step.event_type, "#90a4ae"))
                # Show short text labels on milestones in single-order mode or on terminal steps
                if not show_trade_group or idx in (0, n_steps - 1):
                    step_texts.append(step.status_label)
                else:
                    step_texts.append("")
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
                    mode="markers+text",
                    marker=dict(
                        size=12 if o.client_order_id == order.client_order_id else 10,
                        color=step_colors,
                        line=dict(color=BG_COLOR, width=1.5),
                    ),
                    text=step_texts,
                    textposition="top center",
                    textfont=dict(size=10, color=TEXT_COLOR),
                    hovertext=step_hovers,
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
                )
            )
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
                    mode="lines+markers+text",
                    line=dict(color=bar_color, width=8),
                    marker=dict(size=11, color=bar_color, symbol="diamond"),
                    text=["Opened", end_label],
                    textposition="top center",
                    textfont=dict(size=10, color=TEXT_COLOR),
                    hovertext=[hover, hover],
                    hovertemplate="%{hovertext}<extra></extra>",
                    showlegend=False,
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

    computed_height = min(420, max(height, 140 + len(lanes) * 52))

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=PANEL_BG_COLOR,
        plot_bgcolor=PANEL_BG_COLOR,
        font=dict(color=TEXT_COLOR, size=11),
        height=computed_height,
        margin=dict(l=180 if show_trade_group else 160, r=28, t=24, b=36),
        xaxis=dict(
            range=[x_start, x_end],
            gridcolor=GRID_COLOR,
            zeroline=False,
            title=dict(text="Time (ET)", font=dict(size=11, color="#8b949e")),
        ),
        yaxis=dict(
            categoryorder="array",
            categoryarray=lane_names,
            gridcolor="rgba(255,255,255,0.04)",
            automargin=True,
        ),
        showlegend=False,
    )
    return fig
