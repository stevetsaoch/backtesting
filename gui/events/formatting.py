"""Timestamp, duration, payload, and row formatting helpers for event streams."""

from __future__ import annotations

import datetime
import json
from typing import Any
from zoneinfo import ZoneInfo

from event.schemas import (
    AccountStateUpdatedPayload,
    BaseEventPayload,
    CandidatesRankedPayload,
    EntrySignalTriggeredPayload,
    EventEnvelope,
    EventType,
    ExitSignalTriggeredPayload,
    ForcedCloseTriggeredPayload,
    MissionEndedPayload,
    MissionStartedPayload,
    OpportunityDroppedPayload,
    OrderAcceptedPayload,
    OrderCanceledPayload,
    OrderCreatedPayload,
    OrderExpiredPayload,
    OrderFilledPayload,
    OrderPartiallyFilledPayload,
    OrderRejectedPayload,
    OrderSubmittedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PostOrderValidatedPayload,
    PreOrderValidatedPayload,
    SessionEndedPayload,
    SessionStartedPayload,
    WatchlistCreatedPayload,
    serialize_payload_json,
)
from gui.models import EVENT_TYPE_CATEGORIES, EventCategory, EventRow

ET_TZ = ZoneInfo("America/New_York")
UTC_TZ = datetime.timezone.utc


def ensure_utc(dt: datetime.datetime) -> datetime.datetime:
    """Return a timezone-aware UTC datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC_TZ)
    return dt.astimezone(UTC_TZ)


def to_epoch_ms(dt: datetime.datetime) -> int:
    """Convert a datetime to integer Unix epoch milliseconds."""
    return int(ensure_utc(dt).timestamp() * 1000)


def fmt_decimal_opt(value: object) -> str | None:
    """Format an optional decimal-like value without trailing fractional zeros."""
    if value is None:
        return None
    s = str(value)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def format_et_timestamp(dt: datetime.datetime) -> tuple[str, str]:
    """Return (display_timestamp_et, date_et) from a UTC/aware datetime."""
    et_dt = ensure_utc(dt).astimezone(ET_TZ)
    return et_dt.strftime("%Y-%m-%d %H:%M:%S"), et_dt.strftime("%Y-%m-%d")


def format_utc_timestamp(dt: datetime.datetime) -> str:
    """Return ISO-style UTC display string."""
    utc_dt = ensure_utc(dt)
    return utc_dt.strftime("%Y-%m-%d %H:%M:%SZ")


def format_duration(seconds: float) -> str:
    """Format a non-negative duration in seconds into a compact human string."""
    secs = max(0.0, float(seconds))
    if secs < 60.0:
        return f"{secs:.1f}s"
    total_int = int(round(secs))
    days, rem = divmod(total_int, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, sec = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    if hours > 0:
        return f"{hours}h {minutes:02d}m {sec:02d}s"
    return f"{minutes}m {sec:02d}s"


def format_payload_value(value: Any) -> str:
    """Render a JSON-compatible value concisely for the detail modal."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, list):
        if not value:
            return "[]"
        if all(isinstance(v, (str, int, float, bool)) for v in value):
            return ", ".join(str(v) for v in value)
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        if not value:
            return "{}"
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def summarize_payload(event_type: EventType, payload: BaseEventPayload) -> str:
    """Produce a concise single-line summary for an event payload."""
    if isinstance(payload, MissionStartedPayload):
        return (
            f"preset={payload.preset_name} universe={payload.universe_size} "
            f"level={payload.record_level.value}"
        )
    if isinstance(payload, MissionEndedPayload):
        err = f" err={payload.error}" if payload.error else ""
        return f"status={payload.status} trades={payload.total_trades}{err}"
    if isinstance(payload, SessionStartedPayload):
        return (
            f"date={payload.trading_date_et} bal={payload.starting_balance} "
            f"rem_trades={payload.remaining_trades}"
        )
    if isinstance(payload, SessionEndedPayload):
        return (
            f"date={payload.trading_date_et} pnl={payload.realized_pnl} "
            f"trades={payload.trades_executed}"
        )
    if isinstance(payload, WatchlistCreatedPayload):
        return f"passed={payload.passed_count}/{payload.universe_size}"
    if isinstance(payload, EntrySignalTriggeredPayload):
        return f"signal={payload.signal_name}"
    if isinstance(payload, CandidatesRankedPayload):
        preview = ", ".join(payload.ranked_symbols[:3])
        suffix = f" ({preview})" if preview else ""
        return f"candidates={payload.candidate_count}{suffix}"
    if isinstance(payload, PreOrderValidatedPayload):
        if payload.passed:
            return "passed=true"
        reasons = ", ".join(payload.failed_rules[:2]) or "failed"
        return f"passed=false ({reasons})"
    if isinstance(payload, PostOrderValidatedPayload):
        if payload.passed:
            qty = f" qty={payload.quantity}" if payload.quantity is not None else ""
            return f"passed=true{qty}"
        reasons = ", ".join(payload.failed_rules[:2]) or "failed"
        return f"passed=false ({reasons})"
    if isinstance(payload, OpportunityDroppedPayload):
        reasons = ", ".join(payload.reasons[:2])
        suffix = f": {reasons}" if reasons else ""
        return f"stage={payload.stage.value}{suffix}"
    if isinstance(payload, ExitSignalTriggeredPayload):
        return f"signal={payload.signal_name} open_ord={payload.opening_order_id}"
    if isinstance(payload, ForcedCloseTriggeredPayload):
        return (
            f"reason={payload.reason} canceled={len(payload.canceled_order_ids)} "
            f"closed={len(payload.closed_opening_order_ids)}"
        )
    if isinstance(payload, OrderCreatedPayload):
        px = f" px={payload.price}" if payload.price is not None else ""
        return f"{payload.order_role} {payload.order_side} {payload.order_type} qty={payload.quantity}{px}"
    if isinstance(payload, OrderSubmittedPayload):
        return f"status={payload.status}"
    if isinstance(payload, OrderAcceptedPayload):
        return f"venue_id={payload.venue_order_id or '—'}"
    if isinstance(payload, OrderPartiallyFilledPayload):
        return f"last={payload.last_qty}@{payload.last_px}"
    if isinstance(payload, OrderFilledPayload):
        qty = payload.total_qty if payload.total_qty is not None else payload.last_qty
        px = payload.avg_px if payload.avg_px is not None else payload.last_px
        return f"filled {qty}@{px}"
    if isinstance(payload, (OrderCanceledPayload, OrderRejectedPayload, OrderExpiredPayload)):
        return f"reason={payload.reason}" if payload.reason else event_type.value
    if isinstance(payload, PositionOpenedPayload):
        px = f"@{payload.entry_px}" if payload.entry_px is not None else ""
        return f"{payload.side} qty={payload.quantity or '—'}{px}"
    if isinstance(payload, PositionClosedPayload):
        pnl = f" pnl={payload.realized_pnl}" if payload.realized_pnl is not None else ""
        reason = f" ({payload.exit_reason})" if payload.exit_reason else ""
        return f"exit={payload.exit_px or '—'}{pnl}{reason}"
    if isinstance(payload, AccountStateUpdatedPayload):
        ks = " KILL_SWITCH" if payload.kill_switch_active else ""
        return (
            f"bal={payload.balance} pnl={payload.intraday_pnl} "
            f"open={payload.open_positions_count}{ks}"
        )
    return event_type.value


def _build_ids_label(ev: EventEnvelope) -> str:
    parts: list[str] = []
    if ev.trade_id:
        parts.append(ev.trade_id)
    if ev.client_order_id and ev.client_order_id != ev.trade_id:
        parts.append(ev.client_order_id)
    if ev.position_id and ev.position_id not in (ev.trade_id, ev.client_order_id):
        parts.append(ev.position_id)
    return " · ".join(parts) if parts else "—"


def envelope_to_row(ev: EventEnvelope) -> EventRow:
    """Convert an EventEnvelope into a flat, display-ready EventRow DTO."""
    ts_et, date_et = format_et_timestamp(ev.timestamp_utc)
    ts_utc = format_utc_timestamp(ev.timestamp_utc)
    bar_et: str | None = None
    bar_utc: str | None = None
    if ev.bar_timestamp_utc is not None:
        bar_et, _ = format_et_timestamp(ev.bar_timestamp_utc)
        bar_utc = format_utc_timestamp(ev.bar_timestamp_utc)

    event_type_str = ev.event_type.value
    category: EventCategory = EVENT_TYPE_CATEGORIES.get(event_type_str, "lifecycle")
    summary = summarize_payload(ev.event_type, ev.payload)
    compact_json = serialize_payload_json(ev.payload)
    parsed_dict = json.loads(compact_json)
    pretty_json = json.dumps(parsed_dict, indent=2, ensure_ascii=False)
    payload_fields = {
        str(k): format_payload_value(v) for k, v in parsed_dict.items()
    }
    ids_label = _build_ids_label(ev)

    search_parts = [
        str(ev.seq),
        event_type_str,
        category,
        ev.symbol or "",
        ev.trade_id or "",
        ev.client_order_id or "",
        ev.position_id or "",
        summary,
        compact_json,
    ]
    return EventRow(
        seq=ev.seq,
        event_type=event_type_str,
        category=category,
        timestamp_et=ts_et,
        timestamp_utc=ts_utc,
        date_et=date_et,
        bar_timestamp_et=bar_et,
        bar_timestamp_utc=bar_utc,
        symbol=ev.symbol,
        trade_id=ev.trade_id,
        client_order_id=ev.client_order_id,
        position_id=ev.position_id,
        reference_file=ev.reference_file,
        summary=summary,
        ids_label=ids_label,
        payload_fields=payload_fields,
        payload_json=pretty_json,
        search_blob=" ".join(search_parts).lower(),
    )
