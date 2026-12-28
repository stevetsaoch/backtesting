from dataclasses import dataclass
from pydantic import BaseModel, field_validator
from candidate.schemas import (
    AggregationMethod,
    FactorRankingConfigs,
    FactorRankingPreset,
)
from schemas import Operator, SweepConfig, normalize_bar_spec_requirement


# factor
@dataclass(frozen=True)
class FactorConfig:
    name: str
    operator: Operator
    threshold: float
    bar_spec_requirement: str
    # for ranking,
    ascending: bool
    ranking_config: FactorRankingConfigs
    bar_buffer_size: int


class FactorPreset(BaseModel):
    name: str
    operator: str
    threshold: float
    bar_spec_requirement: str
    # for ranking,
    ascending: bool
    ranking_config: FactorRankingPreset
    bar_buffer_size: int
    sweep: SweepConfig | list[SweepConfig] | None = None

    @field_validator("bar_spec_requirement")
    @classmethod
    def _normalize_bar_spec(cls, v: str) -> str:
        return normalize_bar_spec_requirement(v)


# signal
@dataclass(frozen=True)
class SignalMeta:
    name: str
    factor_configs: list[FactorConfig]
    internal_aggregation_method: AggregationMethod
    is_entry_signal: bool
    is_exit_signal: bool


class SignalMetaPreset(BaseModel):
    name: str
    factor_configs: list[str]
    internal_aggregation_method: str
    is_entry_signal: bool
    is_exit_signal: bool
