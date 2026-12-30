from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from candidate.schemas import RankingConfig, RankingPreset
from indicator.schemas import (
    IndicatorFieldConfig,
    IndicatorFieldPreset,
    IndicatorMeta,
    IndicatorMetaPreset,
)
from market_data.provider.prefilter import PreFilterDiagnostics
from oos.schemas import OOSStatus
from preset.schemas import Preset, UniversePreFilterConfig
from schemas import (
    BacktestingConfig,
    BacktestingPreset,
    CatalogConfig,
    CatalogPreset,
    ManagerConfig,
    ManagerPreset,
    VenueConfig,
    VenuePreset,
)
from trading_rule.schemas import TradingRule, TradingRulePreset
from trading_signal.schemas import (
    FactorConfig,
    FactorPreset,
    SignalMeta,
    SignalMetaPreset,
)

RunStatus = Literal["active", "completed", "failed"]
MissionKind = Literal["is", "oos"]
MissionStatus = Literal["pending", "running", "completed", "failed"]


class RunParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window_size: int
    window_unit: Literal["day", "month"]
    is_window_size: int
    oos_window_size: int
    cycle: int
    start_date: datetime.date
    embargo_days: int = 0
    prefilter: UniversePreFilterConfig | None = None


class WindowPreFilterAudit(BaseModel):
    """Persisted pre-filter diagnostics for a single IS or OOS window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    cycle: str
    kind: MissionKind
    diagnostics: PreFilterDiagnostics
    recorded_at: datetime.datetime = Field(default_factory=datetime.datetime.now)


PreFilterAuditEntry = WindowPreFilterAudit


class PreFilterAuditReport(BaseModel):
    """Serialized audit report written to ``prefilter_audit.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    preset_name: str
    entries: list[WindowPreFilterAudit] = Field(default_factory=list)


class RunRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    preset_name: str
    params: RunParams
    status: RunStatus = "active"
    oos_status: OOSStatus = "pending"
    created_at: datetime.datetime
    updated_at: datetime.datetime


class MissionInbound(BaseModel):
    # state
    name: str
    mission: str
    cycle: str
    oos: bool
    preset_index: str
    data_start_datetime: datetime.datetime
    data_end_datetime: datetime.datetime
    is_finished: bool

    # config
    actor_name: str = "consolidation_and_breakout"
    strategy_name: str = "consolidation_and_breakout"
    indicator_field_presets: list[IndicatorFieldPreset]
    indicator_meta_presets: list[IndicatorMetaPreset]
    trading_signal_factor_presets: list[FactorPreset]
    trading_signal_meta_presets: list[SignalMetaPreset]
    trading_rule_preset: TradingRulePreset
    candidate_ranking_preset: RankingPreset
    manager_preset: ManagerPreset
    venue_preset: VenuePreset
    catalog_preset: CatalogPreset
    backtesting_preset: BacktestingPreset


class MissionRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    mission_id: str
    name: str
    cycle: str
    kind: MissionKind
    preset_index: int | None = None
    data_start_datetime: datetime.datetime
    data_end_datetime: datetime.datetime
    config: Preset | None = None
    status: MissionStatus = "pending"
    ending_balance: Decimal | None = None
    error_message: str | None = None
    started_at: datetime.datetime | None = None
    finished_at: datetime.datetime | None = None

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> MissionRecord:
        if self.kind == "is":
            if self.config is None:
                raise ValueError("IS mission record requires a non-null config.")
            if self.preset_index is None:
                raise ValueError("IS mission record requires a non-null preset_index.")
        return self

    def to_mission_inbound(self) -> MissionInbound:
        if self.config is None or self.preset_index is None:
            raise ValueError(
                f"Mission '{self.mission_id}' (kind={self.kind}) has no executable Preset config."
            )
        return MissionInbound(
            name=self.name,
            mission=self.mission_id,
            cycle=self.cycle,
            oos=self.kind == "oos",
            preset_index=str(self.preset_index),
            data_start_datetime=self.data_start_datetime,
            data_end_datetime=self.data_end_datetime,
            is_finished=self.status == "completed",
            actor_name=self.config.actor_name,
            strategy_name=self.config.strategy_name,
            indicator_field_presets=self.config.indicator_field_presets,
            indicator_meta_presets=self.config.indicator_meta_presets,
            trading_signal_factor_presets=self.config.trading_signal_factor_presets,
            trading_signal_meta_presets=self.config.trading_signal_meta_presets,
            trading_rule_preset=self.config.trading_rule_preset,
            candidate_ranking_preset=self.config.candidate_ranking_preset,
            manager_preset=self.config.manager_preset,
            venue_preset=self.config.venue_preset,
            catalog_preset=self.config.catalog_preset,
            backtesting_preset=self.config.backtesting_preset,
        )


class MissionOutbound(BaseModel):
    # state
    name: str
    mission: str
    cycle: str
    oos: bool
    preset_index: str | None
    is_finished: bool

    # config
    actor_name: str = "consolidation_and_breakout"
    strategy_name: str = "consolidation_and_breakout"
    indicator_fields: list[IndicatorFieldConfig]
    indicator_metas: list[IndicatorMeta]
    trading_signal_factors: list[FactorConfig]
    trading_signal_metas: list[SignalMeta]
    candidate_ranking_config: RankingConfig
    trading_rule: TradingRule
    managers: ManagerConfig
    venue: VenueConfig
    catalog: CatalogConfig
    backtesting_config: BacktestingConfig
