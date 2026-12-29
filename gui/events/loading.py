"""Read-only mission discovery, Parquet event loading, and summary aggregation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import pandas as pd
import pyarrow as pa
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from event.reader import EventReader
from event.schemas import (
    EventEnvelope,
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
)
from event.store import ParquetEventStore
from gui.events.formatting import envelope_to_row
from gui.events.orders import build_order_summaries
from gui.models import (
    EventRow,
    EventsSummary,
    FunnelTotals,
    MissionRef,
    OrderSummary,
    TradePositionSpan,
)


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
