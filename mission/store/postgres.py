from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from market_data.db.pool import DatabasePool
from mission.plan import RunWindowRecord
from mission.schemas import MissionKind, MissionRecord, RunRecord, RunStatus
from mission.store.common import INIT_SQL_PATH, _local_now_naive, _mission_sort_key
from mission.store.postgres_mappers import (
    INSERT_RUN_SQL,
    UPSERT_MISSION_SQL,
    UPSERT_OOS_SELECTION_SQL,
    UPSERT_PRESET_EVALUATION_SQL,
    UPSERT_PRESET_SQL,
    row_to_mission,
    row_to_oos_selection,
    row_to_preset_evaluation,
    row_to_run,
    serialize_mission_rows,
    serialize_preset_evaluation_rows,
)
from oos.schemas import OOSCycleReport, OOSStatus, PresetEvaluation
from preset.schemas import Preset


class PostgresMissionStore:
    """Postgres-backed MissionStore reusing ``market_data.db.pool.DatabasePool``."""

    _UPSERT_MISSION_SQL = UPSERT_MISSION_SQL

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
                INSERT_RUN_SQL,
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
                    cur.executemany(UPSERT_PRESET_SQL, preset_rows)
            if missions:
                mission_rows = self._serialize_mission_rows(run.run_id, missions)
                with conn.cursor() as cur:
                    cur.executemany(self._UPSERT_MISSION_SQL, mission_rows)

    def create_run(self, run: RunRecord) -> None:
        with self._pool.transaction() as conn:
            conn.execute(
                INSERT_RUN_SQL,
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
                cur.executemany(UPSERT_PRESET_SQL, rows)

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

    @staticmethod
    def _serialize_mission_rows(
        run_id: UUID, missions: list[MissionRecord]
    ) -> list[tuple[Any, ...]]:
        return serialize_mission_rows(run_id, missions)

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
        rows = serialize_preset_evaluation_rows(
            run_id, evaluations, _local_now_naive()
        )
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(UPSERT_PRESET_EVALUATION_SQL, rows)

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
        return [row_to_preset_evaluation(row) for row in rows]

    def save_oos_selection(self, report: OOSCycleReport) -> None:
        now = _local_now_naive()
        with self._pool.transaction() as conn:
            conn.execute(
                UPSERT_OOS_SELECTION_SQL,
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
        return [row_to_oos_selection(row) for row in rows]

    def save_run_windows(
        self, run_id: UUID, windows: list[RunWindowRecord]
    ) -> None:
        if not windows:
            return
        rows = [
            (
                run_id,
                w.window_id,
                w.cycle,
                w.kind,
                w.data_start_datetime,
                w.data_end_datetime,
                Jsonb(list(w.symbols)),
                w.created_at,
            )
            for w in windows
        ]
        sql = """
            INSERT INTO backtesting.run_windows (
                run_id, window_id, cycle, kind,
                data_start_datetime, data_end_datetime,
                symbols_json, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, window_id) DO UPDATE SET
                cycle = EXCLUDED.cycle,
                kind = EXCLUDED.kind,
                data_start_datetime = EXCLUDED.data_start_datetime,
                data_end_datetime = EXCLUDED.data_end_datetime,
                symbols_json = EXCLUDED.symbols_json
        """
        with self._pool.transaction() as conn:
            with conn.cursor() as cur:
                cur.executemany(sql, rows)

    def get_run_window(
        self, run_id: UUID, window_id: str
    ) -> RunWindowRecord | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT run_id, window_id, cycle, kind,
                       data_start_datetime, data_end_datetime,
                       symbols_json, created_at
                FROM backtesting.run_windows
                WHERE run_id = %s AND window_id = %s
                """,
                (run_id, window_id),
            ).fetchone()
        return self._row_to_run_window(row) if row is not None else None

    def list_run_windows(
        self, run_id: UUID, *, kind: MissionKind | None = None
    ) -> list[RunWindowRecord]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                """
                SELECT run_id, window_id, cycle, kind,
                       data_start_datetime, data_end_datetime,
                       symbols_json, created_at
                FROM backtesting.run_windows
                WHERE run_id = %s
                  AND (%s::text IS NULL OR kind = %s)
                ORDER BY cycle ASC, kind ASC, data_start_datetime ASC, window_id ASC
                """,
                (run_id, kind, kind),
            ).fetchall()
        return [self._row_to_run_window(row) for row in rows]

    @staticmethod
    def _row_to_run_window(row: Mapping[str, Any]) -> RunWindowRecord:
        raw_symbols = row["symbols_json"]
        symbols = tuple(str(s) for s in raw_symbols) if isinstance(raw_symbols, list) else ()
        return RunWindowRecord(
            run_id=row["run_id"],
            window_id=str(row["window_id"]),
            cycle=str(row["cycle"]),
            kind=row["kind"],
            data_start_datetime=row["data_start_datetime"],
            data_end_datetime=row["data_end_datetime"],
            symbols=symbols,
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_run(row: Mapping[str, Any]) -> RunRecord:
        return row_to_run(row)

    @staticmethod
    def _row_to_mission(row: Mapping[str, Any]) -> MissionRecord:
        return row_to_mission(row)
