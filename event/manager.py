from __future__ import annotations

import datetime
import json
import os
from collections import defaultdict, deque
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

import pandas as pd
from nautilus_trader.model import ClientOrderId, InstrumentId, Money, Price, Quantity

from event.schemas import Event, EventPayload, EventType


class RecordSignalRawDataEvent(Event):
    event_type: EventType = EventType.RECORD_SIGNAL_RAW_DATA


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date, datetime.time)):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(
        obj, (Decimal, Path, UUID, InstrumentId, ClientOrderId, Money, Price, Quantity)
    ):
        return str(obj)
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")


def _normalize_json_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            (k.value if isinstance(k, Enum) else str(k)): _normalize_json_keys(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_normalize_json_keys(item) for item in obj]
    if isinstance(obj, tuple):
        return [_normalize_json_keys(item) for item in obj]
    if isinstance(obj, (set, frozenset)):
        return [_normalize_json_keys(item) for item in obj]
    return obj


def _coerce_parquet_value(val: Any) -> Any:
    if isinstance(val, Enum):
        return val.value
    if isinstance(
        val, (Decimal, Path, UUID, InstrumentId, ClientOrderId, Money, Price, Quantity)
    ):
        return str(val)
    return val


class EventManager:
    def __init__(self, root_path: Path, backtesting_name: str) -> None:
        self._root_path: Path = Path(root_path)
        self._backtesting_name: str = backtesting_name
        self._events: deque[Event] = deque()
        self._event_dir: str = "events"
        self._event_path: Path = self._init_path(self._event_dir)
        self._reference_dir: str = "references"
        self._reference_path: Path = self._init_path(self._reference_dir)
        self._signal_raw_data_event: list[Event] = []

    def add(self, event: Event) -> None:
        if event.event_type == EventType.CREATE_SIGNAL_RAW_DATA:
            self._signal_raw_data_event.append(event)
        else:
            self._events.append(event)

    def save_and_reset(self) -> None:
        self._save_signal_raw_data()
        self._save()
        self._events.clear()
        self._signal_raw_data_event.clear()

    def _save(self) -> None:
        if not self._events:
            return

        records: dict[datetime.date, list[dict[str, Any]]] = defaultdict(list)
        for e in self._events:
            te = e.model_dump(mode="python")
            payload_dict: dict[str, Any] = dict(te["payload"])

            if (
                e.payload.reference_file_name is not None
                and e.payload.reference_data is not None
            ):
                file_name = f"{e.created_at.date()}_{e.payload.reference_file_name}"
                self._save_pandas_dataframe_to_parquet(
                    file_name=file_name,
                    data=e.payload.reference_data,
                    is_reference_file=True,
                )
                payload_dict["reference_file_name"] = file_name
                payload_dict["reference_data"] = None

            te["payload"] = json.dumps(
                _normalize_json_keys(payload_dict), default=_json_default
            )
            records[e.created_at.date()].append(te)

        for date, rs in records.items():
            file_name = f"{date}"
            df = pd.DataFrame(rs)
            self._save_pandas_dataframe_to_parquet(
                file_name=file_name, data=df, is_reference_file=False
            )

    def _save_pandas_dataframe_to_parquet(
        self, file_name: str, data: pd.DataFrame, is_reference_file: bool
    ) -> None:
        target_dir = self._reference_path if is_reference_file else self._event_path
        path = target_dir / f"{file_name}.parquet"

        data_to_write = data
        if path.exists():
            existing_df = pd.read_parquet(path)
            data_to_write = pd.concat([existing_df, data], ignore_index=True)

        data_sanitized = self._sanitize_dataframe_for_parquet(data_to_write)
        tmp_path = target_dir / f".{file_name}.{os.getpid()}.tmp.parquet"
        try:
            data_sanitized.to_parquet(
                tmp_path,
                engine="pyarrow",
                compression="snappy",
                index=False,
            )
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def _sanitize_dataframe_for_parquet(self, data: pd.DataFrame) -> pd.DataFrame:
        data = data.copy()
        for col in data.columns:
            if data[col].dtype == "object":
                data[col] = data[col].map(_coerce_parquet_value)
        return data

    def _init_path(self, dir_name: str) -> Path:
        path: Path = self._root_path / self._backtesting_name / dir_name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _save_signal_raw_data(self) -> None:
        tmp: dict[datetime.date, list[Event]] = defaultdict(list)
        for e in self._signal_raw_data_event:
            tmp[e.created_at.date()].append(e)

        for le in tmp.values():
            frames = [
                e.payload.reference_data
                for e in le
                if e.payload.reference_data is not None
            ]
            if not frames:
                continue
            created_at = max(e.created_at for e in le)
            data = pd.concat(frames, ignore_index=True)
            event = RecordSignalRawDataEvent(
                created_at=created_at,
                payload=EventPayload(
                    result={},
                    reference_data=data,
                    reference_file_name="signal_raw_data",
                ),
            )
            self.add(event)
