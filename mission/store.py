from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from market_data.db.pool import DatabasePool
from mission.schemas import (
    MissionKind,
    MissionRecord,
    MissionStatus,
    RunParams,
    RunRecord,
    RunStatus,
)
from preset.schemas import PresetInbound, PresetOutbound

INIT_SQL_PATH = Path(__file__).resolve().parent / "sql" / "init.sql"


def _utc_now_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def _mission_sort_key(mission_id: str) -> tuple[int, int | str]:
    if mission_id.isdigit():
        return (0, int(mission_id))
    return (1, mission_id)


class MissionStore(Protocol):
    def init_schema(self) -> None: ...

    def create_run(self, run: RunRecord) -> None: ...

    def get_run(self, run_id: UUID) -> RunRecord | None: ...

    def get_latest_active_run(self, preset_name: str) -> RunRecord | None: ...

    def save_presets(
        self, run_id: UUID, presets: list[tuple[int, PresetOutbound]]
    ) -> None: ...

    def load_presets(self, run_id: UUID) -> dict[int, PresetOutbound]: ...

    def save_missions(self, run_id: UUID, missions: list[MissionRecord]) -> None: ...

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]: ...

    def list_pending_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> list[MissionRecord]: ...

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None: ...

    def mark_mission_completed(self, run_id: UUID, mission_id: str) -> None: ...

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None: ...

    def has_unfinished_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> bool: ...

    def update_run_status(self, run_id: UUID, status: RunStatus) -> None: ...


class PostgresMissionStore:
    """Postgres-backed MissionStore reusing ``market_data.db.pool.DatabasePool``."""

    def __init__(
        self, pool: DatabasePool, sql_path: Path = INIT_SQL_PATH
    ) -> None:
        self._pool = pool
        self._sql_path = sql_path

    def init_schema(self) -> None:
        ddl_bytes = self._sql_path.read_bytes()
        with self._pool.transaction() as conn:
            conn.execute(ddl_bytes)

    def create_run(self, run: RunRecord) -> None:
        with self._pool.transaction() as conn:
            conn.execute(
                """
                INSERT INTO backtesting.runs (
                    run_id, preset_name, params_json, status, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    run.run_id,
                    run.preset_name,
                    Jsonb(run.params.model_dump(mode="json")),
                    run.status,
                    run.created_at,
                    run.updated_at,
                ),
            )

    def get_run(self, run_id: UUID) -> RunRecord | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT run_id, preset_name, params_json, status, created_at, updated_at
                FROM backtesting.runs
                WHERE run_id = %s
                """,
                (run_id,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def get_latest_active_run(self, preset_name: str) -> RunRecord | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT run_id, preset_name, params_json, status, created_at, updated_at
                FROM backtesting.runs
                WHERE preset_name = %s AND status = 'active'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (preset_name,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def save_presets(
        self, run_id: UUID, presets: list[tuple[int, PresetOutbound]]
    ) -> None:
        if not presets:
            return
        rows = [
            (run_id, idx, Jsonb(preset.model_dump(mode="json")))
            for idx, preset in presets
        ]
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO backtesting.presets (run_id, preset_index, config_json)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (run_id, preset_index)
                    DO UPDATE SET config_json = EXCLUDED.config_json
                    """,
                    rows,
                )

    def load_presets(self, run_id: UUID) -> dict[int, PresetOutbound]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT preset_index, config_json
                FROM backtesting.presets
                WHERE run_id = %s
                ORDER BY preset_index ASC
                """,
                (run_id,),
            ).fetchall()
        return {
            int(row["preset_index"]): PresetOutbound.model_validate(row["config_json"])
            for row in rows
        }

    def save_missions(self, run_id: UUID, missions: list[MissionRecord]) -> None:
        if not missions:
            return
        rows = [
            (
                run_id,
                m.mission_id,
                m.name,
                m.cycle,
                m.kind,
                m.preset_index,
                m.data_start_datetime,
                m.data_end_datetime,
                Jsonb(m.config.model_dump(mode="json")) if m.config is not None else None,
                m.status,
                m.error_message,
                m.started_at,
                m.finished_at,
            )
            for m in missions
        ]
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO backtesting.missions (
                        run_id, mission_id, name, cycle, kind, preset_index,
                        data_start_datetime, data_end_datetime, config_json,
                        status, error_message, started_at, finished_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, mission_id)
                    DO UPDATE SET
                        name = EXCLUDED.name,
                        cycle = EXCLUDED.cycle,
                        kind = EXCLUDED.kind,
                        preset_index = EXCLUDED.preset_index,
                        data_start_datetime = EXCLUDED.data_start_datetime,
                        data_end_datetime = EXCLUDED.data_end_datetime,
                        config_json = EXCLUDED.config_json,
                        status = EXCLUDED.status,
                        error_message = EXCLUDED.error_message,
                        started_at = EXCLUDED.started_at,
                        finished_at = EXCLUDED.finished_at
                    """,
                    rows,
                )

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]:
        with self._pool.connection() as conn:
            if kind is None:
                rows = conn.execute(
                    """
                    SELECT run_id, mission_id, name, cycle, kind, preset_index,
                           data_start_datetime, data_end_datetime, config_json,
                           status, error_message, started_at, finished_at
                    FROM backtesting.missions
                    WHERE run_id = %s
                    """,
                    (run_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT run_id, mission_id, name, cycle, kind, preset_index,
                           data_start_datetime, data_end_datetime, config_json,
                           status, error_message, started_at, finished_at
                    FROM backtesting.missions
                    WHERE run_id = %s AND kind = %s
                    """,
                    (run_id, kind),
                ).fetchall()
        records = [self._row_to_mission(row) for row in rows]
        records.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return records

    def list_pending_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> list[MissionRecord]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, mission_id, name, cycle, kind, preset_index,
                       data_start_datetime, data_end_datetime, config_json,
                       status, error_message, started_at, finished_at
                FROM backtesting.missions
                WHERE run_id = %s
                  AND kind = %s
                  AND status IN ('pending', 'failed')
                """,
                (run_id, kind),
            ).fetchall()
        records = [self._row_to_mission(row) for row in rows]
        records.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return records

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None:
        now = _utc_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'running', started_at = %s, error_message = NULL
                WHERE run_id = %s AND mission_id = %s
                """,
                (now, run_id, mission_id),
            )

    def mark_mission_completed(self, run_id: UUID, mission_id: str) -> None:
        now = _utc_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'completed', finished_at = %s, error_message = NULL
                WHERE run_id = %s AND mission_id = %s
                """,
                (now, run_id, mission_id),
            )

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None:
        now = _utc_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'failed', finished_at = %s, error_message = %s
                WHERE run_id = %s AND mission_id = %s
                """,
                (now, error_message, run_id, mission_id),
            )

    def has_unfinished_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> bool:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM backtesting.missions
                WHERE run_id = %s
                  AND kind = %s
                  AND status != 'completed'
                LIMIT 1
                """,
                (run_id, kind),
            ).fetchone()
        return row is not None

    def update_run_status(self, run_id: UUID, status: RunStatus) -> None:
        now = _utc_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.runs
                SET status = %s, updated_at = %s
                WHERE run_id = %s
                """,
                (status, now, run_id),
            )

    @staticmethod
    def _row_to_run(row: dict[str, Any]) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            preset_name=row["preset_name"],
            params=RunParams.model_validate(row["params_json"]),
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_mission(row: dict[str, Any]) -> MissionRecord:
        config_raw = row["config_json"]
        return MissionRecord(
            run_id=row["run_id"],
            mission_id=row["mission_id"],
            name=row["name"],
            cycle=row["cycle"],
            kind=row["kind"],
            preset_index=row["preset_index"],
            data_start_datetime=row["data_start_datetime"],
            data_end_datetime=row["data_end_datetime"],
            config=(
                PresetInbound.model_validate(config_raw)
                if config_raw is not None
                else None
            ),
            status=row["status"],
            error_message=row["error_message"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )


class InMemoryMissionStore:
    """In-memory MissionStore implementation for deterministic unit tests."""

    def __init__(self) -> None:
        self._runs: dict[UUID, RunRecord] = {}
        self._presets: dict[UUID, dict[int, PresetOutbound]] = {}
        self._missions: dict[UUID, dict[str, MissionRecord]] = {}

    def init_schema(self) -> None:
        return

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
        self, run_id: UUID, presets: list[tuple[int, PresetOutbound]]
    ) -> None:
        bucket = self._presets.setdefault(run_id, {})
        for idx, preset in presets:
            bucket[idx] = preset.model_copy(deep=True)

    def load_presets(self, run_id: UUID) -> dict[int, PresetOutbound]:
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
        items = [
            m for m in bucket.values() if kind is None or m.kind == kind
        ]
        items.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return items

    def list_pending_missions(
        self, run_id: UUID, *, kind: MissionKind = "is"
    ) -> list[MissionRecord]:
        bucket = self._missions.get(run_id, {})
        items = [
            m
            for m in bucket.values()
            if m.kind == kind and m.status in ("pending", "failed")
        ]
        items.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return items

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="running",
            started_at=_utc_now_naive(),
            error_message=None,
        )

    def mark_mission_completed(self, run_id: UUID, mission_id: str) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="completed",
            finished_at=_utc_now_naive(),
            error_message=None,
        )

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None:
        self._update_mission(
            run_id,
            mission_id,
            status="failed",
            finished_at=_utc_now_naive(),
            error_message=error_message,
        )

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
            update={"status": status, "updated_at": _utc_now_naive()}
        )

    def _update_mission(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        status: MissionStatus,
        error_message: str | None,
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
        if started_at is not None:
            updates["started_at"] = started_at
        if finished_at is not None:
            updates["finished_at"] = finished_at
        bucket[mission_id] = current.model_copy(update=updates)
