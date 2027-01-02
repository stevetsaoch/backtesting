from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from mission.plan import RunWindowRecord
from mission.schemas import (
    MissionKind,
    MissionRecord,
    MissionStatus,
    RunRecord,
    RunStatus,
)
from mission.store.common import _local_now_naive, _mission_sort_key
from oos.schemas import OOSCycleReport, OOSStatus, PresetEvaluation
from preset.schemas import Preset


class InMemoryMissionStore:
    """In-memory MissionStore implementation for deterministic unit tests."""

    def __init__(self) -> None:
        self._runs: dict[UUID, RunRecord] = {}
        self._presets: dict[UUID, dict[int, Preset]] = {}
        self._missions: dict[UUID, dict[str, MissionRecord]] = {}
        self._evaluations: dict[
            UUID, dict[tuple[str, MissionKind, int], PresetEvaluation]
        ] = {}
        self._oos_selections: dict[UUID, dict[str, OOSCycleReport]] = {}
        self._run_windows: dict[UUID, dict[str, RunWindowRecord]] = {}

    def init_schema(self) -> None:
        return

    def create_run_with_missions(
        self,
        run: RunRecord,
        presets: list[tuple[int, Preset]],
        missions: list[MissionRecord],
    ) -> None:
        self.create_run(run)
        self.save_presets(run.run_id, presets)
        self.save_missions(run.run_id, missions)

    def create_run(self, run: RunRecord) -> None:
        self._runs[run.run_id] = run
        self._presets.setdefault(run.run_id, {})
        self._missions.setdefault(run.run_id, {})

    def get_run(self, run_id: UUID) -> RunRecord | None:
        return self._runs.get(run_id)

    def get_latest_active_run(self, preset_name: str) -> RunRecord | None:
        candidates = [
            r
            for r in self._runs.values()
            if r.preset_name == preset_name and r.status == "active"
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda r: r.created_at)

    def save_presets(
        self, run_id: UUID, presets: list[tuple[int, Preset]]
    ) -> None:
        bucket = self._presets.setdefault(run_id, {})
        for idx, preset in presets:
            bucket[idx] = preset.model_copy(deep=True)

    def load_presets(self, run_id: UUID) -> dict[int, Preset]:
        return {
            idx: preset.model_copy(deep=True)
            for idx, preset in sorted(self._presets.get(run_id, {}).items())
        }

    def save_missions(self, run_id: UUID, missions: list[MissionRecord]) -> None:
        bucket = self._missions.setdefault(run_id, {})
        for mission in missions:
            bucket[mission.mission_id] = mission

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]:
        bucket = self._missions.get(run_id, {})
        items = [m for m in bucket.values() if kind is None or m.kind == kind]
        items.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return items

    def list_pending_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> list[MissionRecord]:
        bucket = self._missions.get(run_id, {})
        items = [
            m
            for m in bucket.values()
            if m.kind == kind
            and m.status in ("pending", "failed")
            and m.config is not None
        ]
        items.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return items

    def reset_running_missions(self, run_id: UUID) -> int:
        bucket = self._missions.get(run_id, {})
        count = 0
        for mid, mission in list(bucket.items()):
            if mission.status == "running":
                bucket[mid] = mission.model_copy(
                    update={"status": "pending", "started_at": None}
                )
                count += 1
        return count

    def mark_mission_pending(self, run_id: UUID, mission_id: str) -> None:
        bucket = self._missions.get(run_id)
        if bucket is None or mission_id not in bucket:
            raise KeyError(f"Mission '{mission_id}' not found in run '{run_id}'.")
        bucket[mission_id] = bucket[mission_id].model_copy(
            update={"status": "pending", "started_at": None}
        )

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="running",
            started_at=_local_now_naive(),
            error_message=None,
        )

    def mark_mission_completed(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        ending_balance: Decimal | None = None,
    ) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="completed",
            ending_balance=ending_balance,
            finished_at=_local_now_naive(),
            error_message=None,
        )

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="failed",
            finished_at=_local_now_naive(),
            error_message=error_message,
        )

    def get_last_completed_balance(
        self, run_id: UUID, name: str
    ) -> Decimal | None:
        bucket = self._missions.get(run_id, {})
        completed = [
            m
            for m in bucket.values()
            if m.name == name
            and m.status == "completed"
            and m.ending_balance is not None
        ]
        if not completed:
            return None
        latest = max(completed, key=lambda m: _mission_sort_key(m.mission_id))
        return latest.ending_balance

    def has_unfinished_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> bool:
        bucket = self._missions.get(run_id, {})
        return any(
            m.kind == kind and m.status != "completed" for m in bucket.values()
        )

    def update_run_status(self, run_id: UUID, status: RunStatus) -> None:
        run = self._runs.get(run_id)
        if run is None:
            raise KeyError(f"Run '{run_id}' not found.")
        self._runs[run_id] = run.model_copy(
            update={"status": status, "updated_at": _local_now_naive()}
        )

    def update_oos_status(self, run_id: UUID, oos_status: OOSStatus) -> None:
        run = self._runs.get(run_id)
        if run is None:
            raise KeyError(f"Run '{run_id}' not found.")
        self._runs[run_id] = run.model_copy(
            update={"oos_status": oos_status, "updated_at": _local_now_naive()}
        )

    def save_preset_evaluations(
        self, run_id: UUID, evaluations: list[PresetEvaluation]
    ) -> None:
        bucket = self._evaluations.setdefault(run_id, {})
        for ev in evaluations:
            key = (ev.metrics.cycle, ev.metrics.kind, ev.metrics.preset_index)
            bucket[key] = ev

    def list_preset_evaluations(
        self,
        run_id: UUID,
        *,
        cycle: str | None = None,
        kind: MissionKind | None = None,
    ) -> list[PresetEvaluation]:
        bucket = self._evaluations.get(run_id, {})
        items = [
            ev
            for (c, k, _), ev in sorted(bucket.items())
            if (cycle is None or c == cycle) and (kind is None or k == kind)
        ]
        return items

    def save_oos_selection(self, report: OOSCycleReport) -> None:
        bucket = self._oos_selections.setdefault(report.run_id, {})
        bucket[report.cycle] = report

    def list_oos_selections(self, run_id: UUID) -> list[OOSCycleReport]:
        bucket = self._oos_selections.get(run_id, {})
        return [bucket[c] for c in sorted(bucket.keys())]

    def _update_mission(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        status: MissionStatus,
        error_message: str | None,
        ending_balance: Decimal | None = None,
        started_at: datetime.datetime | None = None,
        finished_at: datetime.datetime | None = None,
    ) -> None:
        bucket = self._missions.get(run_id)
        if bucket is None or mission_id not in bucket:
            raise KeyError(f"Mission '{mission_id}' not found in run '{run_id}'.")
        current = bucket[mission_id]
        updates: dict[str, Any] = {
            "status": status,
            "error_message": error_message,
        }
        if ending_balance is not None:
            updates["ending_balance"] = ending_balance
        if started_at is not None:
            updates["started_at"] = started_at
        if finished_at is not None:
            updates["finished_at"] = finished_at
        bucket[mission_id] = current.model_copy(update=updates)

    def save_run_windows(
        self, run_id: UUID, windows: list[RunWindowRecord]
    ) -> None:
        bucket = self._run_windows.setdefault(run_id, {})
        for window in windows:
            bucket[window.window_id] = window.model_copy(deep=True)

    def get_run_window(
        self, run_id: UUID, window_id: str
    ) -> RunWindowRecord | None:
        record = self._run_windows.get(run_id, {}).get(window_id)
        return record.model_copy(deep=True) if record is not None else None

    def list_run_windows(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[RunWindowRecord]:
        bucket = self._run_windows.get(run_id, {})
        items = [w for w in bucket.values() if kind is None or w.kind == kind]
        items.sort(key=lambda w: (w.cycle, w.kind, w.data_start_datetime, w.window_id))
        return [w.model_copy(deep=True) for w in items]
