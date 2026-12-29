"""Table column schemas and DTO-to-row-dict serializers for /events."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from gui.events.formatting import format_duration
from gui.events.orders import build_connected_lifecycle_steps
from gui.models import (
    CATEGORY_LABELS,
    EVENT_CATEGORY_ORDER,
    EVENT_TYPE_CATEGORIES,
    EventRow,
    OrderSummary,
    TradePositionSpan,
)

TABLE_COLUMNS: list[dict[str, Any]] = [
    {"name": "seq", "label": "Seq", "field": "seq", "align": "right", "sortable": True},
    {
        "name": "timestamp_et",
        "label": "Time (ET)",
        "field": "timestamp_et",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "event_type",
        "label": "Event Type",
        "field": "event_type",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "symbol",
        "label": "Symbol",
        "field": "symbol",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "summary",
        "label": "Key Summary",
        "field": "summary",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "ids_label",
        "label": "IDs",
        "field": "ids_label",
        "align": "left",
        "sortable": False,
    },
]

ROWS_PER_PAGE_OPTIONS: list[int] = [25, 50, 100, 200]

ORDER_TABLE_COLUMNS: list[dict[str, Any]] = [
    {
        "name": "created_at_et",
        "label": "Created (ET)",
        "field": "created_at_et",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "symbol",
        "label": "Symbol",
        "field": "symbol",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "order_role",
        "label": "Role",
        "field": "order_role",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "order_side",
        "label": "Side",
        "field": "order_side",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "order_type",
        "label": "Type",
        "field": "order_type",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "quantity",
        "label": "Qty",
        "field": "quantity",
        "align": "right",
        "sortable": True,
    },
    {
        "name": "price_display",
        "label": "Price / Fill",
        "field": "price_display",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "terminal_status",
        "label": "Status",
        "field": "terminal_status",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "position_display",
        "label": "Position",
        "field": "position_display",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "lifetime_label",
        "label": "Lifetime",
        "field": "lifetime_label",
        "align": "right",
        "sortable": True,
    },
    {
        "name": "trade_id",
        "label": "Trade ID",
        "field": "trade_id",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "client_order_id",
        "label": "Order ID",
        "field": "client_order_id",
        "align": "left",
        "sortable": True,
    },
]

LIFETIME_STEP_COLUMNS: list[dict[str, Any]] = [
    {"name": "seq", "label": "Seq", "field": "seq", "align": "right", "sortable": True},
    {
        "name": "status_label",
        "label": "Stage",
        "field": "status_label",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "timestamp_et",
        "label": "Time (ET)",
        "field": "timestamp_et",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "delta_label",
        "label": "+Δ Prev",
        "field": "delta_label",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "elapsed_label",
        "label": "+Elapsed",
        "field": "elapsed_label",
        "align": "right",
        "sortable": False,
    },
    {
        "name": "summary",
        "label": "Details",
        "field": "summary",
        "align": "left",
        "sortable": False,
    },
]


def grouped_event_type_options(available_counts: dict[str, int]) -> dict[str, str]:
    """Build ordered select options grouped by EventCategory with counts."""
    options: dict[str, str] = {}
    for category in EVENT_CATEGORY_ORDER:
        cat_label = CATEGORY_LABELS[category]
        types_in_cat = [
            ev_type
            for ev_type, cat in EVENT_TYPE_CATEGORIES.items()
            if cat == category and ev_type in available_counts
        ]
        for ev_type in sorted(types_in_cat):
            options[ev_type] = f"[{cat_label}] {ev_type} ({available_counts[ev_type]})"
    # Fallback for any unknown event type not listed in EVENT_TYPE_CATEGORIES
    for ev_type in sorted(available_counts.keys()):
        if ev_type not in options:
            options[ev_type] = f"{ev_type} ({available_counts[ev_type]})"
    return options


def orders_to_table_dicts(orders: Sequence[OrderSummary]) -> list[dict[str, Any]]:
    """Serialize OrderSummary DTOs into Quasar table row dictionaries."""
    rows: list[dict[str, Any]] = []
    for o in orders:
        if o.avg_fill_px is not None:
            px_disp = f"fill {o.avg_fill_px}"
        elif o.trigger_price is not None:
            px_disp = f"trig {o.trigger_price}"
        elif o.order_price is not None:
            px_disp = o.order_price
        else:
            px_disp = "MKT"

        pos_disp = "—"
        pos_tone = "none"
        if o.position_status == "OPEN":
            pos_disp = f"OPEN ({o.position_role})"
            pos_tone = "open"
        elif o.position_status == "CLOSED":
            if o.position_pnl is not None:
                try:
                    pnl_val = float(o.position_pnl)
                    sign = "+" if pnl_val > 0 else ""
                    pos_disp = f"CLOSED {sign}{o.position_pnl}"
                    pos_tone = "win" if pnl_val >= 0 else "loss"
                except ValueError:
                    pos_disp = f"CLOSED {o.position_pnl}"
                    pos_tone = "open"
            else:
                pos_disp = f"CLOSED ({o.position_role})"
                pos_tone = "open"

        rows.append(
            {
                "client_order_id": o.client_order_id,
                "trade_id": o.trade_id or "—",
                "created_at_et": o.created_at_et,
                "symbol": o.symbol,
                "order_role": o.order_role,
                "order_side": o.order_side,
                "order_type": o.order_type,
                "quantity": o.quantity,
                "price_display": px_disp,
                "terminal_status": o.terminal_status,
                "position_display": pos_disp,
                "position_tone": pos_tone,
                "lifetime_label": o.lifetime_label,
                "lifetime_s": o.lifetime_s,
            }
        )
    return rows


def order_steps_to_table_dicts(
    order: OrderSummary,
    position_spans: Sequence[TradePositionSpan] = (),
) -> list[dict[str, Any]]:
    """Serialize connected order lifecycle steps into Quasar table row dictionaries."""
    steps = build_connected_lifecycle_steps(order, position_spans)
    return [
        {
            "seq": s.seq,
            "status_label": s.status_label,
            "event_type": s.event_type,
            "timestamp_et": s.timestamp_et,
            "delta_label": f"+{format_duration(s.delta_s)}",
            "elapsed_label": f"+{format_duration(s.elapsed_s)}",
            "summary": s.summary,
        }
        for s in steps
    ]


def rows_to_table_dicts(rows: Sequence[EventRow]) -> list[dict[str, Any]]:
    """Serialize EventRow DTOs into Quasar table row dictionaries."""
    return [
        {
            "seq": r.seq,
            "timestamp_et": r.timestamp_et,
            "event_type": r.event_type,
            "category": r.category,
            "symbol": r.symbol or "—",
            "summary": r.summary,
            "ids_label": r.ids_label,
        }
        for r in rows
    ]
