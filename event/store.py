from __future__ import annotations

import datetime
import enum
import os
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from event.schemas import EventEnvelope, EventType

EVENT_PARQUET_SCHEMA = pa.schema(
    [
        pa.field("seq", pa.int64(), nullable=False),
        pa.field("schema_version", pa.int32(), nullable=False),
        pa.field("run_id", pa.string(), nullable=False),
        pa.field("mission_id", pa.string(), nullable=False),
        pa.field("event_type", pa.string(), nullable=False),
        pa.field("timestamp_utc", pa.timestamp("us"), nullable=False),
        pa.field("bar_timestamp_utc", pa.timestamp("us"), nullable=True),
        pa.field("symbol", pa.string(), nullable=True),
        pa.field("trade_id", pa.string(), nullable=True),
        pa.field("client_order_id", pa.string(), nullable=True),
        pa.field("position_id", pa.string(), nullable=True),
        pa.field("reference_file", pa.string(), nullable=True),
        pa.field("payload_json", pa.string(), nullable=False),
    ]
)


def _coerce_parquet_value(val: Any) -> Any:
    if isinstance(val, enum.Enum):
        return val.value
    if isinstance(val, (Decimal, Path, UUID)):
        return str(val)
    if type(val).__module__.startswith("nautilus_trader"):
        return str(val)
    return val


def _sanitize_dataframe_for_parquet(data: pd.DataFrame) -> pd.DataFrame:
    out = data.copy()
    for col in out.columns:
        if out[col].dtype == "object":
            out[col] = out[col].map(_coerce_parquet_value)
    return out


def _atomic_write_table(table: pa.Table, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp"
    try:
        pq.write_table(table, tmp_path, compression="snappy")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


@runtime_checkable
class EventStore(Protocol):
    """Persistence contract for typed backtesting event streams and reference tables."""

    def append_events(
        self,
        run_id: str,
        mission_id: str,
        events: Sequence[EventEnvelope],
    ) -> None: ...

    def save_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
        data: pd.DataFrame,
    ) -> str: ...

    def read_events(
        self,
        run_id: str,
        mission_id: str,
        *,
        event_types: Sequence[EventType] | None = None,
        symbol: str | None = None,
    ) -> list[EventEnvelope]: ...

    def read_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
    ) -> pd.DataFrame: ...


class ParquetEventStore:
    """Stores run/mission-scoped events as immutable atomic Parquet chunks."""

    def __init__(self, root_path: Path | str) -> None:
        self._root_path = Path(root_path)
        self._chunk_counters: dict[tuple[str, str, datetime.date], int] = {}

    @property
    def root_path(self) -> Path:
        return self._root_path

    def events_dir(self, run_id: str, mission_id: str) -> Path:
        return self._root_path / run_id / mission_id / "events"

    def references_dir(self, run_id: str, mission_id: str) -> Path:
        return self._root_path / run_id / mission_id / "references"

    def _next_chunk_index(
        self, run_id: str, mission_id: str, event_date: datetime.date
    ) -> int:
        key = (run_id, mission_id, event_date)
        if key not in self._chunk_counters:
            ev_dir = self.events_dir(run_id, mission_id)
            prefix = f"events_{event_date.isoformat()}_"
            max_idx = -1
            if ev_dir.is_dir():
                for path in ev_dir.glob(f"{prefix}*.parquet"):
                    stem = path.stem
                    suffix = stem[len(prefix) :]
                    if suffix.isdigit():
                        max_idx = max(max_idx, int(suffix))
            self._chunk_counters[key] = max_idx + 1
        idx = self._chunk_counters[key]
        self._chunk_counters[key] = idx + 1
        return idx

    def append_events(
        self,
        run_id: str,
        mission_id: str,
        events: Sequence[EventEnvelope],
    ) -> None:
        if not events:
            return

        grouped: dict[datetime.date, list[dict[str, Any]]] = defaultdict(list)
        for ev in events:
            grouped[ev.timestamp_utc.date()].append(ev.to_storage_row())

        ev_dir = self.events_dir(run_id, mission_id)
        for event_date, rows in grouped.items():
            chunk_idx = self._next_chunk_index(run_id, mission_id, event_date)
            path = ev_dir / f"events_{event_date.isoformat()}_{chunk_idx:06d}.parquet"
            table = pa.Table.from_pylist(rows, schema=EVENT_PARQUET_SCHEMA)
            _atomic_write_table(table, path)

    def save_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
        data: pd.DataFrame,
    ) -> str:
        file_name = name if name.endswith(".parquet") else f"{name}.parquet"
        path = self.references_dir(run_id, mission_id) / file_name
        sanitized = _sanitize_dataframe_for_parquet(data)
        table = pa.Table.from_pandas(sanitized, preserve_index=False)
        _atomic_write_table(table, path)
        return file_name

    def read_events(
        self,
        run_id: str,
        mission_id: str,
        *,
        event_types: Sequence[EventType] | None = None,
        symbol: str | None = None,
    ) -> list[EventEnvelope]:
        ev_dir = self.events_dir(run_id, mission_id)
        if not ev_dir.is_dir():
            return []

        files = sorted(ev_dir.glob("events_*.parquet"))
        if not files:
            return []

        filters: list[tuple[str, str, Any]] = []
        if event_types is not None:
            type_values = [et.value for et in event_types]
            if not type_values:
                return []
            filters.append(("event_type", "in", type_values))
        if symbol is not None:
            filters.append(("symbol", "==", symbol))

        envelopes: list[EventEnvelope] = []
        for path in files:
            table = pq.read_table(path, filters=filters if filters else None)
            if table.num_rows == 0:
                continue
            for row in table.to_pylist():
                envelopes.append(EventEnvelope.from_storage_row(row))

        envelopes.sort(key=lambda e: e.seq)
        return envelopes

    def read_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
    ) -> pd.DataFrame:
        file_name = name if name.endswith(".parquet") else f"{name}.parquet"
        path = self.references_dir(run_id, mission_id) / file_name
        if not path.is_file():
            raise FileNotFoundError(f"Reference file not found: {path}")
        return pd.read_parquet(path)


class InMemoryEventStore:
    """In-memory EventStore implementation for fast, deterministic unit tests."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str], list[EventEnvelope]] = defaultdict(list)
        self._references: dict[tuple[str, str, str], pd.DataFrame] = {}

    def append_events(
        self,
        run_id: str,
        mission_id: str,
        events: Sequence[EventEnvelope],
    ) -> None:
        if not events:
            return
        self._events[(run_id, mission_id)].extend(events)

    def save_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
        data: pd.DataFrame,
    ) -> str:
        file_name = name if name.endswith(".parquet") else f"{name}.parquet"
        self._references[(run_id, mission_id, file_name)] = data.copy()
        return file_name

    def read_events(
        self,
        run_id: str,
        mission_id: str,
        *,
        event_types: Sequence[EventType] | None = None,
        symbol: str | None = None,
    ) -> list[EventEnvelope]:
        items = list(self._events.get((run_id, mission_id), []))
        if event_types is not None:
            allowed = set(event_types)
            items = [e for e in items if e.event_type in allowed]
        if symbol is not None:
            items = [e for e in items if e.symbol == symbol]
        items.sort(key=lambda e: e.seq)
        return items

    def read_reference(
        self,
        run_id: str,
        mission_id: str,
        name: str,
    ) -> pd.DataFrame:
        file_name = name if name.endswith(".parquet") else f"{name}.parquet"
        key = (run_id, mission_id, file_name)
        if key not in self._references:
            raise FileNotFoundError(f"Reference not found in memory: {file_name}")
        return self._references[key].copy()
