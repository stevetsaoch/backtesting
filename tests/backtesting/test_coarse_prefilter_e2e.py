"""End-to-end and integration tests for Phases 7-9: preset/CLI config, auditability, GUI parity, and IS/OOS flow."""

from __future__ import annotations

import datetime
import json
import tempfile
import unittest
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

from event.schemas import EventEnvelope, EventType, MissionEndedPayload, MissionStartedPayload
from event.store import InMemoryEventStore
from gui.settings import load_settings
from gui.summary.page_state import (
    SummaryPageState,
    build_screener_table_columns,
)
from main import build_parser, resolve_effective_prefilter_config
from market_data.provider import (
    CatalogBarLoader,
    CoarsePreFilterUniverseProvider,
    PostgresUniverseProvider,
    StaticUniverseProvider,
    TradingCalendarService,
    TrailingLookbackConfig,
    et_datetime_to_naive_utc,
)
from market_data.schemas import MarketCalendarFields, NautilusBarIndexRecord
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA
from market_data.summary.screener import (
    clear_summary_caches,
    export_screener_spec_json,
)
from market_data.summary.screener_models import (
    FilterRule,
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    ScreenerResult,
    ScreenerSymbolRow,
)
from market_data.summary.screeners.protocol import (
    ScreenerContext,
    ScreenerMetricFormatKind,
)
from market_data.summary.screeners.registry import (
    register_metric,
    register_screener,
    reset_screener_plugin_registry,
)
from mission.builder import MissionConfigBuilder
from mission.manager import MissionManager
from mission.schemas import PreFilterAuditReport, RunParams
from mission.store import InMemoryMissionStore
from oos.orchestrator import OOSOrchestrator
from oos.schemas import OOSSelectionConfig
from preset.expander import expand_preset
from preset.loader import load_preset
from preset.schemas import UniversePreFilterConfig, UniversePreset
from schemas import WarmupDataDatetimeDeltaPreset
from tests.backtesting.test_mission_refactor import make_test_preset


class _FakeCalendarRepo:
    def __init__(self, start: datetime.date, end: datetime.date) -> None:
        self._rows: list[MarketCalendarFields] = []
        cur = start
        while cur <= end:
            if cur.weekday() < 5:
                self._rows.append(
                    MarketCalendarFields(
                        date=cur,
                        open=datetime.datetime.combine(cur, datetime.time(9, 30)),
                        close=datetime.datetime.combine(cur, datetime.time(16, 0)),
                        open_utc=et_datetime_to_naive_utc(cur, datetime.time(9, 30)),
                        close_utc=et_datetime_to_naive_utc(cur, datetime.time(16, 0)),
                        settlement_date=cur,
                    )
                )
            cur += datetime.timedelta(days=1)

    def get_range(
        self, start_date: datetime.date, end_date: datetime.date
    ) -> list[MarketCalendarFields]:
        return [r for r in self._rows if start_date <= r.date <= end_date]


class _FakeAssetRepo:
    def __init__(self, symbols: list[str]) -> None:
        self._symbols = symbols

    def get_symbols(self, exchanges=None, status=None, statuses=None, asset_class=None):
        _ = (exchanges, status, statuses, asset_class)
        return list(self._symbols)


class _FakeNautilusIndexRepo:
    def __init__(
        self, records: dict[tuple[str, str, int, int], NautilusBarIndexRecord]
    ) -> None:
        self._records = records

    def get_by_symbols(self, symbols, bar_type_suffix=None):
        _ = bar_type_suffix
        sym_set = set(symbols)
        return {k: v for k, v in self._records.items() if k[0] in sym_set}


class _RecordingCatalogLoader(CatalogBarLoader):
    """Records every symbol passed to ``load()`` without requiring Nautilus catalog files."""

    def __init__(self, catalog_path: Path, nautilus_index_repo: _FakeNautilusIndexRepo) -> None:
        super().__init__(
            catalog_path=catalog_path,
            nautilus_index_repo=nautilus_index_repo,
            strict_coverage=True,
        )
        self.loaded_instruments: list[list[str]] = []

    def load(
        self,
        *,
        instrument_ids: Sequence[str],
        bar_types_by_instrument: dict[Any, list[Any]],
        start: datetime.datetime,
        end: datetime.datetime,
    ):
        self.loaded_instruments.append(list(instrument_ids))
        # Verify strict coverage against the fake index repo!
        all_bts = [bt for bts in bar_types_by_instrument.values() for bt in bts]
        self.verify_coverage(all_bts, start, end)
        from market_data.provider.catalog_loader import CatalogLoadResult

        return CatalogLoadResult(
            catalog=self.catalog,
            instruments=[],
            bars=[],
            missing_months=[],
        )


def _make_summary_row(
    *,
    symbol: str,
    day: datetime.date,
    close: float,
    volume: float,
    trade_count: int = 100,
) -> dict[str, object]:
    start_et = datetime.datetime(day.year, day.month, day.day, 9, 30)
    end_et = datetime.datetime(day.year, day.month, day.day, 16, 0)
    return {
        "symbol": symbol,
        "date": day,
        "started_at_local": start_et,
        "ended_at_local": end_et,
        "started_at_utc": start_et + datetime.timedelta(hours=5),
        "ended_at_utc": end_et + datetime.timedelta(hours=5),
        "session": "rth",
        "open": close,
        "high": close * 1.02,
        "low": close * 0.98,
        "close": close,
        "volume": volume,
        "vwap": close,
        "dollar_volume": close * volume,
        "trade_count": trade_count,
        "bar_count": 390,
    }


def _write_summary_month(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA), path)


def _minimal_preset_toml(extra_section: str = "") -> str:
    return (
        'actor_name = "consolidation_and_breakout"\n'
        'strategy_name = "consolidation_and_breakout"\n\n'
        "[[indicator_field_presets]]\n"
        'name = "intraday_high"\n'
        'field_name = "intraday_high"\n'
        'field_type = "float"\n'
        'bar_spec_requirement = "1-MINUTE"\n\n'
        "[[indicator_meta_presets]]\n"
        'name = "ind_meta"\n'
        'indicator_name = "intraday_short_period"\n'
        'field_configs = ["intraday_high"]\n\n'
        "[[trading_signal_factor_presets]]\n"
        'name = "clv"\n'
        'operator = "gt"\n'
        "threshold = 0.5\n"
        'bar_spec_requirement = "1-MINUTE"\n'
        "ascending = true\n"
        "bar_buffer_size = 1\n"
        "[trading_signal_factor_presets.ranking_config.percentile]\n"
        'tie_breaking_method = "min"\n'
        "ascending = true\n"
        "[trading_signal_factor_presets.ranking_config.zscore]\n"
        "ascending = true\n\n"
        "[[trading_signal_meta_presets]]\n"
        'name = "entry_sig"\n'
        'factor_configs = ["clv"]\n'
        'internal_aggregation_method = "min"\n'
        "is_entry_signal = true\n"
        "is_exit_signal = false\n\n"
        "[candidate_ranking_preset]\n"
        'ranking_method = "percentile"\n'
        'signal_aggregation_method = "min"\n\n'
        "[venue_preset]\n"
        'name = "SIM"\n'
        'oms_type = "NETTING"\n'
        'account_type = "MARGIN"\n'
        'base_currency = "USD"\n'
        "starting_balances = 100000.0\n"
        "prob_fill_on_limit = 0.8\n"
        "prob_slippage = 0.25\n"
        "random_seed = 42\n"
        'fee_model_path = "fee.fee:IbkrTieredFeeModel"\n'
        'fee_model_config_path = "fee.fee:IbkrTieredFeeConfig"\n'
        "base_latency_nanos = 0\n\n"
        "[trading_rule_preset]\n"
        'venue = "SIM"\n'
        'currency = "USD"\n'
        'balance = "100000"\n'
        'fee_per_share = "0.005"\n'
        'minimum_fee_per_order = "1.0"\n'
        'maximum_fee_ratio_per_order = "0.01"\n'
        'open_position_maximum = "2"\n'
        'trading_bar_type = "1-MINUTE-LAST-EXTERNAL"\n'
        'stop_price_buffer = "0.02"\n'
        'order_size_multiplier_ratio = "0.5"\n'
        'order_size_multiplier_trigger_loss_ratio = "0.5"\n'
        'tradable_balance_ratio = "0.8"\n'
        'intraday_risk_ratio = "0.02"\n'
        'target_profit_minimum = "10.0"\n'
        'risk_value_ratio_minimum = "0.0005"\n'
        'cost_ratio_maximum = "0.5"\n'
        'market_open_at = "09:30:00"\n'
        'market_close_at = "16:00:00"\n'
        'trading_start_at = "10:30:00"\n'
        'forced_close_at = "15:30:00"\n'
        'remaining_trade = "2"\n\n'
        "[catalog_preset]\n"
        'catalog_path = "/tmp/catalog"\n'
        "[catalog_preset.warmup_data_delta_preset]\n"
        'unit = "day"\n'
        "value = -1\n"
        "[[catalog_preset.bar_presets]]\n"
        'external_bar_unit = "minute"\n'
        "external_bar_size = 1\n"
        'l1_type = "trade"\n'
        "external = true\n"
        "is_warmup_data = false\n\n"
        "[manager_preset]\n"
        'trading_rule_manager = "orb_trading_rule_manager"\n'
        'candidate_manager = "orb_candidate_manager"\n'
        'order_validator = "orb_long_order_validator"\n'
        'order_composer = "orb_order_composer"\n'
        'position_evaluator = "orb_position_evaluator"\n'
        'watchlist_manager = "orb_watchlist_manager"\n'
        'signal_manager = "orb_signal_manager"\n\n'
        f"{extra_section}\n"
    )


class TestPhase7PresetLoaderAndCli(unittest.TestCase):
    def setUp(self) -> None:
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_toml_inline_spec_json_override_and_custom_screener_validation(self) -> None:
        @register_screener
        class _TestNamedScreener:
            name: str = "e2e_named_screener"
            description: str = "Test screener"
            default_params: dict[str, Any] = {"top_n": 10}

            def screen(
                self, context: ScreenerContext, params: dict[str, Any]
            ) -> ScreenerResult:
                _ = params
                return ScreenerResult(
                    spec=context.spec,
                    total_symbols=len(context.rows),
                    passed_symbols=len(context.rows),
                    rows=list(context.rows),
                )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1. Exported /summary JSON spec referenced by relative path + inline override
            exported_spec = ScreenerFilterSpec(
                timeframe="1Day",
                sessions=["rth"],
                min_close=5.0,
                min_avg_dollar_volume=1_000_000.0,
            )
            (tmp_dir / "my_filter.json").write_text(
                export_screener_spec_json(exported_spec), encoding="utf-8"
            )
            toml_path = tmp_dir / "with_json.toml"
            toml_path.write_text(
                _minimal_preset_toml(
                    "[universe.prefilter]\n"
                    'spec_json_path = "my_filter.json"\n'
                    "min_close = 12.5\n"
                    'on_missing_summary = "bypass"\n'
                    "[universe.prefilter.lookback]\n"
                    "value = 15\n"
                    'unit = "trading_days"\n'
                ),
                encoding="utf-8",
            )
            loaded = load_preset(
                toml_path,
                presets_dir=tmp_dir,
                summary_dir_default=tmp_dir / "summary_default",
            )
            self.assertIsNotNone(loaded.universe)
            assert loaded.universe is not None
            assert loaded.universe.prefilter is not None
            pf = loaded.universe.prefilter
            self.assertAlmostEqual(pf.spec.min_close or 0.0, 12.5)  # inline override wins
            self.assertAlmostEqual(pf.spec.min_avg_dollar_volume or 0.0, 1_000_000.0)
            self.assertEqual(pf.lookback.value, 15)
            self.assertEqual(pf.on_missing_summary, "bypass")
            self.assertEqual(pf.summary_dir, tmp_dir / "summary_default")

            # expand_preset preserves universe config cleanly
            expanded = expand_preset(loaded)
            self.assertEqual(len(expanded), 1)
            self.assertEqual(expanded[0].universe, loaded.universe)

            # 2. Custom screener + screener_params
            custom_toml = tmp_dir / "with_custom.toml"
            custom_toml.write_text(
                _minimal_preset_toml(
                    "[universe.prefilter]\n"
                    'screener = "e2e_named_screener"\n'
                    "[universe.prefilter.screener_params]\n"
                    "top_n = 25\n"
                ),
                encoding="utf-8",
            )
            loaded_custom = load_preset(custom_toml, presets_dir=tmp_dir)
            assert loaded_custom.universe is not None
            assert loaded_custom.universe.prefilter is not None
            self.assertEqual(loaded_custom.universe.prefilter.screener, "e2e_named_screener")
            self.assertEqual(
                loaded_custom.universe.prefilter.screener_params, {"top_n": 25}
            )

            # 3. Unknown screener fails fast at load time
            bad_toml = tmp_dir / "with_bad_screener.toml"
            bad_toml.write_text(
                _minimal_preset_toml(
                    "[universe.prefilter]\n"
                    'screener = "does_not_exist"\n'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_preset(bad_toml, presets_dir=tmp_dir)

    def test_cli_flags_and_conflict_guards(self) -> None:
        parser = build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "spec.json"
            json_path.write_text(
                export_screener_spec_json(
                    ScreenerFilterSpec(timeframe="1Day", min_close=10.0)
                ),
                encoding="utf-8",
            )

            args = parser.parse_args(
                [
                    "--prefilter",
                    str(json_path),
                    "--prefilter-lookback-months",
                    "2",
                    "--prefilter-on-missing",
                    "empty",
                    "--summary-dir",
                    tmp,
                ]
            )
            cfg = resolve_effective_prefilter_config(
                args, preset_prefilter=None, default_summary_dir=Path("/default")
            )
            self.assertIsNotNone(cfg)
            assert cfg is not None
            self.assertEqual(cfg.spec.min_close, 10.0)
            self.assertEqual(cfg.lookback.unit, "months")
            self.assertEqual(cfg.lookback.value, 2)
            self.assertEqual(cfg.on_missing_summary, "empty")
            self.assertEqual(cfg.summary_dir, Path(tmp))

            # --no-prefilter disables preset prefilter
            args_off = parser.parse_args(["--no-prefilter"])
            self.assertIsNone(
                resolve_effective_prefilter_config(
                    args_off, preset_prefilter=cfg, default_summary_dir=Path("/default")
                )
            )

            # Conflicting --no-prefilter + --prefilter raises ValueError
            args_conflict = parser.parse_args(["--no-prefilter", "--prefilter", str(json_path)])
            with self.assertRaises(ValueError):
                resolve_effective_prefilter_config(
                    args_conflict, preset_prefilter=None, default_summary_dir=None
                )

            # Conflicting --symbols + --prefilter raises ValueError
            args_sym_conflict = parser.parse_args(
                ["--symbols", "AAPL", "--prefilter", str(json_path)]
            )
            with self.assertRaises(ValueError):
                resolve_effective_prefilter_config(
                    args_sym_conflict, preset_prefilter=None, default_summary_dir=None
                )


class TestPhase9GuiSummaryTwoWayParity(unittest.TestCase):
    def setUp(self) -> None:
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_summary_page_state_two_way_json_roundtrip_and_custom_metric_columns(self) -> None:
        @register_metric
        class _GuiTestMetric:
            key: str = "gui_dv_ratio"
            label: str = "DV Ratio"
            unit: str = ""
            format_kind: ScreenerMetricFormatKind = "float"

            def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                return {r.symbol: 1.5 for r in rows}

        settings = load_settings(env_path=Path("/nonexistent/config.toml"))
        state = SummaryPageState(settings)
        state.timeframe = "1Day"
        state.start_month = "2024-01"
        state.end_month = "2024-02"
        state.min_close = "10"
        state.min_avg_dollar_volume = "5000000"
        state.extra_rules = [FilterRule(field="gui_dv_ratio", operator=">=", threshold=1.0)]
        state.screener_name = "custom_mode"
        state.screener_params_text = '{"top_n": 20}'

        exported_json = export_screener_spec_json(state.build_screener_spec())

        # Load into a fresh SummaryPageState (two-way parity!)
        fresh = SummaryPageState(settings)
        loaded_spec = ScreenerFilterSpec.model_validate_json(exported_json)
        needs_rescan = fresh.apply_screener_spec(loaded_spec)
        self.assertTrue(needs_rescan)
        self.assertEqual(fresh.min_close, "10")
        self.assertEqual(fresh.min_avg_dollar_volume, "5e+06")
        self.assertEqual(len(fresh.extra_rules), 1)
        self.assertEqual(fresh.screener_name, "custom_mode")
        self.assertEqual(json.loads(fresh.screener_params_text), {"top_n": 20})
        self.assertEqual(fresh.build_screener_spec(), loaded_spec)

        # Dynamic table columns include registered CustomMetricPlugin label
        cols = build_screener_table_columns(["gui_dv_ratio", "sidecar_rs"])
        col_map = {c["name"]: c["label"] for c in cols}
        self.assertEqual(col_map["gui_dv_ratio"], "DV Ratio")
        self.assertEqual(col_map["sidecar_rs"], "Sidecar Rs")


class TestCoarsePreFilterEndToEndWalkForward(unittest.TestCase):
    def setUp(self) -> None:
        clear_summary_caches()
        reset_screener_plugin_registry()

    def tearDown(self) -> None:
        reset_screener_plugin_registry()

    def test_two_cycle_is_oos_walk_forward_zero_lookahead_warmup_and_audit(self) -> None:
        @register_metric
        class _DvPerTradeE2E:
            key: str = "e2e_dv_per_trade"
            label: str = "E2E $ Vol / Trade"
            unit: str = "$"
            format_kind: ScreenerMetricFormatKind = "currency"

            def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
                return {
                    r.symbol: r.avg_daily_dollar_volume / max(r.avg_trade_count, 1.0)
                    for r in rows
                }

        cal = TradingCalendarService(
            _FakeCalendarRepo(datetime.date(2024, 1, 1), datetime.date(2024, 6, 30))
        )

        # Backwards-compat RunParams without prefilter field
        legacy_rp = RunParams.model_validate(
            {
                "window_size": 1,
                "window_unit": "month",
                "is_window_size": 1,
                "oos_window_size": 1,
                "cycle": 1,
                "start_date": "2024-02-01",
            }
        )
        self.assertIsNone(legacy_rp.prefilter)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary_dir = root / "summary"
            output_dir = root / "output"
            cat_path = root / "catalog"
            cat_path.mkdir(parents=True, exist_ok=True)

            # Summary Parquets across Jan..May 2024:
            # - ALPHA: liquid in Jan & Feb, illiquid in Mar..May
            # - BETA: illiquid in Jan, liquid in Feb..May
            # - JUNK: always illiquid (must NEVER reach CatalogBarLoader.load!)
            # - NO_JAN_CAT: liquid in Jan..May, but missing Jan 2024 catalog month (excluded by warmup coverage for Feb IS!)
            month_liquid: dict[int, set[str]] = {
                1: {"ALPHA", "NO_JAN_CAT"},
                2: {"ALPHA", "BETA", "NO_JAN_CAT"},
                3: {"BETA", "NO_JAN_CAT"},
                4: {"BETA", "NO_JAN_CAT"},
            }
            for month in (1, 2, 3, 4):
                rows: list[dict[str, object]] = []
                for day_num in (5, 15, 25):
                    d = datetime.date(2024, month, day_num)
                    for sym in ("ALPHA", "BETA", "JUNK", "NO_JAN_CAT"):
                        is_liq = sym in month_liquid[month]
                        rows.append(
                            _make_summary_row(
                                symbol=sym,
                                day=d,
                                close=100.0 if is_liq else 2.0,
                                volume=100_000.0 if is_liq else 500.0,
                                trade_count=100,
                            )
                        )
                _write_summary_month(summary_dir / "1Day" / f"2024-{month:02d}.parquet", rows)

            # Fake Nautilus catalog index: ALPHA, BETA, JUNK have Jan..May; NO_JAN_CAT lacks Jan!
            idx_records: dict[tuple[str, str, int, int], NautilusBarIndexRecord] = {}
            for sym in ("ALPHA", "BETA", "JUNK", "NO_JAN_CAT"):
                bt = f"{sym}.SIM-1-MINUTE-LAST-EXTERNAL"
                for m in (1, 2, 3, 4, 5):
                    if sym == "NO_JAN_CAT" and m == 1:
                        continue
                    idx_records[(sym, bt, 2024, m)] = NautilusBarIndexRecord(
                        symbol=sym,
                        timeframe="1Min",
                        venue="SIM",
                        bar_type=bt,
                        year=2024,
                        month=m,
                        status="transformed",
                        source_file_path=f"/tmp/{sym}-{m}.parquet",
                    )
            idx_repo = _FakeNautilusIndexRepo(idx_records)

            # Export spec JSON via GUI helper and reload via Pydantic
            spec = ScreenerFilterSpec(
                timeframe="1Day",
                sessions=["rth"],
                min_close=10.0,
                extra_rules=[
                    FilterRule(field="e2e_dv_per_trade", operator=">=", threshold=50_000.0)
                ],
            )
            reloaded_spec = ScreenerFilterSpec.model_validate_json(
                export_screener_spec_json(spec)
            )

            base_pg = PostgresUniverseProvider(
                asset_repo=_FakeAssetRepo(["ALPHA", "BETA", "JUNK", "NO_JAN_CAT"]),
                nautilus_index_repo=idx_repo,
                venue="SIM",
                require_complete_months=True,
            )
            prefilter_provider = CoarsePreFilterUniverseProvider(
                base_provider=base_pg,
                summary_dir=summary_dir,
                spec=reloaded_spec,
                lookback=TrailingLookbackConfig(value=1, unit="months"),
                calendar_service=cal,
                on_missing_summary="raise",
            )

            loader = _RecordingCatalogLoader(cat_path, idx_repo)
            builder = MissionConfigBuilder(catalog_loader=loader, calendar_service=cal)
            store = InMemoryMissionStore()
            preset = make_test_preset(cat_path)
            preset.catalog_preset.warmup_data_delta_preset = WarmupDataDatetimeDeltaPreset(
                unit="day", value=-5
            )
            preset.universe = UniversePreset(
                prefilter=UniversePreFilterConfig(
                    spec=reloaded_spec,
                    lookback=TrailingLookbackConfig(value=1, unit="months"),
                    summary_dir=summary_dir,
                )
            )

            # 2 cycles starting Feb 2024:
            # Cycle 1: IS=Feb 2024 (lookback Jan -> ALPHA only; NO_JAN_CAT dropped by warmup), OOS=Mar 2024 (lookback Feb -> ALPHA, BETA, NO_JAN_CAT)
            # Cycle 2: IS=Mar 2024 (lookback Feb -> ALPHA, BETA, NO_JAN_CAT), OOS=Apr 2024 (lookback Mar -> BETA, NO_JAN_CAT)
            mm = MissionManager(
                store=store,
                builder=builder,
                preset_name="e2e_prefilter",
                window_size=1,
                window_unit="month",
                is_window_size=1,
                oos_window_size=1,
                cycle=2,
                start_date=datetime.date(2024, 2, 2),
                universe_provider=prefilter_provider,
                calendar_service=cal,
                audit_output_dir=output_dir,
            )

            run_id: UUID = mm.prepare_run(preset)

            # Verify RunParams persisted prefilter config
            run_rec = store.get_run(run_id)
            self.assertIsNotNone(run_rec)
            assert run_rec is not None
            self.assertIsNotNone(run_rec.params.prefilter)

            # Build all IS missions through MissionConfigBuilder (exercises strict_coverage CatalogBarLoader)
            event_store = InMemoryEventStore()
            for cfg in mm.iter_pending_mission_configs(run_id, kind="is"):
                _ = cfg
            is_missions = store.list_missions(run_id, kind="is")
            self.assertEqual(len(is_missions), 2)
            c1_is = next(m for m in is_missions if m.cycle == "1")
            c2_is = next(m for m in is_missions if m.cycle == "2")
            assert c1_is.config is not None and c2_is.config is not None
            self.assertEqual(c1_is.config.catalog_preset.symbols, ["ALPHA"])
            self.assertEqual(
                c2_is.config.catalog_preset.symbols, ["ALPHA", "BETA", "NO_JAN_CAT"]
            )

            # Mark IS missions completed with synthetic events so OOSOrchestrator runs both cycles
            for m in is_missions:
                mm.mark_running(run_id, m.mission_id)
                mm.mark_completed(run_id, m.mission_id, ending_balance=Decimal("105000"))
                event_store.append_events(
                    str(run_id),
                    m.mission_id,
                    [
                        EventEnvelope(
                            seq=0,
                            run_id=str(run_id),
                            mission_id=m.mission_id,
                            event_type=EventType.MISSION_STARTED,
                            timestamp_utc=m.data_start_datetime,
                            payload=MissionStartedPayload(
                                preset_name=m.name,
                                starting_balance=Decimal("100000"),
                                universe_size=len(m.config.catalog_preset.symbols)
                                if m.config
                                else 0,
                            ),
                        ),
                        EventEnvelope(
                            seq=1,
                            run_id=str(run_id),
                            mission_id=m.mission_id,
                            event_type=EventType.MISSION_ENDED,
                            timestamp_utc=m.data_end_datetime,
                            payload=MissionEndedPayload(
                                status="completed",
                                ending_balance=Decimal("105000"),
                            ),
                        ),
                    ],
                )

            class _FakeOOSRunner:
                def oos_run(self, *, symbol_size: int | None = None) -> None:
                    for cfg in mm.iter_pending_oos_mission_configs(
                        run_id, symbol_size=symbol_size
                    ):
                        mm.mark_running(run_id, cfg.mission)
                        mm.mark_completed(
                            run_id, cfg.mission, ending_balance=Decimal("106000")
                        )

            orchestrator = OOSOrchestrator(
                run_id=run_id,
                mission_manager=mm,
                runner=_FakeOOSRunner(),
                event_store=event_store,
                output_dir=output_dir,
                config=OOSSelectionConfig(allow_fallback=True, min_trades=0),
            )
            orchestrator.run()

            # Assert JUNK NEVER reached CatalogBarLoader.load() across all IS & OOS loads!
            all_loaded_syms = {
                inst.split(".")[0]
                for batch in loader.loaded_instruments
                for inst in batch
            }
            self.assertNotIn("JUNK", all_loaded_syms)
            self.assertIn("ALPHA", all_loaded_syms)
            self.assertIn("BETA", all_loaded_syms)

            # Assert OOS universes evolved point-in-time
            oos_missions = store.list_missions(run_id, kind="oos")
            c1_oos = next(m for m in oos_missions if m.cycle == "1")
            c2_oos = next(m for m in oos_missions if m.cycle == "2")
            assert c1_oos.config is not None and c2_oos.config is not None
            self.assertEqual(
                c1_oos.config.catalog_preset.symbols, ["ALPHA", "BETA", "NO_JAN_CAT"]
            )
            self.assertEqual(
                c2_oos.config.catalog_preset.symbols, ["BETA", "NO_JAN_CAT"]
            )

            # Assert prefilter_audit.json contains both IS and OOS entries with zero look-ahead
            audit_path = output_dir / MissionManager.PREFILTER_AUDIT_FILENAME
            self.assertTrue(audit_path.is_file())
            audit = PreFilterAuditReport.model_validate_json(
                audit_path.read_text(encoding="utf-8")
            )
            self.assertEqual(audit.run_id, run_id)
            kinds = {e.kind for e in audit.entries}
            self.assertEqual(kinds, {"is", "oos"})
            self.assertEqual(len(audit.entries), 4)
            for entry in audit.entries:
                self.assertLess(
                    entry.diagnostics.lookback.end_date,
                    entry.diagnostics.window_start_date,
                )
                self.assertEqual(entry.diagnostics.missing_summary_months, [])
                self.assertFalse(entry.diagnostics.bypassed)


if __name__ == "__main__":
    unittest.main()
