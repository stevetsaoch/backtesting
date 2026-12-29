"""Pure in-memory filtering helpers for events and orders."""

from __future__ import annotations

from collections.abc import Sequence

from gui.models import EventRow, OrderSummary, TraceFilter


def filter_order_summaries(
    orders: Sequence[OrderSummary],
    *,
    symbol: str | None = None,
    role: str | None = None,
    status: str | None = None,
    side: str | None = None,
    search_query: str = "",
) -> list[OrderSummary]:
    """Filter preloaded OrderSummary items strictly in memory."""
    sym = symbol.strip() if symbol and symbol.strip() else None
    role_f = role.strip() if role and role.strip() else None
    status_f = status.strip() if status and status.strip() else None
    side_f = side.strip() if side and side.strip() else None
    needle = search_query.strip().lower()

    result: list[OrderSummary] = []
    for order in orders:
        if sym is not None and order.symbol != sym:
            continue
        if role_f is not None and order.order_role != role_f:
            continue
        if status_f is not None and order.terminal_status != status_f:
            continue
        if side_f is not None and order.order_side != side_f:
            continue
        if needle and needle not in order.search_blob:
            continue
        result.append(order)
    return result


def filter_event_rows(
    rows: Sequence[EventRow],
    *,
    event_types: Sequence[str] | None = None,
    symbol: str | None = None,
    date_et: str | None = None,
    search_query: str = "",
    trace: TraceFilter | None = None,
) -> list[EventRow]:
    """Filter preloaded EventRow items strictly in memory."""
    type_set = set(event_types) if event_types else None
    needle = search_query.strip().lower()
    sym_filter = symbol.strip() if symbol and symbol.strip() else None
    date_filter = date_et.strip() if date_et and date_et.strip() else None

    result: list[EventRow] = []
    for row in rows:
        if type_set is not None and row.event_type not in type_set:
            continue
        if sym_filter is not None and row.symbol != sym_filter:
            continue
        if date_filter is not None and row.date_et != date_filter:
            continue
        if trace is not None and getattr(row, trace.field) != trace.value:
            continue
        if needle and needle not in row.search_blob:
            continue
        result.append(row)
    return result
