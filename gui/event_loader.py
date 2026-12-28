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
    TraceFilter,
)

ET_TZ = ZoneInfo("America/New_York")
UTC_TZ = datetime.timezone.utc


class LoadedMissionEvents(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mission: MissionRef
    rows: list[EventRow] = Field(default_factory=list)
    summary: EventsSummary
    funnel: FunnelTotals
    symbols: list[str] = Field(default_factory=list)
    dates_et: list[str] = Field(default_factory=list)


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

    return LoadedMissionEvents(
        mission=mission,
        rows=rows,
        summary=summary,
        funnel=funnel,
        symbols=symbols,
        dates_et=dates_et,
    )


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
