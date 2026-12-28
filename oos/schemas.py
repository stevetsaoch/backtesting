from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

OOSSelectorName = Literal["plateau_risk", "composite", "sharpe"]
OOSCycleStatus = Literal["pending_oos", "completed", "no_qualifying_preset", "failed"]
OOSStatus = Literal["pending", "running", "completed", "skipped", "failed"]
EvaluationKind = Literal["is", "oos"]


class OOSSelectionConfig(BaseModel):
    """Configuration for post-IS preset selection and OOS execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    selector: OOSSelectorName = "plateau_risk"
    top_k: int = Field(default=1, ge=1)
    min_trades: int = Field(default=10, ge=0)
    max_drawdown: float = Field(default=0.25, gt=0.0, le=1.0)
    min_profit_factor: float = Field(default=1.0, ge=0.0)
    min_win_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    require_positive_return: bool = True
    plateau_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    embargo_days: int = Field(default=0, ge=0)
    allow_fallback: bool = False
    risk_free_rate: float = Field(default=0.0, ge=0.0)
    annualization_days: int = Field(default=252, ge=1)


class PresetMetrics(BaseModel):
    """Aggregated performance metrics for one (run_id, cycle, kind, preset_index)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    cycle: str
    kind: EvaluationKind
    preset_index: int
    mission_ids: list[str] = Field(default_factory=list)

    starting_balance: Decimal
    ending_balance: Decimal
    total_return: float
    annualized_return: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    max_drawdown: float
    volatility: float

    trade_count: int
    win_count: int
    loss_count: int
    win_rate: float
    profit_factor: float
    expectancy: float

    return_skewness: float = 0.0
    return_kurtosis: float = 3.0
    trading_days: int = 0
    deflated_sharpe_ratio: float | None = None


class PresetEvaluation(BaseModel):
    """Quality-gate and ranking result for a single preset within a cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    metrics: PresetMetrics
    passed_gates: bool
    failed_gate_reasons: list[str] = Field(default_factory=list)
    base_score: float
    neighbor_score: float | None = None
    neighbor_count: int = 0
    final_score: float
    rank: int | None = None
    selected: bool = False
    is_fallback: bool = False
    sweep_coords: dict[str, int] = Field(default_factory=dict)


class OOSCycleReport(BaseModel):
    """Selection and OOS validation report for one walk-forward cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    cycle: str
    selector: OOSSelectorName
    config: OOSSelectionConfig
    status: OOSCycleStatus
    trials_count: int
    selected_preset_indices: list[int] = Field(default_factory=list)
    is_evaluations: list[PresetEvaluation] = Field(default_factory=list)
    oos_metrics: list[PresetMetrics] = Field(default_factory=list)
    wfe_return_ratio: dict[int, float | None] = Field(default_factory=dict)
    wfe_sharpe_ratio: dict[int, float | None] = Field(default_factory=dict)


class OOSRunSummary(BaseModel):
    """Top-level OOS summary persisted to disk for CLI and GUI consumption."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    preset_name: str
    oos_status: OOSStatus
    generated_at: datetime.datetime
    cycles: list[OOSCycleReport] = Field(default_factory=list)
