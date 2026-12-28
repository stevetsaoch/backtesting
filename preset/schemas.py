from pydantic import BaseModel, Field

from candidate.schemas import RankingPreset
from indicator.schemas import IndicatorFieldPreset, IndicatorMetaPreset
from oos.schemas import OOSSelectionConfig
from schemas import (
    BacktestingPreset,
    CatalogPreset,
    ManagerPreset,
    VenuePreset,
)
from trading_rule.schemas import TradingRulePreset
from trading_signal.schemas import FactorPreset, SignalMetaPreset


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
