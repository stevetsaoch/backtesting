from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from nautilus_trader.model.enums import BarAggregation

from candidate.schemas import (
    AggregationMethod,
    FactorRankingPresetOutbound,
    PercentileRankingPresetOutbound,
    RankingPresetOutbound,
    TieBreakingMethod,
    ZScoreRankingPresetOutbound,
)
from indicator.schemas import IndicatorFieldPresetOutbound, IndicatorMetaPresetOutbound
from market_data.provider import (
    CatalogBarLoader,
    StaticUniverseProvider,
    TradingCalendarService,
    et_datetime_to_naive_utc,
)
from market_data.schemas import MarketCalendarFields
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
)
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from preset.repository import PresetRepository
from preset.schemas import PresetOutbound
from schemas import (
    BacktestingPresetOutbound,
    BarPresetOutbound,
    CatalogPresetOutbound,
    ManagerPresetOutbound,
    VenuePresetOutbound,
    WarmupDataDatetimeDeltaPresetOutbound,
)
from trading_rule.schemas import TradingRulePresetOutbound
from trading_signal.schemas import FactorPresetOutbound, SignalMetaPresetOutbound


class _FakeCalendarRepo:
    def __init__(self, dates: list[datetime.date]) -> None:
        self._rows = [
            MarketCalendarFields(
                date=d,
                open=datetime.datetime.combine(d, datetime.time(9, 30)),
                close=datetime.datetime.combine(d, datetime.time(16, 0)),
                open_utc=et_datetime_to_naive_utc(d, datetime.time(9, 30)),
                close_utc=et_datetime_to_naive_utc(d, datetime.time(16, 0)),
                settlement_date=d,
            )
            for d in dates
        ]

    def get_range(self, start_date: datetime.date, end_date: datetime.date):
        return [r for r in self._rows if start_date <= r.date <= end_date]


def _make_preset(catalog_path: Path) -> PresetOutbound:
    fields = [
        IndicatorFieldPresetOutbound(
            name="intraday_high",
            field_name="intraday_high",
            field_type="float",
            bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
            sweep=None,
        )
    ]
    return PresetOutbound(
        indicator_field_presets=fields,
        indicator_meta_presets=[
            IndicatorMetaPresetOutbound(
                name="ind_meta",
                indicator_name="intraday_short_period",
                field_configs=["intraday_high"],
            )
        ],
        trading_signal_factor_presets=[
            FactorPresetOutbound(
                name="clv",
                operator="gt",
                threshold=0.5,
                bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
                ascending=True,
                bar_buffer_size=1,
                ranking_config=FactorRankingPresetOutbound(
                    percentile=PercentileRankingPresetOutbound(
                        tie_breaking_method=TieBreakingMethod.MINIMUM, ascending=True
                    ),
                    zscore=ZScoreRankingPresetOutbound(ascending=True),
                ),
                sweep=None,
            )
        ],
        trading_signal_meta_presets=[
            SignalMetaPresetOutbound(
                name="entry_sig",
                factor_configs=["clv"],
                internal_aggregation_method=AggregationMethod.MINIMUM,
                is_entry_signal=True,
                is_exit_signal=False,
            )
        ],
        candidate_ranking_preset=RankingPresetOutbound(
            ranking_method="percentile",
            signal_aggregation_method=AggregationMethod.MINIMUM,
        ),
        venue_preset=VenuePresetOutbound(
            name="SIM",
            oms_type="NETTING",
            account_type="MARGIN",
            base_currency="USD",
            starting_balances=100_000.0,
            prob_fill_on_limit=0.8,
            prob_slippage=0.25,
            random_seed=42,
            fee_model_path="fee.fee:IbkrTieredFeeModel",
            fee_model_config_path="fee.fee:IbkrTieredFeeConfig",
            base_latency_nanos=0,
        ),
        trading_rule_preset=TradingRulePresetOutbound(
            venue="SIM",
            currency="USD",
            balance="100000",
            fee_per_share="0.005",
            minimum_fee_per_order="1.0",
            maximum_fee_ratio_per_order="0.01",
            open_position_maximum="2",
            trading_bar_type="1-MINUTE-LAST-EXTERNAL",
            stop_price_buffer="0.02",
            order_size_multiplier_ratio="0.5",
            order_size_multiplier_trigger_loss_ratio="0.5",
            tradable_balance_ratio="0.8",
            intraday_risk_ratio="0.02",
            target_profit_minimum="10.0",
            risk_value_ratio_minimum="0.0005",
            cost_ratio_maximum="0.5",
            market_open_at=datetime.time(9, 30),
            market_close_at=datetime.time(16, 0),
            trading_start_at=datetime.time(10, 30),
            forced_close_at=datetime.time(15, 30),
            remaining_trade="2",
            sweep=None,
        ),
        catalog_preset=CatalogPresetOutbound(
            warmup_data_delta_preset=WarmupDataDatetimeDeltaPresetOutbound(
                unit="day", value=-1
            ),
            catalog_path=str(catalog_path),
            bar_presets=[
                BarPresetOutbound(
                    external_bar_unit="minute",
                    external_bar_size=1,
                    l1_type="trade",
                    external=True,
                    is_warmup_data=False,
                )
            ],
        ),
        manager_preset=ManagerPresetOutbound(
            trading_rule_manager="orb_trading_rule_manager",
            candidate_manager="orb_candidate_manager",
            order_validator="orb_long_order_validator",
            order_composer="orb_order_composer",
            position_evaluator="orb_position_evaluator",
            watchlist_manager="orb_watchlist_manager",
            signal_manager="orb_signal_manager",
        ),
        backtesting_preset=BacktestingPresetOutbound(
            snapshot_time=datetime.time(10, 30)
        ),
    )


class TestMissionRefactor(unittest.TestCase):
    def test_mission_manager_and_builder_with_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "record dir"
            cat_path = Path(tmp) / "catalog"
            bar_type, bar_step = build_bar_type("AAPL", "SIM", "1Min")
            instrument = build_equity_instrument("AAPL", "SIM")

            raw_df = pd.DataFrame(
                {
                    "timestamp": pd.to_datetime(
                        ["2025-01-06 14:30:00", "2025-01-06 14:31:00"]
                    ),
                    "open": [100.0, 100.5],
                    "high": [100.6, 101.0],
                    "low": [99.9, 100.4],
                    "close": [100.5, 100.9],
                    "volume": [1000.0, 1200.0],
                }
            )
            CatalogDataTransformer(cat_path).transform_and_audit_month(
                raw_df,
                year=2025,
                month=1,
                bar_type=bar_type,
                instrument=instrument,
                bar_step=bar_step,
            )

            preset = _make_preset(cat_path)
            PresetRepository(root_dir=root, preset_pairs={"p1": preset}).save_presets()

            cal_service = TradingCalendarService(
                _FakeCalendarRepo(
                    [
                        datetime.date(2025, 1, 3),  # Friday prior trading day
                        datetime.date(2025, 1, 6),  # Monday
                    ]
                )
            )
            loader = CatalogBarLoader(cat_path)
            builder = MissionConfigBuilder(
                catalog_loader=loader,
                calendar_service=cal_service,
            )
            mm = MissionManager(
                builder=builder,
                record_root_dir=root,
                preset_name="p1",
                window_size=1,
                window_unit="day",
                is_window_size=1,
                oos_window_size=1,
                cycle=1,
                start_date=datetime.date(2025, 1, 6),
                universe_provider=StaticUniverseProvider(["AAPL"]),
                calendar_service=cal_service,
            )
            mm.build_missions()

            mission_dir = root / "p1"
            df = pd.read_parquet(mission_dir / mm.MISSIONS_PARQUET)
            is_row = df[df["oos"] == False].iloc[0]  # noqa: E712
            self.assertEqual(
                pd.Timestamp(is_row["data_start_datetime"]).to_pydatetime(),
                datetime.datetime(2025, 1, 6, 14, 30),
            )
            self.assertEqual(
                pd.Timestamp(is_row["data_end_datetime"]).to_pydatetime(),
                datetime.datetime(2025, 1, 6, 21, 0),
            )

            # Materialize only IS mission row (avoid OOS row which has null preset fields)
            is_only_df = df[df["oos"] == False]  # noqa: E712
            is_only_df.to_parquet(mission_dir / mm.MISSIONS_PARQUET, index=False)

            configs = list(mm.get_mission_configs(mission_dir))
            self.assertEqual(len(configs), 1)
            cfg = configs[0]
            # Trading-day warmup skips weekend (2025-01-06 -> 2025-01-03)
            self.assertEqual(
                cfg.catalog.warmup_data_start_datetime.date(),
                datetime.date(2025, 1, 3),
            )
            self.assertEqual(len(cfg.catalog.instruments or []), 1)
            self.assertEqual(len(cfg.catalog.bars or []), 2)

            # Verify status update works with space in path
            mm.update_mission_status(mission_dir, cfg.mission)
            updated = pd.read_parquet(mission_dir / mm.MISSIONS_PARQUET)
            self.assertTrue(bool(updated.iloc[0]["is_finished"]))


if __name__ == "__main__":
    unittest.main()
