from __future__ import annotations

import datetime
from decimal import Decimal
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
from oos.schemas import (
    OOSCycleReport,
    OOSSelectionConfig,
    OOSStatus,
    PresetEvaluation,
    PresetMetrics,
)
from preset.schemas import Preset

INIT_SQL_PATH = Path(__file__).resolve().parent / "sql" / "init.sql"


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

    def create_run_with_missions(
        self,
        run: RunRecord,
        presets: list[tuple[int, Preset]],
        missions: list[MissionRecord],
    ) -> None:
        with self._pool.transaction() as conn:
            conn.execute(
                """
                INSERT INTO backtesting.runs (
                    run_id, preset_name, params_json, status, oos_status, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    run.run_id,
                    run.preset_name,
                    Jsonb(run.params.model_dump(mode="json")),
                    run.status,
                    run.oos_status,
                    run.created_at,
                    run.updated_at,
                ),
            )
            if presets:
                preset_rows = [
                    (run.run_id, idx, Jsonb(preset.model_dump(mode="json")))
                    for idx, preset in presets
                ]
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO backtesting.presets (run_id, preset_index, config_json)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (run_id, preset_index)
                        DO UPDATE SET config_json = EXCLUDED.config_json
                        """,
                        preset_rows,
                    )
            if missions:
                mission_rows = self._serialize_mission_rows(run.run_id, missions)
                with conn.cursor() as cur:
                    cur.executemany(self._UPSERT_MISSION_SQL, mission_rows)

    def create_run(self, run: RunRecord) -> None:
        with self._pool.transaction() as conn:
            conn.execute(
                """
                INSERT INTO backtesting.runs (
                    run_id, preset_name, params_json, status, oos_status, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    run.run_id,
                    run.preset_name,
                    Jsonb(run.params.model_dump(mode="json")),
                    run.status,
                    run.oos_status,
                    run.created_at,
                    run.updated_at,
                ),
            )

    def get_run(self, run_id: UUID) -> RunRecord | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT run_id, preset_name, params_json, status, oos_status, created_at, updated_at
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
                SELECT run_id, preset_name, params_json, status, oos_status, created_at, updated_at
                FROM backtesting.runs
                WHERE preset_name = %s AND status = 'active'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (preset_name,),
            ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def save_presets(
        self, run_id: UUID, presets: list[tuple[int, Preset]]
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

    def load_presets(self, run_id: UUID) -> dict[int, Preset]:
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
            int(row["preset_index"]): Preset.model_validate(row["config_json"])
            for row in rows
        }

    _UPSERT_MISSION_SQL = """
        INSERT INTO backtesting.missions (
            run_id, mission_id, name, cycle, kind, preset_index,
            data_start_datetime, data_end_datetime, config_json,
            status, ending_balance, error_message, started_at, finished_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
            ending_balance = EXCLUDED.ending_balance,
            error_message = EXCLUDED.error_message,
            started_at = EXCLUDED.started_at,
            finished_at = EXCLUDED.finished_at
    """

    @staticmethod
    def _serialize_mission_rows(
        run_id: UUID, missions: list[MissionRecord]
    ) -> list[tuple[Any, ...]]:
        return [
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
                m.ending_balance,
                m.error_message,
                m.started_at,
                m.finished_at,
            )
            for m in missions
        ]

    def save_missions(self, run_id: UUID, missions: list[MissionRecord]) -> None:
        if not missions:
            return
        rows = self._serialize_mission_rows(run_id, missions)
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(self._UPSERT_MISSION_SQL, rows)

    def list_missions(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[MissionRecord]:
        with self._pool.connection() as conn:
            if kind is None:
                rows = conn.execute(
                    """
                    SELECT run_id, mission_id, name, cycle, kind, preset_index,
                           data_start_datetime, data_end_datetime, config_json,
                           status, ending_balance, error_message, started_at, finished_at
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
                           status, ending_balance, error_message, started_at, finished_at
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
                       status, ending_balance, error_message, started_at, finished_at
                FROM backtesting.missions
                WHERE run_id = %s
                  AND kind = %s
                  AND status IN ('pending', 'failed')
                  AND config_json IS NOT NULL
                """,
                (run_id, kind),
            ).fetchall()
        records = [self._row_to_mission(row) for row in rows]
        records.sort(key=lambda m: _mission_sort_key(m.mission_id))
        return records

    def reset_running_missions(self, run_id: UUID) -> int:
        with self._pool.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'pending', started_at = NULL
                WHERE run_id = %s AND status = 'running'
                """,
                (run_id,),
            )
            return int(cur.rowcount) if cur.rowcount is not None and cur.rowcount > 0 else 0

    def mark_mission_pending(self, run_id: UUID, mission_id: str) -> None:
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'pending', started_at = NULL
                WHERE run_id = %s AND mission_id = %s
                """,
                (run_id, mission_id),
            )

    def mark_mission_running(self, run_id: UUID, mission_id: str) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'running', started_at = %s, error_message = NULL
                WHERE run_id = %s AND mission_id = %s
                """,
                (now, run_id, mission_id),
            )

    def mark_mission_completed(
        self,
        run_id: UUID,
        mission_id: str,
        *,
        ending_balance: Decimal | None = None,
    ) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'completed',
                    ending_balance = %s,
                    finished_at = %s,
                    error_message = NULL
                WHERE run_id = %s AND mission_id = %s
                """,
                (ending_balance, now, run_id, mission_id),
            )

    def mark_mission_failed(
        self, run_id: UUID, mission_id: str, error_message: str
    ) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.missions
                SET status = 'failed', finished_at = %s, error_message = %s
                WHERE run_id = %s AND mission_id = %s
                """,
                (now, error_message, run_id, mission_id),
            )

    def get_last_completed_balance(
        self, run_id: UUID, name: str
    ) -> Decimal | None:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT mission_id, ending_balance
                FROM backtesting.missions
                WHERE run_id = %s
                  AND name = %s
                  AND status = 'completed'
                  AND ending_balance IS NOT NULL
                """,
                (run_id, name),
            ).fetchall()
        if not rows:
            return None
        latest = max(rows, key=lambda r: _mission_sort_key(str(r["mission_id"])))
        val = latest["ending_balance"]
        return Decimal(str(val)) if val is not None else None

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
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.runs
                SET status = %s, updated_at = %s
                WHERE run_id = %s
                """,
                (status, now, run_id),
            )

    def update_oos_status(self, run_id: UUID, oos_status: OOSStatus) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                UPDATE backtesting.runs
                SET oos_status = %s, updated_at = %s
                WHERE run_id = %s
                """,
                (oos_status, now, run_id),
            )

    def save_preset_evaluations(
        self, run_id: UUID, evaluations: list[PresetEvaluation]
    ) -> None:
        if not evaluations:
            return
        now = _local_now_naive()
        rows = [
            (
                run_id,
                ev.metrics.cycle,
                ev.metrics.kind,
                ev.metrics.preset_index,
                Jsonb(ev.metrics.model_dump(mode="json")),
                ev.passed_gates,
                Jsonb(ev.failed_gate_reasons),
                ev.base_score,
                ev.neighbor_score,
                ev.neighbor_count,
                ev.final_score,
                ev.rank,
                ev.selected,
                ev.is_fallback,
                Jsonb(ev.sweep_coords),
                now,
            )
            for ev in evaluations
        ]
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO backtesting.preset_evaluations (
                        run_id, cycle, kind, preset_index, metrics_json,
                        passed_gates, failed_gate_reasons,
                        base_score, neighbor_score, neighbor_count, final_score,
                        rank, selected, is_fallback, sweep_coords_json, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, cycle, kind, preset_index)
                    DO UPDATE SET
                        metrics_json = EXCLUDED.metrics_json,
                        passed_gates = EXCLUDED.passed_gates,
                        failed_gate_reasons = EXCLUDED.failed_gate_reasons,
                        base_score = EXCLUDED.base_score,
                        neighbor_score = EXCLUDED.neighbor_score,
                        neighbor_count = EXCLUDED.neighbor_count,
                        final_score = EXCLUDED.final_score,
                        rank = EXCLUDED.rank,
                        selected = EXCLUDED.selected,
                        is_fallback = EXCLUDED.is_fallback,
                        sweep_coords_json = EXCLUDED.sweep_coords_json,
                        created_at = EXCLUDED.created_at
                    """,
                    rows,
                )

    def list_preset_evaluations(
        self,
        run_id: UUID,
        *,
        cycle: str | None = None,
        kind: MissionKind | None = None,
    ) -> list[PresetEvaluation]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT metrics_json, passed_gates, failed_gate_reasons,
                       base_score, neighbor_score, neighbor_count, final_score,
                       rank, selected, is_fallback, sweep_coords_json
                FROM backtesting.preset_evaluations
                WHERE run_id = %s
                  AND (%s::text IS NULL OR cycle = %s)
                  AND (%s::text IS NULL OR kind = %s)
                ORDER BY cycle ASC, kind ASC, preset_index ASC
                """,
                (run_id, cycle, cycle, kind, kind),
            ).fetchall()
        return [
            PresetEvaluation(
                metrics=PresetMetrics.model_validate(row["metrics_json"]),
                passed_gates=bool(row["passed_gates"]),
                failed_gate_reasons=list(row["failed_gate_reasons"] or []),
                base_score=float(row["base_score"]),
                neighbor_score=(
                    float(row["neighbor_score"])
                    if row["neighbor_score"] is not None
                    else None
                ),
                neighbor_count=int(row["neighbor_count"]),
                final_score=float(row["final_score"]),
                rank=int(row["rank"]) if row["rank"] is not None else None,
                selected=bool(row["selected"]),
                is_fallback=bool(row["is_fallback"]),
                sweep_coords={
                    str(k): int(v)
                    for k, v in (row["sweep_coords_json"] or {}).items()
                },
            )
            for row in rows
        ]

    def save_oos_selection(self, report: OOSCycleReport) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                """
                INSERT INTO backtesting.oos_selections (
                    run_id, cycle, selector, config_json, status,
                    trials_count, selected_preset_indices,
                    wfe_return_json, wfe_sharpe_json, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, cycle)
                DO UPDATE SET
                    selector = EXCLUDED.selector,
                    config_json = EXCLUDED.config_json,
                    status = EXCLUDED.status,
                    trials_count = EXCLUDED.trials_count,
                    selected_preset_indices = EXCLUDED.selected_preset_indices,
                    wfe_return_json = EXCLUDED.wfe_return_json,
                    wfe_sharpe_json = EXCLUDED.wfe_sharpe_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    report.run_id,
                    report.cycle,
                    report.selector,
                    Jsonb(report.config.model_dump(mode="json")),
                    report.status,
                    report.trials_count,
                    Jsonb(report.selected_preset_indices),
                    Jsonb({str(k): v for k, v in report.wfe_return_ratio.items()}),
                    Jsonb({str(k): v for k, v in report.wfe_sharpe_ratio.items()}),
                    now,
                    now,
                ),
            )

    def list_oos_selections(self, run_id: UUID) -> list[OOSCycleReport]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, cycle, selector, config_json, status,
                       trials_count, selected_preset_indices,
                       wfe_return_json, wfe_sharpe_json
                FROM backtesting.oos_selections
                WHERE run_id = %s
                ORDER BY cycle ASC
                """,
                (run_id,),
            ).fetchall()
        reports: list[OOSCycleReport] = []
        for row in rows:
            reports.append(
                OOSCycleReport(
                    run_id=row["run_id"],
                    cycle=row["cycle"],
                    selector=row["selector"],
                    config=OOSSelectionConfig.model_validate(row["config_json"]),
                    status=row["status"],
                    trials_count=int(row["trials_count"]),
                    selected_preset_indices=[
                        int(i) for i in (row["selected_preset_indices"] or [])
                    ],
                    wfe_return_ratio={
                        int(k): (float(v) if v is not None else None)
                        for k, v in (row["wfe_return_json"] or {}).items()
                    },
                    wfe_sharpe_ratio={
                        int(k): (float(v) if v is not None else None)
                        for k, v in (row["wfe_sharpe_json"] or {}).items()
                    },
                )
            )
        return reports

    @staticmethod
    def _row_to_run(row: dict[str, Any]) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            preset_name=row["preset_name"],
            params=RunParams.model_validate(row["params_json"]),
            status=row["status"],
            oos_status=row.get("oos_status") or "pending",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_mission(row: dict[str, Any]) -> MissionRecord:
        config_raw = row["config_json"]
        eb = row.get("ending_balance")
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
                Preset.model_validate(config_raw)
                if config_raw is not None
                else None
            ),
            status=row["status"],
            ending_balance=Decimal(str(eb)) if eb is not None else None,
            error_message=row["error_message"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )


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
