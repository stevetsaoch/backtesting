"""Order and position lifecycle aggregation for the /events dashboard."""

from __future__ import annotations

import datetime
from collections.abc import Sequence

from event.schemas import (
    EventEnvelope,
    EventType,
    OrderAcceptedPayload,
    OrderCanceledPayload,
    OrderCreatedPayload,
    OrderExpiredPayload,
    OrderFilledPayload,
    OrderPartiallyFilledPayload,
    OrderRejectedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
)
from gui.events.formatting import (
    UTC_TZ,
    fmt_decimal_opt,
    format_duration,
    format_et_timestamp,
    format_utc_timestamp,
    summarize_payload,
    to_epoch_ms,
)
from gui.models import (
    OrderLifecycleStep,
    OrderPositionRole,
    OrderSummary,
    OrderTerminalStatus,
    PositionStatus,
    TradePositionSpan,
)

_ORDER_EVENT_TO_STATUS: dict[EventType, tuple[OrderTerminalStatus, str]] = {
    EventType.ORDER_CREATED: ("CREATED", "Created"),
    EventType.ORDER_SUBMITTED: ("SUBMITTED", "Submitted"),
    EventType.ORDER_ACCEPTED: ("ACCEPTED", "Accepted"),
    EventType.ORDER_PARTIALLY_FILLED: ("PARTIALLY_FILLED", "Partially Filled"),
    EventType.ORDER_FILLED: ("FILLED", "Filled"),
    EventType.ORDER_CANCELED: ("CANCELED", "Canceled"),
    EventType.ORDER_REJECTED: ("REJECTED", "Rejected"),
    EventType.ORDER_EXPIRED: ("EXPIRED", "Expired"),
}


def _correlate_positions(
    ordered: Sequence[EventEnvelope],
) -> tuple[
    dict[str, list[TradePositionSpan]],
    dict[str, TradePositionSpan],
    dict[str, TradePositionSpan],
    dict[str, str],
    dict[str, str],
]:
    pos_open_by_key: dict[tuple[str, str], EventEnvelope] = {}
    positions_by_trade: dict[str, list[TradePositionSpan]] = {}
    span_by_opening_order: dict[str, TradePositionSpan] = {}
    span_by_closing_order: dict[str, TradePositionSpan] = {}
    position_id_by_trade: dict[str, str] = {}
    position_id_by_order: dict[str, str] = {}

    for ev in ordered:
        if isinstance(ev.payload, PositionOpenedPayload):
            tid = ev.trade_id or ev.payload.opening_order_id
            pid = ev.position_id or tid
            pos_open_by_key[(tid, pid)] = ev
            position_id_by_trade[tid] = pid
            position_id_by_order[ev.payload.opening_order_id] = pid
        elif isinstance(ev.payload, PositionClosedPayload):
            tid = ev.trade_id or ev.payload.opening_order_id
            pid = ev.position_id or position_id_by_trade.get(tid) or tid
            position_id_by_trade[tid] = pid
            position_id_by_order[ev.payload.opening_order_id] = pid
            if ev.payload.closing_order_id:
                position_id_by_order[ev.payload.closing_order_id] = pid
            opened_ev = pos_open_by_key.pop((tid, pid), None)
            closed_et, _ = format_et_timestamp(ev.timestamp_utc)
            closed_ms = to_epoch_ms(ev.timestamp_utc)
            if opened_ev is not None and isinstance(opened_ev.payload, PositionOpenedPayload):
                opened_et, _ = format_et_timestamp(opened_ev.timestamp_utc)
                opened_ms = to_epoch_ms(opened_ev.timestamp_utc)
                side = opened_ev.payload.side
                open_seq = opened_ev.seq
                # Prefer PositionOpened quantity since PositionClosed.quantity is remaining open qty (0)
                qty_val = (
                    opened_ev.payload.quantity
                    if opened_ev.payload.quantity is not None
                    else ev.payload.quantity
                )
                init_stop = fmt_decimal_opt(opened_ev.payload.initial_stop_px)
            else:
                opened_et = closed_et
                opened_ms = closed_ms
                side = "—"
                open_seq = ev.seq
                qty_val = ev.payload.quantity
                init_stop = None
            dur_s = (
                ev.payload.duration_s
                if ev.payload.duration_s is not None
                else max(0.0, (closed_ms - opened_ms) / 1000.0)
            )
            span = TradePositionSpan(
                trade_id=tid,
                position_id=pid,
                opening_order_id=ev.payload.opening_order_id,
                closing_order_id=ev.payload.closing_order_id,
                status="CLOSED",
                symbol=ev.symbol or "—",
                side=side,
                quantity=fmt_decimal_opt(qty_val),
                initial_stop_px=init_stop,
                entry_px=fmt_decimal_opt(ev.payload.entry_px),
                exit_px=fmt_decimal_opt(ev.payload.exit_px),
                realized_pnl=fmt_decimal_opt(ev.payload.realized_pnl),
                commission_total=fmt_decimal_opt(ev.payload.commission_total),
                mae=fmt_decimal_opt(ev.payload.mae),
                mfe=fmt_decimal_opt(ev.payload.mfe),
                exit_reason=ev.payload.exit_reason,
                holding_days=ev.payload.holding_days,
                opened_at_et=opened_et,
                closed_at_et=closed_et,
                opened_epoch_ms=opened_ms,
                closed_epoch_ms=closed_ms,
                duration_s=dur_s,
                open_seq=open_seq,
                close_seq=ev.seq,
            )
            positions_by_trade.setdefault(tid, []).append(span)
            span_by_opening_order[span.opening_order_id] = span
            if span.closing_order_id:
                span_by_closing_order[span.closing_order_id] = span

    # Include any still-open positions that never received position_closed
    for (tid, pid), opened_ev in pos_open_by_key.items():
        if isinstance(opened_ev.payload, PositionOpenedPayload):
            opened_et, _ = format_et_timestamp(opened_ev.timestamp_utc)
            opened_ms = to_epoch_ms(opened_ev.timestamp_utc)
            span = TradePositionSpan(
                trade_id=tid,
                position_id=pid,
                opening_order_id=opened_ev.payload.opening_order_id,
                status="OPEN",
                symbol=opened_ev.symbol or "—",
                side=opened_ev.payload.side,
                quantity=fmt_decimal_opt(opened_ev.payload.quantity),
                initial_stop_px=fmt_decimal_opt(opened_ev.payload.initial_stop_px),
                entry_px=fmt_decimal_opt(opened_ev.payload.entry_px),
                opened_at_et=opened_et,
                opened_epoch_ms=opened_ms,
                open_seq=opened_ev.seq,
            )
            positions_by_trade.setdefault(tid, []).append(span)
            span_by_opening_order[span.opening_order_id] = span

    return (
        positions_by_trade,
        span_by_opening_order,
        span_by_closing_order,
        position_id_by_trade,
        position_id_by_order,
    )


def _build_single_order_summary(
    coid: str,
    evs: Sequence[EventEnvelope],
    positions_by_trade: dict[str, list[TradePositionSpan]],
    span_by_opening_order: dict[str, TradePositionSpan],
    span_by_closing_order: dict[str, TradePositionSpan],
    position_id_by_trade: dict[str, str],
    position_id_by_order: dict[str, str],
) -> OrderSummary:
    first_ev = evs[0]
    last_ev = evs[-1]
    first_ms = to_epoch_ms(first_ev.timestamp_utc)
    last_ms = to_epoch_ms(last_ev.timestamp_utc)

    trade_id: str | None = None
    venue_order_id: str | None = None
    position_id: str | None = position_id_by_order.get(coid)
    symbol: str = "—"
    order_role = "unknown"
    order_side = "—"
    order_type = "—"
    parent_order_id: str | None = None
    child_order_id: str | None = None
    quantity = "—"
    order_price: str | None = None
    trigger_price: str | None = None
    filled_qty: str | None = None
    avg_fill_px: str | None = None
    commission: str | None = None
    terminal_status: OrderTerminalStatus = "CREATED"
    reason: str | None = None

    steps: list[OrderLifecycleStep] = []
    prev_ms = first_ms

    for ev in evs:
        if ev.trade_id and trade_id is None:
            trade_id = ev.trade_id
        if ev.symbol and symbol == "—":
            symbol = ev.symbol
        if ev.position_id and position_id is None:
            position_id = ev.position_id

        status_code, status_label = _ORDER_EVENT_TO_STATUS[ev.event_type]
        terminal_status = status_code
        payload = ev.payload

        if isinstance(payload, OrderCreatedPayload):
            order_role = payload.order_role
            order_side = payload.order_side
            order_type = payload.order_type
            quantity = fmt_decimal_opt(payload.quantity) or "—"
            order_price = fmt_decimal_opt(payload.price)
            trigger_price = fmt_decimal_opt(payload.trigger_price)
            parent_order_id = payload.parent_order_id
            child_order_id = payload.child_order_id
        elif isinstance(payload, OrderAcceptedPayload):
            if payload.venue_order_id:
                venue_order_id = payload.venue_order_id
        elif isinstance(payload, OrderPartiallyFilledPayload):
            filled_qty = fmt_decimal_opt(payload.last_qty)
            avg_fill_px = fmt_decimal_opt(payload.last_px)
            if payload.commission is not None:
                commission = fmt_decimal_opt(payload.commission)
        elif isinstance(payload, OrderFilledPayload):
            qty_val = payload.total_qty if payload.total_qty is not None else payload.last_qty
            px_val = payload.avg_px if payload.avg_px is not None else payload.last_px
            filled_qty = fmt_decimal_opt(qty_val)
            avg_fill_px = fmt_decimal_opt(px_val)
            if payload.commission is not None:
                commission = fmt_decimal_opt(payload.commission)
        elif isinstance(
            payload,
            (OrderCanceledPayload, OrderRejectedPayload, OrderExpiredPayload),
        ):
            if payload.reason:
                reason = payload.reason

        step_ms = to_epoch_ms(ev.timestamp_utc)
        step_et, _ = format_et_timestamp(ev.timestamp_utc)
        step_utc = format_utc_timestamp(ev.timestamp_utc)
        steps.append(
            OrderLifecycleStep(
                seq=ev.seq,
                event_type=ev.event_type.value,
                status_label=status_label,
                timestamp_et=step_et,
                timestamp_utc=step_utc,
                timestamp_epoch_ms=step_ms,
                elapsed_s=max(0.0, (step_ms - first_ms) / 1000.0),
                delta_s=max(0.0, (step_ms - prev_ms) / 1000.0),
                summary=summarize_payload(ev.event_type, payload),
            )
        )
        prev_ms = step_ms

    if position_id is None and trade_id is not None:
        position_id = position_id_by_trade.get(trade_id)

    linked_span: TradePositionSpan | None = None
    position_role: OrderPositionRole = "none"
    if coid in span_by_opening_order:
        linked_span = span_by_opening_order[coid]
        position_role = "opens"
    elif coid in span_by_closing_order:
        linked_span = span_by_closing_order[coid]
        position_role = "closes"
    elif trade_id is not None and trade_id in positions_by_trade and order_role == "child":
        linked_span = positions_by_trade[trade_id][0]
        position_role = "protects"

    position_status: PositionStatus | None = (
        linked_span.status if linked_span is not None else None
    )
    position_pnl: str | None = (
        linked_span.realized_pnl if linked_span is not None else None
    )

    created_et, created_date_et = format_et_timestamp(first_ev.timestamp_utc)
    terminal_et, _ = format_et_timestamp(last_ev.timestamp_utc)
    lifetime_s = max(0.0, (last_ms - first_ms) / 1000.0)
    lifetime_label = format_duration(lifetime_s)

    search_parts = [
        coid,
        trade_id or "",
        venue_order_id or "",
        position_id or "",
        position_role if position_role != "none" else "",
        position_status or "",
        symbol,
        order_role,
        order_side,
        order_type,
        terminal_status,
        reason or "",
    ]
    return OrderSummary(
        client_order_id=coid,
        trade_id=trade_id,
        venue_order_id=venue_order_id,
        position_id=position_id,
        position_role=position_role,
        position_status=position_status,
        position_pnl=position_pnl,
        symbol=symbol,
        order_role=order_role,
        order_side=order_side,
        order_type=order_type,
        parent_order_id=parent_order_id,
        child_order_id=child_order_id,
        quantity=quantity,
        order_price=order_price,
        trigger_price=trigger_price,
        filled_qty=filled_qty,
        avg_fill_px=avg_fill_px,
        commission=commission,
        terminal_status=terminal_status,
        reason=reason,
        created_at_et=created_et,
        terminal_at_et=terminal_et,
        date_et=created_date_et,
        lifetime_s=lifetime_s,
        lifetime_label=lifetime_label,
        event_count=len(steps),
        steps=steps,
        search_blob=" ".join(search_parts).lower(),
    )


def build_order_summaries(
    envelopes: Sequence[EventEnvelope],
) -> tuple[list[OrderSummary], dict[str, list[TradePositionSpan]]]:
    """Aggregate order_* and position_* envelopes into OrderSummary and TradePositionSpan DTOs."""
    ordered = sorted(envelopes, key=lambda e: (e.seq, e.timestamp_utc))

    # 1. Group order_* envelopes by client_order_id
    by_order: dict[str, list[EventEnvelope]] = {}
    order_keys_in_sequence: list[str] = []
    for ev in ordered:
        if ev.event_type not in _ORDER_EVENT_TO_STATUS:
            continue
        coid = ev.client_order_id
        if not coid:
            continue
        if coid not in by_order:
            by_order[coid] = []
            order_keys_in_sequence.append(coid)
        by_order[coid].append(ev)

    # 2. Correlate position_opened / position_closed by trade_id (or opening_order_id)
    (
        positions_by_trade,
        span_by_opening_order,
        span_by_closing_order,
        position_id_by_trade,
        position_id_by_order,
    ) = _correlate_positions(ordered)

    # 3. Build OrderSummary per client_order_id
    summaries = [
        _build_single_order_summary(
            coid,
            by_order[coid],
            positions_by_trade,
            span_by_opening_order,
            span_by_closing_order,
            position_id_by_trade,
            position_id_by_order,
        )
        for coid in order_keys_in_sequence
    ]
    return summaries, positions_by_trade


def build_connected_lifecycle_steps(
    order: OrderSummary,
    position_spans: Sequence[TradePositionSpan],
) -> list[OrderLifecycleStep]:
    """Return chronological order steps plus connected Position Opened/Closed steps for filled orders."""
    base_steps = list(order.steps)
    if (
        order.terminal_status not in ("FILLED", "PARTIALLY_FILLED")
        or order.position_role not in ("opens", "closes")
        or not position_spans
        or not base_steps
    ):
        return base_steps

    matching_spans = [
        p
        for p in position_spans
        if p.opening_order_id == order.client_order_id
        or p.closing_order_id == order.client_order_id
    ]
    if not matching_spans:
        return base_steps

    first_ms = base_steps[0].timestamp_epoch_ms
    combined: list[OrderLifecycleStep] = list(base_steps)
    seen_seqs = {s.seq for s in combined}

    for pos in matching_spans:
        if order.position_role == "opens" and pos.open_seq not in seen_seqs:
            open_utc = format_utc_timestamp(
                datetime.datetime.fromtimestamp(
                    pos.opened_epoch_ms / 1000.0, tz=UTC_TZ
                )
            )
            px_part = f"@{pos.entry_px}" if pos.entry_px else ""
            qty_part = f" qty={pos.quantity}" if pos.quantity else ""
            stop_part = f" stop={pos.initial_stop_px}" if pos.initial_stop_px else ""
            combined.append(
                OrderLifecycleStep(
                    seq=pos.open_seq,
                    event_type="position_opened",
                    status_label="Position Opened",
                    timestamp_et=pos.opened_at_et,
                    timestamp_utc=open_utc,
                    timestamp_epoch_ms=pos.opened_epoch_ms,
                    elapsed_s=max(0.0, (pos.opened_epoch_ms - first_ms) / 1000.0),
                    delta_s=0.0,
                    summary=f"{pos.side}{qty_part}{px_part}{stop_part} ({pos.position_id})",
                )
            )
            seen_seqs.add(pos.open_seq)

        if (
            pos.close_seq is not None
            and pos.closed_epoch_ms is not None
            and pos.closed_at_et is not None
            and pos.close_seq not in seen_seqs
        ):
            close_utc = format_utc_timestamp(
                datetime.datetime.fromtimestamp(
                    pos.closed_epoch_ms / 1000.0, tz=UTC_TZ
                )
            )
            pnl_part = f" pnl={pos.realized_pnl}" if pos.realized_pnl is not None else ""
            dur_part = (
                f" held={format_duration(pos.duration_s)}"
                if pos.duration_s is not None
                else ""
            )
            combined.append(
                OrderLifecycleStep(
                    seq=pos.close_seq,
                    event_type="position_closed",
                    status_label="Position Closed",
                    timestamp_et=pos.closed_at_et,
                    timestamp_utc=close_utc,
                    timestamp_epoch_ms=pos.closed_epoch_ms,
                    elapsed_s=max(0.0, (pos.closed_epoch_ms - first_ms) / 1000.0),
                    delta_s=0.0,
                    summary=f"exit={pos.exit_px or '—'}{pnl_part}{dur_part} ({pos.position_id})",
                )
            )
            seen_seqs.add(pos.close_seq)

    combined.sort(key=lambda s: (s.seq, s.timestamp_epoch_ms))
    recomputed: list[OrderLifecycleStep] = []
    prev_ms = combined[0].timestamp_epoch_ms
    for step in combined:
        recomputed.append(
            step.model_copy(
                update={
                    "elapsed_s": max(0.0, (step.timestamp_epoch_ms - first_ms) / 1000.0),
                    "delta_s": max(0.0, (step.timestamp_epoch_ms - prev_ms) / 1000.0),
                }
            )
        )
        prev_ms = step.timestamp_epoch_ms
    return recomputed
