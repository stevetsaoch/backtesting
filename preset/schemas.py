from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from candidate.schemas import RankingPreset
from indicator.schemas import IndicatorFieldPreset, IndicatorMetaPreset
from market_data.provider.lookback import TrailingLookbackConfig
from market_data.provider.prefilter import MissingSummaryPolicy
from market_data.summary.screener_models import ScreenerFilterSpec
from oos.schemas import OOSSelectionConfig
from schemas import (
    BacktestingPreset,
    CatalogPreset,
    ManagerPreset,
    VenuePreset,
)
from trading_rule.schemas import TradingRulePreset
from trading_signal.schemas import FactorPreset, SignalMetaPreset


class UniversePreFilterConfig(BaseModel):
    """Configuration for the point-in-time coarse universal pre-filter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    spec_json_path: Path | None = None
    spec: ScreenerFilterSpec = Field(default_factory=ScreenerFilterSpec)
    screener: str | None = None
    screener_params: dict[str, Any] = Field(default_factory=dict)
    lookback: TrailingLookbackConfig = Field(
        default_factory=lambda: TrailingLookbackConfig(value=20, unit="trading_days")
    )
    summary_dir: Path | None = None
    on_missing_summary: MissingSummaryPolicy = "raise"

    @model_validator(mode="after")
    def _sync_screener_fields(self) -> UniversePreFilterConfig:
        effective_name = (
            self.screener if self.screener is not None else self.spec.screener_name
        )
        effective_params = {**self.spec.screener_params, **self.screener_params}
        if (
            self.screener != effective_name
            or self.screener_params != effective_params
            or self.spec.screener_name != effective_name
            or self.spec.screener_params != effective_params
        ):
            synced_spec = self.spec.model_copy(
                update={
                    "screener_name": effective_name,
                    "screener_params": effective_params,
                }
            )
            object.__setattr__(self, "screener", effective_name)
            object.__setattr__(self, "screener_params", effective_params)
            object.__setattr__(self, "spec", synced_spec)
        return self


class UniversePreset(BaseModel):
    """Container on ``Preset`` for universe pre-filtering configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prefilter: UniversePreFilterConfig | None = None


class Preset(BaseModel):
    actor_name: str = "consolidation_and_breakout"
    strategy_name: str = "consolidation_and_breakout"
    indicator_field_presets: list[IndicatorFieldPreset]
    indicator_meta_presets: list[IndicatorMetaPreset]
    trading_signal_factor_presets: list[FactorPreset]
    trading_signal_meta_presets: list[SignalMetaPreset]
    candidate_ranking_preset: RankingPreset
    venue_preset: VenuePreset
    trading_rule_preset: TradingRulePreset
    catalog_preset: CatalogPreset
    manager_preset: ManagerPreset
    backtesting_preset: BacktestingPreset = Field(default_factory=BacktestingPreset)
    oos_selection: OOSSelectionConfig = Field(default_factory=OOSSelectionConfig)
    universe: UniversePreset | None = None
