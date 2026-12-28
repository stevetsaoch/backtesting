"""Read-only event discovery, loading, summary, and in-memory filtering."""

from __future__ import annotations

import datetime
import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow as pa
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from event.reader import EventReader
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
from event.store import ParquetEventStore
from gui.models import (
    EVENT_TYPE_CATEGORIES,
    EventCategory,
    EventRow,
    EventsSummary,
    FunnelTotals,
    MissionRef,
    OrderLifecycleStep,
    OrderPositionRole,
    OrderSummary,
    OrderTerminalStatus,
    PositionStatus,
    TraceFilter,
    TradePositionSpan,
)

ET_TZ = ZoneInfo("America/New_York")
UTC_TZ = datetime.timezone.utc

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


class LoadedMissionEvents(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mission: MissionRef
    rows: list[EventRow] = Field(default_factory=list)
    summary: EventsSummary
    funnel: FunnelTotals
    symbols: list[str] = Field(default_factory=list)
    dates_et: list[str] = Field(default_factory=list)
    orders: list[OrderSummary] = Field(default_factory=list)
    positions_by_trade: dict[str, list[TradePositionSpan]] = Field(default_factory=dict)


def _ensure_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC_TZ)
    return dt.astimezone(UTC_TZ)


def format_et_timestamp(dt: datetime.datetime) -> tuple[str, str]:
    """Return (display_timestamp_et, date_et) from a UTC/aware datetime."""
    et_dt = _ensure_utc(dt).astimezone(ET_TZ)
    return et_dt.strftime("%Y-%m-%d %H:%M:%S"), et_dt.strftime("%Y-%m-%d")


def format_utc_timestamp(dt: datetime.datetime) -> str:
    """Return ISO-style UTC display string."""
    utc_dt = _ensure_utc(dt)
    return utc_dt.strftime("%Y-%m-%d %H:%M:%SZ")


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


def discover_missions(events_dir: str | Path | None) -> list[MissionRef]:
    """Scan <events_dir>/<preset>/<run_id>/<mission_id>/events/*.parquet read-only."""
    if events_dir is None:
        return []
    root = Path(events_dir)
    if not str(root).strip() or not root.is_dir():
        return []

    missions: list[MissionRef] = []
    try:
        preset_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as exc:
        logger.warning(f"Failed to scan events directory {root}: {exc}")
        return []

    for preset_dir in preset_dirs:
        try:
            run_dirs = sorted(p for p in preset_dir.iterdir() if p.is_dir())
        except OSError as exc:
            logger.warning(f"Failed to scan preset directory {preset_dir}: {exc}")
            continue

        for run_dir in run_dirs:
            try:
                mission_dirs = sorted(p for p in run_dir.iterdir() if p.is_dir())
            except OSError as exc:
                logger.warning(f"Failed to scan run directory {run_dir}: {exc}")
                continue

            for mission_dir in mission_dirs:
                ev_dir = mission_dir / "events"
                if not ev_dir.is_dir():
                    continue
                try:
                    parquet_count = sum(1 for f in ev_dir.glob("*.parquet") if f.is_file())
                except OSError as exc:
                    logger.warning(f"Failed to scan events dir {ev_dir}: {exc}")
                    continue
                if parquet_count == 0:
                    continue
                missions.append(
                    MissionRef(
                        preset=preset_dir.name,
                        run_id=run_dir.name,
                        mission_id=mission_dir.name,
                        store_root=preset_dir,
                        event_file_count=parquet_count,
                    )
                )

    return missions


def aggregate_funnel_totals(funnel_df: pd.DataFrame) -> FunnelTotals:
    """Aggregate EventReader.funnel_summary() DataFrame across all days."""
    if funnel_df.empty:
        return FunnelTotals()

    def _sum_col(name: str) -> int:
        if name not in funnel_df.columns:
            return 0
        values: list[object] = funnel_df[name].fillna(0).tolist()
        return sum(int(v) for v in values if isinstance(v, (int, float)))

    def _max_col(name: str) -> int:
        if name not in funnel_df.columns:
            return 0
        values: list[object] = funnel_df[name].fillna(0).tolist()
        ints = [int(v) for v in values if isinstance(v, (int, float))]
        return max(ints) if ints else 0

    return FunnelTotals(
        universe_size=_max_col("universe_size"),
        watchlist_passed=_sum_col("watchlist_passed"),
        signals_triggered=_sum_col("signals_triggered"),
        pre_validated_passed=_sum_col("pre_validated_passed"),
        pre_validated_rejected=_sum_col("pre_validated_rejected"),
        post_validated_passed=_sum_col("post_validated_passed"),
        post_validated_rejected=_sum_col("post_validated_rejected"),
        opportunities_dropped=_sum_col("opportunities_dropped"),
        orders_filled=_sum_col("orders_filled"),
        positions_opened=_sum_col("positions_opened"),
        positions_closed=_sum_col("positions_closed"),
    )


def compute_summary(
    envelopes: Sequence[EventEnvelope],
    rows: Sequence[EventRow],
) -> EventsSummary:
    """Compute top-level KPI summary and per-event-type counts."""
    if not rows:
        return EventsSummary()

    counts = Counter(r.event_type for r in rows)
    symbols = {r.symbol for r in rows if r.symbol}
    dates = sorted({r.date_et for r in rows})
    record_level: str | None = None
    mission_status: str | None = None

    for ev in envelopes:
        if isinstance(ev.payload, MissionStartedPayload):
            record_level = ev.payload.record_level.value
        elif isinstance(ev.payload, MissionEndedPayload):
            mission_status = ev.payload.status

    return EventsSummary(
        total_events=len(rows),
        unique_symbols=len(symbols),
        date_start_et=dates[0] if dates else None,
        date_end_et=dates[-1] if dates else None,
        signals_count=counts.get(EventType.ENTRY_SIGNAL_TRIGGERED.value, 0),
        fills_count=counts.get(EventType.ORDER_FILLED.value, 0),
        record_level=record_level,
        mission_status=mission_status,
        event_type_counts=dict(sorted(counts.items())),
    )


def load_mission_events(mission: MissionRef) -> LoadedMissionEvents:
    """Load all events and summary data for a single MissionRef (blocking I/O)."""
    store = ParquetEventStore(mission.store_root)
    reader = EventReader(store, mission.run_id, mission.mission_id)
    try:
        envelopes = reader.load_events()
        funnel_df = reader.funnel_summary()
    except (OSError, ValueError, ValidationError, pa.ArrowException) as exc:
        logger.error(
            f"Failed loading events for {mission.preset}/{mission.run_id}/{mission.mission_id}: {exc}"
        )
        raise

    ordered = sorted(envelopes, key=lambda e: (e.seq, e.timestamp_utc))
    rows = [envelope_to_row(ev) for ev in ordered]
    summary = compute_summary(ordered, rows)
    funnel = aggregate_funnel_totals(funnel_df)
    symbols = sorted({r.symbol for r in rows if r.symbol})
    dates_et = sorted({r.date_et for r in rows})
    orders, positions_by_trade = build_order_summaries(ordered)

    return LoadedMissionEvents(
        mission=mission,
        rows=rows,
        summary=summary,
        funnel=funnel,
        symbols=symbols,
        dates_et=dates_et,
        orders=orders,
        positions_by_trade=positions_by_trade,
    )


def _fmt_decimal_opt(value: object) -> str | None:
    if value is None:
        return None
    s = str(value)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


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


def _to_epoch_ms(dt: datetime.datetime) -> int:
    return int(_ensure_utc(dt).timestamp() * 1000)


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
            closed_ms = _to_epoch_ms(ev.timestamp_utc)
            if opened_ev is not None and isinstance(opened_ev.payload, PositionOpenedPayload):
                opened_et, _ = format_et_timestamp(opened_ev.timestamp_utc)
                opened_ms = _to_epoch_ms(opened_ev.timestamp_utc)
                side = opened_ev.payload.side
                open_seq = opened_ev.seq
                # Prefer PositionOpened quantity since PositionClosed.quantity is remaining open qty (0)
                qty_val = (
                    opened_ev.payload.quantity
                    if opened_ev.payload.quantity is not None
                    else ev.payload.quantity
                )
                init_stop = _fmt_decimal_opt(opened_ev.payload.initial_stop_px)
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
                quantity=_fmt_decimal_opt(qty_val),
                initial_stop_px=init_stop,
                entry_px=_fmt_decimal_opt(ev.payload.entry_px),
                exit_px=_fmt_decimal_opt(ev.payload.exit_px),
                realized_pnl=_fmt_decimal_opt(ev.payload.realized_pnl),
                commission_total=_fmt_decimal_opt(ev.payload.commission_total),
                mae=_fmt_decimal_opt(ev.payload.mae),
                mfe=_fmt_decimal_opt(ev.payload.mfe),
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
            opened_ms = _to_epoch_ms(opened_ev.timestamp_utc)
            span = TradePositionSpan(
                trade_id=tid,
                position_id=pid,
                opening_order_id=opened_ev.payload.opening_order_id,
                status="OPEN",
                symbol=opened_ev.symbol or "—",
                side=opened_ev.payload.side,
                quantity=_fmt_decimal_opt(opened_ev.payload.quantity),
                initial_stop_px=_fmt_decimal_opt(opened_ev.payload.initial_stop_px),
                entry_px=_fmt_decimal_opt(opened_ev.payload.entry_px),
                opened_at_et=opened_et,
                opened_epoch_ms=opened_ms,
                open_seq=opened_ev.seq,
            )
            positions_by_trade.setdefault(tid, []).append(span)
            span_by_opening_order[span.opening_order_id] = span

    # 3. Build OrderSummary per client_order_id
    summaries: list[OrderSummary] = []
    for coid in order_keys_in_sequence:
        evs = by_order[coid]
        first_ev = evs[0]
        last_ev = evs[-1]
        first_ms = _to_epoch_ms(first_ev.timestamp_utc)
        last_ms = _to_epoch_ms(last_ev.timestamp_utc)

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
                quantity = _fmt_decimal_opt(payload.quantity) or "—"
                order_price = _fmt_decimal_opt(payload.price)
                trigger_price = _fmt_decimal_opt(payload.trigger_price)
                parent_order_id = payload.parent_order_id
                child_order_id = payload.child_order_id
            elif isinstance(payload, OrderAcceptedPayload):
                if payload.venue_order_id:
                    venue_order_id = payload.venue_order_id
            elif isinstance(payload, OrderPartiallyFilledPayload):
                filled_qty = _fmt_decimal_opt(payload.last_qty)
                avg_fill_px = _fmt_decimal_opt(payload.last_px)
                if payload.commission is not None:
                    commission = _fmt_decimal_opt(payload.commission)
            elif isinstance(payload, OrderFilledPayload):
                qty_val = payload.total_qty if payload.total_qty is not None else payload.last_qty
                px_val = payload.avg_px if payload.avg_px is not None else payload.last_px
                filled_qty = _fmt_decimal_opt(qty_val)
                avg_fill_px = _fmt_decimal_opt(px_val)
                if payload.commission is not None:
                    commission = _fmt_decimal_opt(payload.commission)
            elif isinstance(
                payload,
                (OrderCanceledPayload, OrderRejectedPayload, OrderExpiredPayload),
            ):
                if payload.reason:
                    reason = payload.reason

            step_ms = _to_epoch_ms(ev.timestamp_utc)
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
        summaries.append(
            OrderSummary(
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
        )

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
