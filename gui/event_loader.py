"""Read-only event discovery, loading, summary, and in-memory filtering facade."""

from __future__ import annotations

from gui.events.filters import filter_event_rows, filter_order_summaries
from gui.events.formatting import (
    ET_TZ,
    UTC_TZ,
    envelope_to_row,
    format_duration,
    format_et_timestamp,
    format_payload_value,
    format_utc_timestamp,
    summarize_payload,
)
from gui.events.loading import (
    LoadedMissionEvents,
    aggregate_funnel_totals,
    compute_summary,
    discover_missions,
    load_mission_events,
)
from gui.events.orders import (
    build_connected_lifecycle_steps,
    build_order_summaries,
)

__all__ = [
    "ET_TZ",
    "UTC_TZ",
    "LoadedMissionEvents",
    "aggregate_funnel_totals",
    "build_connected_lifecycle_steps",
    "build_order_summaries",
    "compute_summary",
    "discover_missions",
    "envelope_to_row",
    "filter_event_rows",
    "filter_order_summaries",
    "format_duration",
    "format_et_timestamp",
    "format_payload_value",
    "format_utc_timestamp",
    "load_mission_events",
    "summarize_payload",
]
