from __future__ import annotations

import datetime
from collections import defaultdict, deque

import pandas as pd

from event.schemas import (
    BaseEventPayload,
    EventEnvelope,
    EventRecordLevel,
    EventType,
    should_record_event,
)
from event.store import EventStore


class EventManager:
    """Memory-bounded, run/mission-scoped typed event recorder."""

    def __init__(
        self,
        *,
        run_id: str,
        mission_id: str,
        store: EventStore,
        record_level: EventRecordLevel = EventRecordLevel.STANDARD,
        max_buffer_size: int = 50_000,
    ) -> None:
        if max_buffer_size <= 0:
            raise ValueError("max_buffer_size must be positive")
        self._run_id: str = run_id
        self._mission_id: str = mission_id
        self._store: EventStore = store
        self._record_level: EventRecordLevel = record_level
        self._max_buffer_size: int = max_buffer_size
        self._seq: int = 0
        self._buffer: deque[EventEnvelope] = deque()
        self._signal_factor_frames: dict[datetime.date, list[pd.DataFrame]] = (
            defaultdict(list)
        )

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def mission_id(self) -> str:
        return self._mission_id

    @property
    def store(self) -> EventStore:
        return self._store

    @property
    def record_level(self) -> EventRecordLevel:
        return self._record_level

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def buffered_count(self) -> int:
        return len(self._buffer)

    def emit(
        self,
        *,
        event_type: EventType,
        timestamp_utc: datetime.datetime,
        payload: BaseEventPayload,
        bar_timestamp_utc: datetime.datetime | None = None,
        symbol: str | None = None,
        trade_id: str | None = None,
        client_order_id: str | None = None,
        position_id: str | None = None,
        reference_file: str | None = None,
        reference_data: pd.DataFrame | None = None,
        reference_name: str | None = None,
    ) -> EventEnvelope | None:
        if not should_record_event(event_type, self._record_level):
            return None

        resolved_ref = reference_file
        if reference_data is not None and reference_name is not None:
            skip_watchlist_table = (
                self._record_level == EventRecordLevel.SUMMARY
                and event_type == EventType.WATCHLIST_CREATED
            )
            if not skip_watchlist_table:
                resolved_ref = self._store.save_reference(
                    self._run_id, self._mission_id, reference_name, reference_data
                )

        self._seq += 1
        envelope = EventEnvelope(
            seq=self._seq,
            run_id=self._run_id,
            mission_id=self._mission_id,
            event_type=event_type,
            timestamp_utc=timestamp_utc,
            bar_timestamp_utc=bar_timestamp_utc,
            symbol=symbol,
            trade_id=trade_id,
            client_order_id=client_order_id,
            position_id=position_id,
            reference_file=resolved_ref,
            payload=payload,
        )
        self._buffer.append(envelope)

        if len(self._buffer) >= self._max_buffer_size:
            self.flush()

        return envelope

    def save_reference(self, name: str, data: pd.DataFrame) -> str:
        return self._store.save_reference(self._run_id, self._mission_id, name, data)

    def buffer_signal_factors(
        self, trading_date: datetime.date, data: pd.DataFrame
    ) -> None:
        if self._record_level == EventRecordLevel.SUMMARY or data.empty:
            return
        self._signal_factor_frames[trading_date].append(data.copy())

    def flush(self) -> int:
        if not self._buffer:
            return 0
        batch = list(self._buffer)
        self._store.append_events(self._run_id, self._mission_id, batch)
        self._buffer.clear()
        return len(batch)

    def save_and_reset(self) -> None:
        for trading_date, frames in self._signal_factor_frames.items():
            if not frames:
                continue
            combined = pd.concat(frames, ignore_index=True)
            self._store.save_reference(
                self._run_id,
                self._mission_id,
                f"{trading_date.isoformat()}_signal_factors",
                combined,
            )
        self._signal_factor_frames.clear()
        self.flush()
