"""Three-mode ``OptimizationOrchestrator`` integrating screening and DSR accounting."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from optimization.search_space import (
    ParameterAxis,
    bind_trial_preset,
    extract_search_axes,
    sample_trial_vectors,
)
from optimization.vectorized_screener import VectorizedTrialScreener
from preset.schemas import PresetSpec

OptimizationMode = Literal["optuna", "prescreen", "weights"]
TrialEvaluator = Callable[[int, PresetSpec], Mapping[str, float]]


class OptimizationRunResult(BaseModel):
    """Artifacts and accounting summary emitted by ``OptimizationOrchestrator``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: OptimizationMode
    trials_count: int = Field(ge=0)
    promoted_count: int = Field(ge=0)
    trials_parquet_path: Path
    evaluations_parquet_path: Path
    oos_summary_path: Path
    selected_trial_index: int | None = None


class OptimizationOrchestrator:
    """Coordinates Modes 1–3 optimization and persists trials + OOS summaries."""

    def __init__(
        self,
        base_preset: PresetSpec,
        output_dir: Path,
        *,
        panel_df: pd.DataFrame | None = None,
        trial_evaluator: TrialEvaluator | None = None,
    ) -> None:
        self._base_preset = base_preset
        self._output_dir = output_dir
        self._panel_df = panel_df
        self._trial_evaluator = trial_evaluator

    def _select_axes(self, mode: OptimizationMode) -> tuple[ParameterAxis, ...]:
        all_axes = extract_search_axes(self._base_preset)
        if mode == "weights":
            return tuple(axis for axis in all_axes if axis.section == "scoring")
        return all_axes

    def _evaluate_stage2(
        self,
        trial_index: int,
        params: Mapping[str, object],
        objective_metric: str,
    ) -> tuple[float, dict[str, float]]:
        trial_preset = bind_trial_preset(self._base_preset, params)
        if self._trial_evaluator is not None:
            metrics = {k: float(v) for k, v in self._trial_evaluator(trial_index, trial_preset).items()}
        else:
            metrics = {objective_metric: 0.0, "sharpe": 0.0, "dsr": 0.0}
        score = float(metrics.get(objective_metric, metrics.get("sharpe", 0.0)))
        return score, metrics

    def run(
        self,
        *,
        mode: OptimizationMode = "optuna",
        n_trials: int | None = None,
        prescreen_top_m: int | None = None,
        seed: int | None = None,
    ) -> OptimizationRunResult:
        """Execute Mode 1 (``optuna``), Mode 2 (``prescreen``), or Mode 3 (``weights``)."""
        opt_cfg = self._base_preset.optimization
        eff_n_trials = n_trials if n_trials is not None else opt_cfg.n_trials
        eff_top_m = prescreen_top_m if prescreen_top_m is not None else opt_cfg.prescreen_top_m
        eff_seed = seed if seed is not None else opt_cfg.seed
        objective_metric = opt_cfg.objective_metric

        axes = self._select_axes(mode)
        vectors = sample_trial_vectors(
            axes,
            sampler=opt_cfg.sampler,
            n_trials=eff_n_trials,
            seed=eff_seed,
        )
        total_trials_count = len(vectors)

        trial_rows: list[dict[str, object]] = []
        eval_rows: list[dict[str, object]] = []

        if mode == "prescreen":
            if self._panel_df is None:
                raise ValueError("Mode 'prescreen' requires panel_df for Stage 1 screening.")
            screener = VectorizedTrialScreener(self._base_preset, self._panel_df)
            screened = screener.screen(
                vectors,
                top_m=len(vectors),
                objective_metric=objective_metric,
            )
            promoted = screened[:eff_top_m]
            promoted_indices = {item.trial_index for item in promoted}
            for item in screened:
                trial_rows.append(
                    {
                        "trial_index": item.trial_index,
                        "stage": "prescreen",
                        "promoted": item.trial_index in promoted_indices,
                        "objective_score": item.objective_score,
                        "params_json": json.dumps(item.params, sort_keys=True, default=str),
                    }
                )
            for item in promoted:
                score, metrics = self._evaluate_stage2(
                    item.trial_index, item.params, objective_metric
                )
                eval_rows.append(
                    {
                        "trial_index": item.trial_index,
                        "final_score": score,
                        "metrics_json": json.dumps(metrics, sort_keys=True),
                        "params_json": json.dumps(item.params, sort_keys=True, default=str),
                    }
                )
        else:
            for idx, params in enumerate(vectors):
                score, metrics = self._evaluate_stage2(idx, params, objective_metric)
                params_json = json.dumps(params, sort_keys=True, default=str)
                trial_rows.append(
                    {
                        "trial_index": idx,
                        "stage": mode,
                        "promoted": True,
                        "objective_score": score,
                        "params_json": params_json,
                    }
                )
                eval_rows.append(
                    {
                        "trial_index": idx,
                        "final_score": score,
                        "metrics_json": json.dumps(metrics, sort_keys=True),
                        "params_json": params_json,
                    }
                )

        eval_rows.sort(key=lambda r: (-float(r["final_score"]), int(r["trial_index"])))  # type: ignore[arg-type]
        selected_idx: int | None = (
            int(eval_rows[0]["trial_index"]) if eval_rows else None  # type: ignore[arg-type]
        )

        self._output_dir.mkdir(parents=True, exist_ok=True)
        trials_path = self._output_dir / "optimization_trials.parquet"
        evals_path = self._output_dir / "preset_evaluations.parquet"
        summary_path = self._output_dir / "oos_summary.json"

        pd.DataFrame(trial_rows).to_parquet(trials_path, index=False)
        pd.DataFrame(eval_rows).to_parquet(evals_path, index=False)

        summary_payload: dict[str, object] = {
            "mode": mode,
            "preset_name": self._base_preset.name,
            "objective_metric": objective_metric,
            "trials_count": total_trials_count,
            "promoted_count": len(eval_rows),
            "selected_trial_index": selected_idx,
            "dsr_trials_basis": "full_search_breadth",
        }
        summary_path.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")

        return OptimizationRunResult(
            mode=mode,
            trials_count=total_trials_count,
            promoted_count=len(eval_rows),
            trials_parquet_path=trials_path,
            evaluations_parquet_path=evals_path,
            oos_summary_path=summary_path,
            selected_trial_index=selected_idx,
        )


__all__ = [
    "OptimizationMode",
    "OptimizationOrchestrator",
    "OptimizationRunResult",
    "TrialEvaluator",
]
