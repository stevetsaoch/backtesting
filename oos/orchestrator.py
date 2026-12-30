from __future__ import annotations

import datetime
from collections import defaultdict
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import pandas as pd
from loguru import logger

from event.store import EventStore
from mission.manager import MissionManager
from mission.schemas import MissionRecord
from oos.metrics import (
    attach_deflated_sharpe_ratios,
    compute_preset_metrics,
    compute_wfe,
)
from oos.schemas import (
    OOSCycleReport,
    OOSRunSummary,
    OOSSelectionConfig,
    PresetEvaluation,
    PresetMetrics,
)
from oos.selector import SELECTOR_REGISTRY, infer_sweep_coordinates


class OOSRunnerProtocol(Protocol):
    def oos_run(self, *, symbol_size: int | None = None) -> None: ...


def _cycle_sort_key(cycle: str) -> tuple[int, int | str]:
    return (0, int(cycle)) if cycle.isdigit() else (1, cycle)


class OOSOrchestrator:
    """Evaluates completed IS presets per cycle, selects winners, and runs OOS missions."""

    SUMMARY_JSON_NAME = "oos_summary.json"
    EVALUATIONS_PARQUET_NAME = "preset_evaluations.parquet"

    def __init__(
        self,
        *,
        run_id: UUID,
        mission_manager: MissionManager,
        runner: OOSRunnerProtocol,
        event_store: EventStore,
        output_dir: Path,
        config: OOSSelectionConfig,
        symbol_size: int | None = None,
    ) -> None:
        self._run_id = run_id
        self._mission_manager = mission_manager
        self._runner = runner
        self._event_store = event_store
        self._output_dir = output_dir
        self._config = config
        self._symbol_size = symbol_size

    def run(self) -> OOSRunSummary:
        if self._mission_manager.has_unfinished_missions(self._run_id, kind="is"):
            raise ValueError(
                f"Cannot run OOS for run '{self._run_id}': IS missions are not all completed."
            )

        run_record = self._mission_manager.get_run(self._run_id)
        if run_record is None:
            raise ValueError(f"Run '{self._run_id}' not found in MissionStore.")

        self._mission_manager.set_audit_output_dir(self._output_dir)
        self._mission_manager.update_oos_status(self._run_id, "running")
        try:
            presets = self._mission_manager.load_presets(self._run_id)
            sweep_coords = infer_sweep_coordinates(presets)
            selector = SELECTOR_REGISTRY[self._config.selector]

            is_missions = self._mission_manager.list_missions(self._run_id, kind="is")
            is_by_cycle_preset: dict[str, dict[int, list[MissionRecord]]] = defaultdict(
                lambda: defaultdict(list)
            )
            for m in is_missions:
                if m.status == "completed" and m.preset_index is not None:
                    is_by_cycle_preset[m.cycle][m.preset_index].append(m)

            cycles = sorted(is_by_cycle_preset.keys(), key=_cycle_sort_key)
            cycle_evals: dict[str, list[PresetEvaluation]] = {}
            cycle_selected: dict[str, list[int]] = {}
            cycle_is_metrics: dict[str, dict[int, PresetMetrics]] = {}
            any_selected = False

            for cycle in cycles:
                preset_groups = is_by_cycle_preset[cycle]
                raw_metrics: list[PresetMetrics] = [
                    compute_preset_metrics(
                        run_id=self._run_id,
                        cycle=cycle,
                        kind="is",
                        preset_index=p_idx,
                        missions=m_list,
                        event_store=self._event_store,
                        risk_free_rate=self._config.risk_free_rate,
                        annualization_days=self._config.annualization_days,
                    )
                    for p_idx, m_list in sorted(preset_groups.items())
                ]
                metrics_with_dsr = attach_deflated_sharpe_ratios(
                    raw_metrics,
                    annualization_days=self._config.annualization_days,
                )
                evaluations = selector.select(
                    metrics_with_dsr,
                    sweep_coords=sweep_coords,
                    config=self._config,
                )
                self._mission_manager.save_preset_evaluations(self._run_id, evaluations)

                selected_indices = [
                    ev.metrics.preset_index for ev in evaluations if ev.selected
                ]
                cycle_evals[cycle] = evaluations
                cycle_selected[cycle] = selected_indices
                cycle_is_metrics[cycle] = {
                    ev.metrics.preset_index: ev.metrics for ev in evaluations
                }

                if selected_indices:
                    any_selected = True
                    self._mission_manager.materialize_oos_missions(
                        self._run_id, cycle, selected_indices
                    )
                    self._mission_manager.save_oos_selection(
                        OOSCycleReport(
                            run_id=self._run_id,
                            cycle=cycle,
                            selector=self._config.selector,
                            config=self._config,
                            status="pending_oos",
                            trials_count=len(evaluations),
                            selected_preset_indices=selected_indices,
                            is_evaluations=evaluations,
                        )
                    )
                else:
                    logger.warning(
                        "Cycle '{}' in run {} had no qualifying IS presets (allow_fallback=False); skipping OOS.",
                        cycle,
                        self._run_id,
                    )
                    self._mission_manager.save_oos_selection(
                        OOSCycleReport(
                            run_id=self._run_id,
                            cycle=cycle,
                            selector=self._config.selector,
                            config=self._config,
                            status="no_qualifying_preset",
                            trials_count=len(evaluations),
                            selected_preset_indices=[],
                            is_evaluations=evaluations,
                        )
                    )

            if any_selected:
                self._runner.oos_run(symbol_size=self._symbol_size)

            # Compute post-OOS metrics & WFE per cycle
            oos_missions = self._mission_manager.list_missions(self._run_id, kind="oos")
            oos_by_cycle_preset: dict[str, dict[int, list[MissionRecord]]] = defaultdict(
                lambda: defaultdict(list)
            )
            for m in oos_missions:
                if m.status == "completed" and m.preset_index is not None:
                    oos_by_cycle_preset[m.cycle][m.preset_index].append(m)

            cycle_reports: list[OOSCycleReport] = []
            all_oos_evaluations: list[PresetEvaluation] = []

            for cycle in cycles:
                selected_indices = cycle_selected[cycle]
                evaluations = cycle_evals[cycle]
                if not selected_indices:
                    cycle_reports.append(
                        OOSCycleReport(
                            run_id=self._run_id,
                            cycle=cycle,
                            selector=self._config.selector,
                            config=self._config,
                            status="no_qualifying_preset",
                            trials_count=len(evaluations),
                            selected_preset_indices=[],
                            is_evaluations=evaluations,
                        )
                    )
                    continue

                oos_metrics_list: list[PresetMetrics] = []
                cycle_oos_evaluations: list[PresetEvaluation] = []
                wfe_return: dict[int, float | None] = {}
                wfe_sharpe: dict[int, float | None] = {}

                for rank, p_idx in enumerate(selected_indices, start=1):
                    m_list = oos_by_cycle_preset.get(cycle, {}).get(p_idx, [])
                    if not m_list:
                        continue
                    oos_m = compute_preset_metrics(
                        run_id=self._run_id,
                        cycle=cycle,
                        kind="oos",
                        preset_index=p_idx,
                        missions=m_list,
                        event_store=self._event_store,
                        risk_free_rate=self._config.risk_free_rate,
                        annualization_days=self._config.annualization_days,
                    )
                    oos_metrics_list.append(oos_m)
                    is_m = cycle_is_metrics[cycle][p_idx]
                    wr, ws = compute_wfe(is_m, oos_m)
                    wfe_return[p_idx] = wr
                    wfe_sharpe[p_idx] = ws

                    oos_eval = PresetEvaluation(
                        metrics=oos_m,
                        passed_gates=True,
                        failed_gate_reasons=[],
                        base_score=oos_m.sharpe_ratio,
                        neighbor_score=None,
                        neighbor_count=0,
                        final_score=oos_m.sharpe_ratio,
                        rank=rank,
                        selected=True,
                        is_fallback=False,
                        sweep_coords=dict(sweep_coords.get(p_idx, {})),
                    )
                    cycle_oos_evaluations.append(oos_eval)

                if cycle_oos_evaluations:
                    self._mission_manager.save_preset_evaluations(
                        self._run_id, cycle_oos_evaluations
                    )
                    all_oos_evaluations.extend(cycle_oos_evaluations)

                report = OOSCycleReport(
                    run_id=self._run_id,
                    cycle=cycle,
                    selector=self._config.selector,
                    config=self._config,
                    status="completed",
                    trials_count=len(evaluations),
                    selected_preset_indices=selected_indices,
                    is_evaluations=evaluations,
                    oos_metrics=oos_metrics_list,
                    wfe_return_ratio=wfe_return,
                    wfe_sharpe_ratio=wfe_sharpe,
                )
                self._mission_manager.save_oos_selection(report)
                cycle_reports.append(report)

            summary = OOSRunSummary(
                run_id=self._run_id,
                preset_name=run_record.preset_name,
                oos_status="completed",
                generated_at=datetime.datetime.now(),
                cycles=cycle_reports,
            )
            self._write_disk_artifacts(summary, all_oos_evaluations)
            self._mission_manager.update_oos_status(self._run_id, "completed")
            self._mission_manager.finalize_run_if_done(self._run_id, require_oos=True)
            self._log_summary(summary)
            return summary
        except BaseException:
            self._mission_manager.update_oos_status(self._run_id, "failed")
            raise

    def _write_disk_artifacts(
        self,
        summary: OOSRunSummary,
        oos_evaluations: list[PresetEvaluation],
    ) -> None:
        self._output_dir.mkdir(parents=True, exist_ok=True)
        summary_path = self._output_dir / self.SUMMARY_JSON_NAME
        summary_path.write_text(
            summary.model_dump_json(indent=2), encoding="utf-8"
        )

        rows: list[dict[str, Any]] = []
        for cycle_report in summary.cycles:
            for ev in cycle_report.is_evaluations:
                rows.append(self._evaluation_to_flat_row(ev))
        for ev in oos_evaluations:
            rows.append(self._evaluation_to_flat_row(ev))

        parquet_path = self._output_dir / self.EVALUATIONS_PARQUET_NAME
        pd.DataFrame(rows).to_parquet(parquet_path, index=False)

    @staticmethod
    def _evaluation_to_flat_row(ev: PresetEvaluation) -> dict[str, Any]:
        m = ev.metrics
        return {
            "run_id": str(m.run_id),
            "cycle": m.cycle,
            "kind": m.kind,
            "preset_index": m.preset_index,
            "starting_balance": float(m.starting_balance),
            "ending_balance": float(m.ending_balance),
            "total_return": m.total_return,
            "annualized_return": m.annualized_return,
            "sharpe_ratio": m.sharpe_ratio,
            "sortino_ratio": m.sortino_ratio,
            "calmar_ratio": m.calmar_ratio,
            "max_drawdown": m.max_drawdown,
            "volatility": m.volatility,
            "trade_count": m.trade_count,
            "win_count": m.win_count,
            "loss_count": m.loss_count,
            "win_rate": m.win_rate,
            "profit_factor": m.profit_factor,
            "expectancy": m.expectancy,
            "trading_days": m.trading_days,
            "deflated_sharpe_ratio": m.deflated_sharpe_ratio,
            "passed_gates": ev.passed_gates,
            "failed_gate_reasons": "; ".join(ev.failed_gate_reasons),
            "base_score": ev.base_score,
            "neighbor_score": ev.neighbor_score,
            "neighbor_count": ev.neighbor_count,
            "final_score": ev.final_score,
            "rank": ev.rank,
            "selected": ev.selected,
            "is_fallback": ev.is_fallback,
        }

    @staticmethod
    def _log_summary(summary: OOSRunSummary) -> None:
        logger.info(
            "OOS completed for run {} (preset='{}', cycles={}):",
            summary.run_id,
            summary.preset_name,
            len(summary.cycles),
        )
        for c in summary.cycles:
            if c.status == "no_qualifying_preset":
                logger.info(
                    "  cycle={} status=no_qualifying_preset trials={}",
                    c.cycle,
                    c.trials_count,
                )
            else:
                logger.info(
                    "  cycle={} status={} trials={} selected={} wfe_return={} wfe_sharpe={}",
                    c.cycle,
                    c.status,
                    c.trials_count,
                    c.selected_preset_indices,
                    c.wfe_return_ratio,
                    c.wfe_sharpe_ratio,
                )
