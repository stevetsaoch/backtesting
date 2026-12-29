from __future__ import annotations

import datetime
from decimal import Decimal

from nautilus_trader.backtest.models import FillModel, LatencyModel
from nautilus_trader.model import BarType, Currency, InstrumentId, Money, Venue
from nautilus_trader.model.enums import AccountType, OmsType

from candidate.schemas import (
    PercentileRankingConfig,
    RankingConfig,
    RankingPreset,
    ZScoreRankingConfig,
)
from indicator.schemas import (
    IndicatorFieldConfig,
    IndicatorFieldPreset,
    IndicatorMeta,
    IndicatorMetaPreset,
)
from market_data.provider.calendar import TradingCalendarService
from market_data.provider.catalog_loader import CatalogBarLoader
from mission.schemas import MissionInbound, MissionOutbound
from schemas import (
    BacktestingConfig,
    BacktestingPreset,
    BarPreset,
    CatalogConfig,
    CatalogPreset,
    ManagerConfig,
    ManagerPreset,
    Operator,
    VenueConfig,
    VenuePreset,
    build_bar_type_str,
)
from trading_rule.manager import compute_estimated_trade_cost
from trading_rule.schemas import (
    FeeModelInfo,
    OrderRule,
    PortfolioInfo,
    PositionRule,
    RiskRule,
    SessionRule,
    TradingRule,
    TradingRulePreset,
)
from trading_signal.schemas import (
    AggregationMethod,
    FactorConfig,
    FactorPreset,
    FactorRankingConfigs,
    SignalMeta,
    SignalMetaPreset,
)
from fee.fee import IbkrTieredFeeConfig, IbkrTieredFeeModel

FEE_MODEL_REGISTRY: dict[str, type[IbkrTieredFeeModel]] = {
    "fee.fee:IbkrTieredFeeModel": IbkrTieredFeeModel,
    "ibkr_tiered": IbkrTieredFeeModel,
}

FEE_CONFIG_REGISTRY: dict[str, type[IbkrTieredFeeConfig]] = {
    "fee.fee:IbkrTieredFeeConfig": IbkrTieredFeeConfig,
    "ibkr_tiered": IbkrTieredFeeConfig,
}


class MissionConfigBuilder:
    """Stateless builder transforming ``MissionInbound`` into ``MissionOutbound``."""

    def __init__(
        self,
        *,
        catalog_loader: CatalogBarLoader | None = None,
        calendar_service: TradingCalendarService | None = None,
    ) -> None:
        self._catalog_loader = catalog_loader
        self._calendar_service = calendar_service

    def build(
        self,
        mission_inbound: MissionInbound,
        *,
        symbol_size: int | None = None,
    ) -> MissionOutbound:
        indicator_fields = [
            self._build_indicator_fields(preset)
            for preset in mission_inbound.indicator_field_presets
        ]
        indicator_metas = [
            self._build_indicator_meta(preset, indicator_fields)
            for preset in mission_inbound.indicator_meta_presets
        ]
        trading_signal_factors = [
            self._build_trading_signal_factor(preset)
            for preset in mission_inbound.trading_signal_factor_presets
        ]
        trading_signal_metas = [
            self._build_trading_signal_meta(preset, trading_signal_factors)
            for preset in mission_inbound.trading_signal_meta_presets
        ]
        trading_rule = self._build_trading_rule(mission_inbound.trading_rule_preset)
        candidate_ranking_config = self._build_candidate_ranking_config(
            mission_inbound.candidate_ranking_preset
        )
        managers = self._build_manager_config(mission_inbound.manager_preset)
        venue = self._build_venue_config(mission_inbound.venue_preset)
        catalog = self._build_catalog_config(
            mission_inbound.catalog_preset,
            venue_str=str(venue.venue),
            data_start_datetime=mission_inbound.data_start_datetime,
            data_end_datetime=mission_inbound.data_end_datetime,
            symbol_size=symbol_size,
        )
        backtesting_config = self._build_backtesting_config(
            mission_inbound.backtesting_preset
        )
        return MissionOutbound(
            name=mission_inbound.name,
            mission=mission_inbound.mission,
            preset_index=mission_inbound.preset_index,
            oos=mission_inbound.oos,
            cycle=mission_inbound.cycle,
            is_finished=mission_inbound.is_finished,
            actor_name=mission_inbound.actor_name,
            strategy_name=mission_inbound.strategy_name,
            indicator_fields=indicator_fields,
            indicator_metas=indicator_metas,
            trading_signal_factors=trading_signal_factors,
            trading_signal_metas=trading_signal_metas,
            trading_rule=trading_rule,
            candidate_ranking_config=candidate_ranking_config,
            managers=managers,
            venue=venue,
            catalog=catalog,
            backtesting_config=backtesting_config,
        )

    def mission_build(self, mission_inbound: MissionInbound) -> MissionOutbound:
        return self.build(mission_inbound)

    def debug_build(
        self, mission_inbound: MissionInbound, symbol_size: int
    ) -> MissionOutbound:
        return self.build(mission_inbound, symbol_size=symbol_size)

    def _build_indicator_fields(
        self, preset: IndicatorFieldPreset
    ) -> IndicatorFieldConfig:
        return IndicatorFieldConfig(
            name=preset.name,
            field_name=preset.field_name,
            field_type=preset.field_type,
            depends_on=(
                tuple(preset.depends_on) if preset.depends_on is not None else tuple()
            ),
            bar_spec_requirement=preset.bar_spec_requirement,
            params=preset.params,
            operator=(
                Operator(preset.operator) if preset.operator is not None else None
            ),
            threshold=preset.threshold,
            bar_buffer_size=preset.bar_buffer_size,
        )

    def _build_indicator_meta(
        self,
        preset: IndicatorMetaPreset,
        indicator_fields: list[IndicatorFieldConfig],
    ) -> IndicatorMeta:
        return IndicatorMeta(
            name=preset.name,
            indicator_name=preset.indicator_name,
            field_configs=[
                f for f in indicator_fields if f.name in preset.field_configs
            ],
        )

    def _build_trading_signal_factor(self, preset: FactorPreset) -> FactorConfig:
        ranking_preset = preset.ranking_config
        ranking_config = FactorRankingConfigs(
            percentile=PercentileRankingConfig(
                **ranking_preset.percentile.model_dump()
            ),
            zscore=ZScoreRankingConfig(**ranking_preset.zscore.model_dump()),
        )
        return FactorConfig(
            name=preset.name,
            operator=Operator(preset.operator),
            threshold=preset.threshold,
            bar_spec_requirement=preset.bar_spec_requirement,
            ascending=preset.ascending,
            ranking_config=ranking_config,
            bar_buffer_size=preset.bar_buffer_size,
        )

    def _build_trading_signal_meta(
        self,
        preset: SignalMetaPreset,
        trading_signal_factors: list[FactorConfig],
    ) -> SignalMeta:
        return SignalMeta(
            name=preset.name,
            factor_configs=[
                fc for fc in trading_signal_factors if fc.name in preset.factor_configs
            ],
            internal_aggregation_method=AggregationMethod(
                preset.internal_aggregation_method
            ),
            is_entry_signal=preset.is_entry_signal,
            is_exit_signal=preset.is_exit_signal,
        )

    def _build_candidate_ranking_config(
        self, preset: RankingPreset
    ) -> RankingConfig:
        return RankingConfig(
            ranking_method=preset.ranking_method,
            signal_aggregation_method=AggregationMethod(
                preset.signal_aggregation_method
            ),
        )

    def _build_trading_rule(self, preset: TradingRulePreset) -> TradingRule:
        sei = SessionRule(
            market_open_at=preset.market_open_at,
            market_close_at=preset.market_close_at,
            trading_start_at=preset.trading_start_at,
            forced_close_at=preset.forced_close_at,
            daily_reset_at=preset.daily_reset_at,
        )
        fee = FeeModelInfo(
            fee_per_share=Decimal(preset.fee_per_share),
            minimum_fee_per_order=Decimal(preset.minimum_fee_per_order),
            maximum_fee_ratio_per_order=Decimal(preset.maximum_fee_ratio_per_order),
        )
        open_position_maximum = Decimal(preset.open_position_maximum)
        if open_position_maximum <= Decimal("0"):
            raise ValueError(
                f"open_position_maximum must be > 0, got {open_position_maximum}"
            )
        posir = PositionRule(open_position_maximum=open_position_maximum)
        pfi = PortfolioInfo(
            venue=Venue(preset.venue),
            currency=Currency.from_str(preset.currency),
            balance=Decimal(preset.balance),
        )

        tradable_balance_ratio = Decimal(preset.tradable_balance_ratio)
        tradable_balance = pfi.balance * tradable_balance_ratio
        intraday_risk_ratio = Decimal(preset.intraday_risk_ratio)
        intraday_loss_maximum = pfi.balance * intraday_risk_ratio

        order_value_maximum = tradable_balance / posir.open_position_maximum
        order_size_multiplier_trigger_minimum = intraday_loss_maximum * Decimal(
            preset.order_size_multiplier_trigger_loss_ratio
        )
        odr = OrderRule(
            trading_bar_type=preset.trading_bar_type,
            stop_price_buffer=Decimal(preset.stop_price_buffer),
            order_size_multiplier_ratio=Decimal(preset.order_size_multiplier_ratio),
            order_size_multiplier_trigger_loss_ratio=Decimal(
                preset.order_size_multiplier_trigger_loss_ratio
            ),
            order_value_maximum=order_value_maximum,
            order_size_multiplier_trigger_minimum=order_size_multiplier_trigger_minimum,
        )

        target_profit_minimum = Decimal(preset.target_profit_minimum)
        if target_profit_minimum <= Decimal("0"):
            raise ValueError(
                f"target_profit_minimum must be > 0, got {target_profit_minimum}"
            )
        cost_ratio_maximum = Decimal(preset.cost_ratio_maximum)
        if cost_ratio_maximum <= Decimal("0"):
            raise ValueError(
                f"cost_ratio_maximum must be > 0, got {cost_ratio_maximum}"
            )

        cost_estimated_per_trade = compute_estimated_trade_cost(
            order_value_maximum=order_value_maximum,
            target_profit_minimum=target_profit_minimum,
            fee_per_share=fee.fee_per_share,
            minimum_fee_per_order=fee.minimum_fee_per_order,
            maximum_fee_ratio_per_order=fee.maximum_fee_ratio_per_order,
        )
        cost_efficiency_value_minimum = cost_estimated_per_trade / cost_ratio_maximum
        risk_value_ratio_minimum = Decimal(preset.risk_value_ratio_minimum)
        risk_value_minimum = pfi.balance * risk_value_ratio_minimum

        riskr = RiskRule(
            tradable_balance_ratio=tradable_balance_ratio,
            tradable_balance=tradable_balance,
            intraday_risk_ratio=intraday_risk_ratio,
            intraday_loss_maximum=intraday_loss_maximum,
            target_profit_minimum=target_profit_minimum,
            cost_estimated_per_trade=cost_estimated_per_trade,
            cost_ratio_maximum=cost_ratio_maximum,
            cost_efficiency_value_minimum=cost_efficiency_value_minimum,
            risk_value_ratio_minimum=risk_value_ratio_minimum,
            risk_value_minimum=risk_value_minimum,
            remaining_trade=Decimal(preset.remaining_trade),
        )
        return TradingRule(
            portfolio_info=pfi,
            fee_model_info=fee,
            order_rule=odr,
            position_rule=posir,
            risk_rule=riskr,
            session_rule=sei,
        )

    def _build_manager_config(self, preset: ManagerPreset) -> ManagerConfig:
        return ManagerConfig.model_validate(preset.model_dump())

    def _build_venue_config(self, preset: VenuePreset) -> VenueConfig:
        fee_model_cls = FEE_MODEL_REGISTRY.get(preset.fee_model_path)
        if fee_model_cls is None:
            raise ValueError(
                f"Unknown fee_model_path {preset.fee_model_path!r}; "
                f"allowed: {sorted(FEE_MODEL_REGISTRY)}"
            )
        fee_config_cls = FEE_CONFIG_REGISTRY.get(preset.fee_model_config_path)
        if fee_config_cls is None:
            raise ValueError(
                f"Unknown fee_model_config_path {preset.fee_model_config_path!r}; "
                f"allowed: {sorted(FEE_CONFIG_REGISTRY)}"
            )
        fee_model = fee_model_cls(config=fee_config_cls())

        fill_model = FillModel(
            prob_fill_on_limit=preset.prob_fill_on_limit,
            prob_slippage=preset.prob_slippage,
            random_seed=preset.random_seed,
        )
        latency_model = (
            LatencyModel(base_latency_nanos=preset.base_latency_nanos)
            if preset.base_latency_nanos is not None
            else None
        )

        return VenueConfig(
            venue=Venue(preset.name),
            oms_type=OmsType[preset.oms_type],
            account_type=AccountType[preset.account_type],
            base_currency=Currency.from_str(preset.base_currency),
            starting_balances=[
                Money(preset.starting_balances, Currency.from_str(preset.base_currency))
            ],
            fill_model=fill_model,
            fee_model=fee_model,
            latency_model=latency_model,
        )

    def _resolve_warmup_start_datetime(
        self,
        data_start_datetime: datetime.datetime,
        preset: CatalogPreset,
    ) -> datetime.datetime:
        delta_preset = preset.warmup_data_delta_preset
        if delta_preset.unit == "day":
            if self._calendar_service is not None:
                shifted_date = self._calendar_service.shift_trading_days(
                    data_start_datetime.date(), delta_preset.value
                )
                return datetime.datetime.combine(
                    shifted_date, data_start_datetime.time()
                )
            return data_start_datetime + datetime.timedelta(days=delta_preset.value)
        if delta_preset.unit == "minute":
            return data_start_datetime + datetime.timedelta(minutes=delta_preset.value)
        if delta_preset.unit == "second":
            return data_start_datetime + datetime.timedelta(seconds=delta_preset.value)
        raise ValueError(f"Unsupported warmup delta unit: {delta_preset.unit!r}")

    def _build_catalog_config(
        self,
        preset: CatalogPreset,
        *,
        venue_str: str,
        data_start_datetime: datetime.datetime,
        data_end_datetime: datetime.datetime,
        symbol_size: int | None = None,
    ) -> CatalogConfig:
        loader = (
            self._catalog_loader
            if self._catalog_loader is not None
            else CatalogBarLoader(catalog_path=preset.catalog_path)
        )
        symbols = (
            preset.symbols[:symbol_size] if symbol_size is not None else preset.symbols
        )
        instrument_ids = [f"{symbol}.{venue_str}" for symbol in symbols]
        bar_types = {
            InstrumentId.from_str(f"{symbol}.{venue_str}"): [
                BarType.from_str(
                    self._to_bar_type_string(
                        bar_preset=bp, symbol=symbol, venue=venue_str
                    )
                )
                for bp in preset.bar_presets
            ]
            for symbol in symbols
        }
        warmup_data_start_datetime = self._resolve_warmup_start_datetime(
            data_start_datetime, preset
        )
        load_start_datetime = min(warmup_data_start_datetime, data_start_datetime)
        load_result = loader.load(
            instrument_ids=instrument_ids,
            bar_types_by_instrument=bar_types,
            start=load_start_datetime,
            end=data_end_datetime,
        )

        return CatalogConfig(
            data_start_datetime=data_start_datetime,
            data_end_datetime=data_end_datetime,
            warmup_data_start_datetime=warmup_data_start_datetime,
            catalog=load_result.catalog,
            instrument_ids=instrument_ids,
            instruments=load_result.instruments,
            bar_types=bar_types,
            bars=load_result.bars,
        )

    def _build_backtesting_config(
        self, preset: BacktestingPreset
    ) -> BacktestingConfig:
        return BacktestingConfig.model_validate(preset.model_dump())

    @staticmethod
    def _to_bar_type_string(
        bar_preset: BarPreset, symbol: str, venue: str
    ) -> str:
        return build_bar_type_str(
            symbol=symbol,
            venue=venue,
            external_bar_size=bar_preset.external_bar_size,
            external_bar_unit=bar_preset.external_bar_unit,
            l1_type=bar_preset.l1_type,
            external=bar_preset.external,
            internal_bar_size=bar_preset.internal_bar_size,
            internal_bar_unit=bar_preset.internal_bar_unit,
        )
