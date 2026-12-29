from __future__ import annotations

import datetime
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from mission.schemas import MissionRecord, RunParams, RunRecord
from oos.schemas import (
    OOSCycleReport,
    OOSSelectionConfig,
    PresetEvaluation,
    PresetMetrics,
)
from preset.schemas import Preset

INSERT_RUN_SQL = """
    INSERT INTO backtesting.runs (
        run_id, preset_name, params_json, status, oos_status, created_at, updated_at
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s)
"""

UPSERT_PRESET_SQL = """
    INSERT INTO backtesting.presets (run_id, preset_index, config_json)
    VALUES (%s, %s, %s)
    ON CONFLICT (run_id, preset_index)
    DO UPDATE SET config_json = EXCLUDED.config_json
"""

UPSERT_MISSION_SQL = """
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

UPSERT_PRESET_EVALUATION_SQL = """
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
"""

UPSERT_OOS_SELECTION_SQL = """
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
"""


def serialize_mission_rows(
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


def serialize_preset_evaluation_rows(
    run_id: UUID,
    evaluations: list[PresetEvaluation],
    created_at: datetime.datetime,
) -> list[tuple[Any, ...]]:
    return [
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
            created_at,
        )
        for ev in evaluations
    ]


def row_to_run(row: Mapping[str, Any]) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        preset_name=row["preset_name"],
        params=RunParams.model_validate(row["params_json"]),
        status=row["status"],
        oos_status=row.get("oos_status") or "pending",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def row_to_mission(row: Mapping[str, Any]) -> MissionRecord:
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


def row_to_preset_evaluation(row: Mapping[str, Any]) -> PresetEvaluation:
    return PresetEvaluation(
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


def row_to_oos_selection(row: Mapping[str, Any]) -> OOSCycleReport:
    return OOSCycleReport(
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
