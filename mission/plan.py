"""Normalized mission execution plan referencing shared ``run_windows`` records."""

from __future__ import annotations

import datetime
import hashlib
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from mission.schemas import MissionKind
from preset.schemas import PresetSpec, RunMode


def make_window_id(
    cycle: str,
    kind: MissionKind,
    data_start_datetime: datetime.datetime,
    data_end_datetime: datetime.datetime,
) -> str:
    """Deterministic key for a ``(cycle, kind, start, end)`` window."""
    raw = (
        f"{cycle}|{kind}|"
        f"{data_start_datetime.isoformat()}|{data_end_datetime.isoformat()}"
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class RunWindowRecord(BaseModel):
    """Per-window resolved symbol list stored once instead of per mission row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    window_id: str = Field(min_length=1)
    cycle: str = Field(min_length=1)
    kind: MissionKind
    data_start_datetime: datetime.datetime
    data_end_datetime: datetime.datetime
    symbols: tuple[str, ...] = ()
    created_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


class MissionExecutionPlan(BaseModel):
    """Normalized execution plan carrying ``PresetSpec`` + ``window_id`` ref."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    mission_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    cycle: str = Field(min_length=1)
    kind: MissionKind
    window_id: str = Field(min_length=1)
    preset_index: int | None = None
    preset_spec: PresetSpec
    mode: RunMode = "full"
    data_start_datetime: datetime.datetime
    data_end_datetime: datetime.datetime


__all__ = [
    "MissionExecutionPlan",
    "RunWindowRecord",
    "make_window_id",
]
