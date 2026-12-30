from __future__ import annotations

import datetime
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pandas as pd
from nautilus_trader.model.enums import BarAggregation

from candidate.schemas import (
    AggregationMethod,
    FactorRankingPreset,
    PercentileRankingPreset,
    RankingPreset,
    TieBreakingMethod,
    ZScoreRankingPreset,
)
from indicator.schemas import IndicatorFieldPreset, IndicatorMetaPreset
from market_data.provider import (
    CatalogBarLoader,
    PostgresUniverseProvider,
    StaticUniverseProvider,
    TradingCalendarService,
    et_datetime_to_naive_utc,
)
from market_data.schemas import MarketCalendarFields, NautilusBarIndexRecord
from market_data.transformer.transformer import (
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
)
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from mission.store import InMemoryMissionStore
from preset.schemas import Preset
from schemas import (
    BacktestingPreset,
    BarPreset,
    CatalogPreset,
    ManagerPreset,
    SweepConfig,
    VenuePreset,
    WarmupDataDatetimeDeltaPreset,
    build_bar_type_str,
)
from trading_rule.schemas import TradingRulePreset
from trading_signal.schemas import FactorPreset, SignalMetaPreset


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

    def get_range(
        self, start_date: datetime.date, end_date: datetime.date
    ) -> list[MarketCalendarFields]:
        return [r for r in self._rows if start_date <= r.date <= end_date]


def make_test_preset(
    catalog_path: Path, *, with_sweep: bool = False
) -> Preset:
    fields = [
        IndicatorFieldPreset(
            name="intraday_high",
            field_name="intraday_high",
            field_type="float",
            bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
            operator="lte" if with_sweep else None,
            threshold=0.01 if with_sweep else None,
            sweep=(
                SweepConfig(field_name="threshold", values=[0.01, 0.02])
                if with_sweep
                else None
            ),
        )
    ]
    return Preset(
        indicator_field_presets=fields,
        indicator_meta_presets=[
            IndicatorMetaPreset(
                name="ind_meta",
                indicator_name="intraday_short_period",
                field_configs=["intraday_high"],
            )
        ],
        trading_signal_factor_presets=[
            FactorPreset(
                name="clv",
                operator="gt",
                threshold=0.5,
                bar_spec_requirement=f"1-{BarAggregation.MINUTE}",
                ascending=True,
                bar_buffer_size=1,
                ranking_config=FactorRankingPreset(
                    percentile=PercentileRankingPreset(
                        tie_breaking_method=TieBreakingMethod.MINIMUM, ascending=True
                    ),
                    zscore=ZScoreRankingPreset(ascending=True),
                ),
                sweep=None,
            )
        ],
        trading_signal_meta_presets=[
            SignalMetaPreset(
                name="entry_sig",
                factor_configs=["clv"],
                internal_aggregation_method=AggregationMethod.MINIMUM,
                is_entry_signal=True,
                is_exit_signal=False,
            )
        ],
        candidate_ranking_preset=RankingPreset(
            ranking_method="percentile",
            signal_aggregation_method=AggregationMethod.MINIMUM,
        ),
        venue_preset=VenuePreset(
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
        trading_rule_preset=TradingRulePreset(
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
        catalog_preset=CatalogPreset(
            warmup_data_delta_preset=WarmupDataDatetimeDeltaPreset(
                unit="day", value=-1
            ),
            catalog_path=str(catalog_path),
            bar_presets=[
                BarPreset(
                    external_bar_unit="minute",
                    external_bar_size=1,
                    l1_type="trade",
                    external=True,
                    is_warmup_data=False,
                )
            ],
        ),
        manager_preset=ManagerPreset(
            trading_rule_manager="orb_trading_rule_manager",
            candidate_manager="orb_candidate_manager",
            order_validator="orb_long_order_validator",
            order_composer="orb_order_composer",
            position_evaluator="orb_position_evaluator",
            watchlist_manager="orb_watchlist_manager",
            signal_manager="orb_signal_manager",
        ),
        backtesting_preset=BacktestingPreset(
            snapshot_time=datetime.time(10, 30)
        ),
    )


class TestMissionRefactor(unittest.TestCase):
    def test_mission_manager_store_and_builder_with_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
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

            store = InMemoryMissionStore()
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
                store=store,
                builder=builder,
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

            preset = make_test_preset(cat_path)
            run_id = mm.prepare_run(preset)

            # Both IS and OOS rows are persisted cleanly without stripping OOS rows
            all_missions = store.list_missions(run_id)
            self.assertEqual(len(all_missions), 2)
            self.assertEqual([m.kind for m in all_missions], ["is", "oos"])
            self.assertIsNotNone(all_missions[0].config)
            self.assertIsNone(all_missions[1].config)
            self.assertEqual(
                all_missions[0].data_start_datetime,
                datetime.datetime(2025, 1, 6, 14, 30),
            )
            self.assertEqual(
                all_missions[0].data_end_datetime,
                datetime.datetime(2025, 1, 6, 21, 0),
            )

            # iter_pending_mission_configs yields only IS mission and builds cleanly
            configs = list(mm.iter_pending_mission_configs(run_id))
            self.assertEqual(len(configs), 1)
            cfg = configs[0]
            self.assertEqual(
                cfg.catalog.warmup_data_start_datetime.date(),
                datetime.date(2025, 1, 3),
            )
            self.assertEqual(len(cfg.catalog.instruments or []), 1)
            self.assertEqual(len(cfg.catalog.bars or []), 2)

            # Fee estimation preserves share-based fee between min and max:
            # order_value_maximum = 40_000, target_profit_minimum = 10 -> 4000 shares * 0.005 = 20.0
            # max_fee = 0.01 * 40_000 = 400.0; one_way = 20.0; round_trip = 40.0
            self.assertEqual(
                cfg.trading_rule.risk_rule.cost_estimated_per_trade,
                Decimal("40.0"),
            )

            # Resume returns same active run_id
            resumed_id = mm.prepare_run(preset)
            self.assertEqual(resumed_id, run_id)

            # Mark completed -> no pending missions left & run finalizes to completed
            mm.mark_running(run_id, cfg.mission)
            mm.mark_completed(run_id, cfg.mission)
            self.assertEqual(list(mm.iter_pending_mission_configs(run_id)), [])
            self.assertTrue(mm.finalize_run_if_done(run_id))
            run_record = store.get_run(run_id)
            self.assertIsNotNone(run_record)
            assert run_record is not None
            self.assertEqual(run_record.status, "completed")

            # After completion, prepare_run creates a fresh run
            second_run_id = mm.prepare_run(preset)
            self.assertNotEqual(second_run_id, run_id)

            # new_run=True forces a fresh run even while second_run_id is active
            third_run_id = mm.prepare_run(preset, new_run=True)
            self.assertNotEqual(third_run_id, second_run_id)

            # Explicit run_id resumes target run; unknown run_id or completed run raises ValueError
            self.assertEqual(mm.prepare_run(preset, run_id=second_run_id), second_run_id)
            with self.assertRaises(ValueError):
                mm.prepare_run(preset, run_id=run_id)  # already completed
            with self.assertRaises(ValueError):
                mm.prepare_run(preset, run_id=uuid4())
            with self.assertRaises(ValueError):
                mm.prepare_run(preset, run_id=second_run_id, new_run=True)

            # Stranded 'running' mission is recovered to 'pending' on resume
            m_id = store.list_missions(second_run_id, kind="is")[0].mission_id
            mm.mark_running(second_run_id, m_id)
            self.assertEqual(store.list_pending_missions(second_run_id), [])
            mm.prepare_run(preset, run_id=second_run_id)
            self.assertEqual(len(store.list_pending_missions(second_run_id)), 1)

            # Atomic run creation: failure during symbol lookup leaves no orphaned run
            class _FailingUniverse:
                def get_symbols(
                    self,
                    start_dt: datetime.datetime | datetime.date,
                    end_dt: datetime.datetime | datetime.date,
                ) -> list[str]:
                    raise RuntimeError("db unavailable")

            mm_fail = MissionManager(
                store=store,
                builder=builder,
                preset_name="p_fail",
                window_size=1,
                window_unit="day",
                is_window_size=1,
                oos_window_size=1,
                cycle=1,
                start_date=datetime.date(2025, 1, 6),
                universe_provider=_FailingUniverse(),
                calendar_service=cal_service,
            )
            with self.assertRaises(RuntimeError):
                mm_fail.prepare_run(preset, new_run=True)
            self.assertIsNone(store.get_latest_active_run("p_fail"))

    def test_build_bar_type_str_supports_trade_bid_ask_and_internal(self) -> None:
        self.assertEqual(
            build_bar_type_str(
                symbol="aapl",
                venue="sim",
                external_bar_size=1,
                external_bar_unit="minute",
                l1_type="trade",
                external=True,
            ),
            "AAPL.SIM-1-MINUTE-LAST-EXTERNAL",
        )
        self.assertEqual(
            build_bar_type_str(
                symbol="AAPL",
                venue="SIM",
                external_bar_size=1,
                external_bar_unit="minute",
                l1_type="bid",
                external=True,
            ),
            "AAPL.SIM-1-MINUTE-BID-EXTERNAL",
        )
        self.assertEqual(
            build_bar_type_str(
                symbol="AAPL",
                venue="SIM",
                external_bar_size=1,
                external_bar_unit="minute",
                l1_type="ask",
                external=False,
                internal_bar_size=5,
                internal_bar_unit="minute",
            ),
            "AAPL.SIM-5-MINUTE-ASK-INTERNAL@1-MINUTE-EXTERNAL",
        )
        with self.assertRaises(ValueError):
            build_bar_type_str(
                symbol="AAPL",
                venue="SIM",
                external_bar_size=1,
                external_bar_unit="minute",
                l1_type="trade",
                external=False,
            )

    def test_run_and_mission_audit_timestamps_use_naive_local_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cat_path = Path(tmpdir) / "catalog"
            cat_path.mkdir(parents=True, exist_ok=True)
            store = InMemoryMissionStore()
            builder = MissionConfigBuilder()
            mm = MissionManager(
                store=store,
                builder=builder,
                preset_name="tz_test",
                window_size=1,
                window_unit="day",
                is_window_size=1,
                oos_window_size=1,
                cycle=1,
                start_date=datetime.date(2025, 1, 6),
                universe_provider=StaticUniverseProvider(["AAPL"]),
            )

            before = datetime.datetime.now()
            run_id = mm.prepare_run(make_test_preset(cat_path))
            mission_id = store.list_missions(run_id, kind="is")[0].mission_id
            mm.mark_running(run_id, mission_id)
            mm.mark_completed(run_id, mission_id)
            mm.finalize_run_if_done(run_id)
            after = datetime.datetime.now()

            run_record = store.get_run(run_id)
            self.assertIsNotNone(run_record)
            assert run_record is not None
            mission_record = store.list_missions(run_id, kind="is")[0]
            self.assertIsNotNone(mission_record.started_at)
            self.assertIsNotNone(mission_record.finished_at)
            assert mission_record.started_at is not None
            assert mission_record.finished_at is not None

            for label, ts in (
                ("runs.created_at", run_record.created_at),
                ("runs.updated_at", run_record.updated_at),
                ("missions.started_at", mission_record.started_at),
                ("missions.finished_at", mission_record.finished_at),
            ):
                self.assertIsNone(ts.tzinfo, f"{label} must be naive")
                self.assertGreaterEqual(ts, before, f"{label} should match local wall-clock time")
                self.assertLessEqual(ts, after, f"{label} should match local wall-clock time")

    def test_mission_manager_aligns_is_and_oos_coverage_with_warmup_month(self) -> None:
        class _AssetRepo:
            def get_symbols(self, exchanges=None, status=None, statuses=None, asset_class=None):
                _ = (exchanges, status, statuses, asset_class)
                return ["FULL", "MISSING_PRIOR"]

        class _IndexRepo:
            def __init__(self, recs: dict[tuple[str, str, int, int], NautilusBarIndexRecord]) -> None:
                self._recs = recs

            def get_by_symbols(self, symbols, bar_type_suffix=None):
                _ = bar_type_suffix
                return {k: v for k, v in self._recs.items() if k[0] in set(symbols)}

        # Weekdays across Jan, Feb, Mar 2025
        cal_dates: list[datetime.date] = []
        cur = datetime.date(2025, 1, 2)
        while cur <= datetime.date(2025, 3, 31):
            if cur.weekday() < 5:
                cal_dates.append(cur)
            cur += datetime.timedelta(days=1)
        cal = TradingCalendarService(_FakeCalendarRepo(cal_dates))

        bt_full = "FULL.SIM-1-MINUTE-LAST-EXTERNAL"
        bt_miss = "MISSING_PRIOR.SIM-1-MINUTE-LAST-EXTERNAL"
        recs: dict[tuple[str, str, int, int], NautilusBarIndexRecord] = {}
        # FULL has Jan, Feb, Mar; MISSING_PRIOR has Feb and Mar only (missing Jan warmup for Feb IS window)
        for m in (1, 2, 3):
            recs[("FULL", bt_full, 2025, m)] = NautilusBarIndexRecord(
                symbol="FULL",
                timeframe="1Min",
                venue="SIM",
                bar_type=bt_full,
                year=2025,
                month=m,
                status="transformed",
                source_file_path=f"/tmp/FULL-{m}.parquet",
            )
        for m in (2, 3):
            recs[("MISSING_PRIOR", bt_miss, 2025, m)] = NautilusBarIndexRecord(
                symbol="MISSING_PRIOR",
                timeframe="1Min",
                venue="SIM",
                bar_type=bt_miss,
                year=2025,
                month=m,
                status="transformed",
                source_file_path=f"/tmp/MISS-{m}.parquet",
            )

        provider = PostgresUniverseProvider(
            asset_repo=_AssetRepo(),
            nautilus_index_repo=_IndexRepo(recs),
            venue="SIM",
            require_complete_months=True,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            cat_path = Path(tmpdir) / "catalog"
            cat_path.mkdir(parents=True, exist_ok=True)
            preset = make_test_preset(cat_path)
            preset.catalog_preset.warmup_data_delta_preset = WarmupDataDatetimeDeltaPreset(
                unit="day", value=-5
            )
            store = InMemoryMissionStore()
            mm = MissionManager(
                store=store,
                builder=MissionConfigBuilder(calendar_service=cal),
                preset_name="warmup_align_test",
                window_size=1,
                window_unit="month",
                is_window_size=1,
                oos_window_size=1,
                cycle=1,
                start_date=datetime.date(2025, 2, 4),  # 2nd trading day of Feb; -5d warmup enters Jan
                universe_provider=provider,
                calendar_service=cal,
            )

            run_id = mm.prepare_run(preset)
            is_missions = store.list_missions(run_id, kind="is")
            self.assertEqual(len(is_missions), 1)
            assert is_missions[0].config is not None
            # IS window in Feb requires Jan warmup -> MISSING_PRIOR excluded!
            self.assertEqual(is_missions[0].config.catalog_preset.symbols, ["FULL"])

            # OOS window in Mar requires Feb warmup -> BOTH FULL and MISSING_PRIOR have Feb + Mar!
            oos_missions = mm.materialize_oos_missions(run_id, "1", [1])
            self.assertEqual(len(oos_missions), 1)
            assert oos_missions[0].config is not None
            self.assertEqual(
                oos_missions[0].config.catalog_preset.symbols,
                ["FULL", "MISSING_PRIOR"],
            )


if __name__ == "__main__":
    unittest.main()
