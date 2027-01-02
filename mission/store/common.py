from __future__ import annotations

import datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol
from uuid import UUID

from mission.plan import RunWindowRecord
from mission.schemas import (
    MissionKind,
    MissionRecord,
    RunRecord,
    RunStatus,
)
from oos.schemas import (
    OOSCycleReport,
    OOSStatus,
    PresetEvaluation,
)
from preset.schemas import Preset

INIT_SQL_PATH = Path(__file__).resolve().parent.parent / "sql" / "init.sql"


def _local_now_naive() -> datetime.datetime:
    return datetime.datetime.now()


def _mission_sort_key(mission_id: str) -> tuple[int, int | str]:
    if mission_id.isdigit():
        return (0, int(mission_id))
    return (1, mission_id)


class MissionStore(Protocol):
    def init_schema(self) -> None: ...

    def create_run_with_missions(
        self,
        run: RunRecord,
        presets: list[tuple[int, Preset]],
        missions: list[MissionRecord],
    ) -> None: ...

    def create_run(self, run: RunRecord) -> None: ...

    def get_run(self, run_id: UUID) -> RunRecord | None: ...

    def get_latest_active_run(self, preset_name: str) -> RunRecord | None: ...

    def save_presets(
        self, run_id: UUID, presets: list[tuple[int, Preset]]
    ) -> None: ...

    def load_presets(self, run_id: UUID) -> dict[int, Preset]: ...

    def save_missions(self, run_id: UUID, missions: list[MissionRecord]) -> None: ...

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]: ...

    def list_pending_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> list[MissionRecord]: ...

    def reset_running_missions(self, run_id: UUID) -> int: ...

    def mark_mission_pending(self, run_id: UUID, mission_id: str) -> None: ...

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None: ...

    def mark_mission_completed(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        ending_balance: Decimal | None = None,
    ) -> None: ...

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None: ...

    def get_last_completed_balance(
        self, run_id: UUID, name: str
    ) -> Decimal | None: ...

    def has_unfinished_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> bool: ...

    def update_run_status(self, run_id: UUID, status: RunStatus) -> None: ...

    def update_oos_status(self, run_id: UUID, oos_status: OOSStatus) -> None: ...

    def save_preset_evaluations(
        self, run_id: UUID, evaluations: list[PresetEvaluation]
    ) -> None: ...

    def list_preset_evaluations(
        self,
        run_id: UUID,
        *,
        cycle: str | None = None,
        kind: MissionKind | None = None,
    ) -> list[PresetEvaluation]: ...

    def save_oos_selection(self, report: OOSCycleReport) -> None: ...

    def list_oos_selections(self, run_id: UUID) -> list[OOSCycleReport]: ...

    def save_run_windows(
        self, run_id: UUID, windows: list[RunWindowRecord]
    ) -> None: ...

    def get_run_window(
        self, run_id: UUID, window_id: str
    ) -> RunWindowRecord | None: ...

    def list_run_windows(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[RunWindowRecord]: ...
