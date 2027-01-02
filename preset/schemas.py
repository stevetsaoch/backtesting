from __future__ import annotations

import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from candidate.schemas import RankingPreset
from candidate.scoring import MultiFactorScoringSpec
from indicator.contract import SearchSpaceSpec
from indicator.runtime import IndicatorBinding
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
from trading_signal.contract import SignalBindingSpec
from trading_signal.schemas import FactorPreset, SignalMetaPreset
from watchlist.schemas import WatchlistSpec

RunMode = Literal["quick", "full", "optimize"]
IndicatorBindingSpec = IndicatorBinding


def _coerce_decimal(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid Decimal value.")
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid Decimal value {value!r}.") from exc
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid Decimal string {value!r}.") from exc
    return value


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


# --- V2 Self-Contained PresetSpec Schemas ---


class UniverseSpec(BaseModel):
    """Universe selection and optional coarse pre-filter configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbols: tuple[str, ...] = ()
    exchanges: tuple[str, ...] = ()
    prefilter: UniversePreFilterConfig | None = None


class FeedSubscriptionSpec(BaseModel):
    """Market data subscription specification for a v2 preset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["bar", "quote_tick", "trade_tick"] = "bar"
    timeframe: str | None = "1-MINUTE"
    price_type: str = "LAST"
    external: bool = True
    warmup_days: int = Field(default=5, ge=0)


class SizingAndRiskSpec(BaseModel):
    """Native-Decimal position sizing, fees, and session risk rules."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    starting_balance: Decimal = Field(default=Decimal("100000"), gt=0)
    currency: str = "USD"
    venue: str = "SIM"
    fee_per_share: Decimal = Field(default=Decimal("0.005"), ge=0)
    minimum_fee_per_order: Decimal = Field(default=Decimal("1.0"), ge=0)
    maximum_fee_ratio_per_order: Decimal = Field(default=Decimal("0.01"), ge=0)
    open_position_maximum: int = Field(default=2, ge=1)
    max_trades_per_session: int = Field(default=2, ge=1)
    stop_price_buffer: Decimal = Field(default=Decimal("0.02"), ge=0)
    tradable_balance_ratio: Decimal = Field(default=Decimal("0.8"), gt=0, le=1)
    intraday_risk_ratio: Decimal = Field(default=Decimal("0.02"), gt=0, le=1)
    order_size_multiplier_ratio: Decimal = Field(default=Decimal("0.5"), gt=0, le=1)
    order_size_multiplier_trigger_loss_ratio: Decimal = Field(
        default=Decimal("0.5"), gt=0, le=1
    )
    target_profit_minimum: Decimal = Field(default=Decimal("10.0"), ge=0)
    risk_value_ratio_minimum: Decimal = Field(default=Decimal("0.0005"), ge=0)
    cost_ratio_maximum: Decimal = Field(default=Decimal("0.5"), gt=0)
    market_open_at: datetime.time = datetime.time(9, 30, 0)
    market_close_at: datetime.time = datetime.time(16, 0, 0)
    trading_start_at: datetime.time = datetime.time(9, 30, 0)
    forced_close_at: datetime.time = datetime.time(15, 55, 0)

    @field_validator(
        "starting_balance",
        "fee_per_share",
        "minimum_fee_per_order",
        "maximum_fee_ratio_per_order",
        "stop_price_buffer",
        "tradable_balance_ratio",
        "intraday_risk_ratio",
        "order_size_multiplier_ratio",
        "order_size_multiplier_trigger_loss_ratio",
        "target_profit_minimum",
        "risk_value_ratio_minimum",
        "cost_ratio_maximum",
        mode="before",
    )
    @classmethod
    def _coerce_numeric_to_decimal(cls, value: object) -> object:
        return _coerce_decimal(value)


class QuickTestSpec(BaseModel):
    """Explicit bounds for ``mode='quick'`` smoke runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_symbols: int = Field(default=5, ge=1)
    max_days: int = Field(default=10, ge=1)


class WalkForwardSpec(BaseModel):
    """Walk-forward geometry and explicit quick-test configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    train_days: int = Field(default=60, ge=1)
    test_days: int = Field(default=20, ge=1)
    step_days: int = Field(default=20, ge=1)
    start_date: datetime.date | None = None
    end_date: datetime.date | None = None
    quick_test: QuickTestSpec = Field(default_factory=QuickTestSpec)


class OptimizationSpec(BaseModel):
    """Configuration for Modes 1–3 optimization engine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = False
    sampler: Literal["optuna_tpe", "random", "grid"] = "optuna_tpe"
    n_trials: int = Field(default=50, ge=1)
    seed: int = 42
    use_vectorized_prescreen: bool = False
    prescreen_top_m: int = Field(default=20, ge=1)
    objective_metric: Literal[
        "plateau_risk", "sharpe", "dsr", "calmar", "composite"
    ] = "plateau_risk"
    parameter_overrides: dict[str, SearchSpaceSpec] = Field(default_factory=dict)


class PresetSpec(BaseModel):
    """Self-contained frozen v2 TOML preset specification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[2] = 2
    name: str = Field(min_length=1)
    description: str = ""
    market_timezone: str = "America/New_York"
    universe: UniverseSpec = Field(default_factory=UniverseSpec)
    catalog_feeds: tuple[FeedSubscriptionSpec, ...] = Field(
        default_factory=lambda: (FeedSubscriptionSpec(),)
    )
    indicators: tuple[IndicatorBindingSpec, ...] = ()
    watchlist: WatchlistSpec
    signals: tuple[SignalBindingSpec, ...] = ()
    scoring: MultiFactorScoringSpec = Field(default_factory=MultiFactorScoringSpec)
    sizing_and_risk: SizingAndRiskSpec = Field(default_factory=SizingAndRiskSpec)
    walk_forward: WalkForwardSpec = Field(default_factory=WalkForwardSpec)
    oos_selection: OOSSelectionConfig = Field(default_factory=OOSSelectionConfig)
    optimization: OptimizationSpec = Field(default_factory=OptimizationSpec)

    @field_validator("market_timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid market_timezone {value!r}.") from exc
        return value

    @model_validator(mode="after")
    def _validate_bindings(self) -> PresetSpec:
        ind_ids = [b.id for b in self.indicators]
        if len(ind_ids) != len(set(ind_ids)):
            raise ValueError(f"Duplicate indicator alias IDs found: {ind_ids}.")

        sig_ids = [s.id for s in self.signals]
        if len(sig_ids) != len(set(sig_ids)):
            raise ValueError(f"Duplicate signal alias IDs found: {sig_ids}.")

        if not self.signals:
            raise ValueError("PresetSpec requires at least one signal binding.")
        return self


__all__ = [
    "FeedSubscriptionSpec",
    "IndicatorBindingSpec",
    "OptimizationSpec",
    "Preset",
    "PresetSpec",
    "QuickTestSpec",
    "RunMode",
    "SizingAndRiskSpec",
    "UniversePreFilterConfig",
    "UniversePreset",
    "UniverseSpec",
    "WalkForwardSpec",
]
