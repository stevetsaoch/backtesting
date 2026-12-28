"""CLI entrypoint for running backtesting missions backed by market_data Postgres & Nautilus catalog.

Data ingestion, auditing, and catalog transformation live in:
  - python startup.py
  - python audit_data.py
  - python transform_data.py
"""

from __future__ import annotations

import argparse
import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_PRESETS_DIR = PROJECT_ROOT / "preset" / "presets"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and run NautilusTrader backtesting missions using market_data providers."
    )
    parser.add_argument(
        "--preset",
        default="consolidation_and_breakout_v1",
        help="Preset name under preset/presets/*.toml or direct path to a .toml preset file.",
    )
    run_mode = parser.add_mutually_exclusive_group()
    run_mode.add_argument(
        "--run-id",
        default=None,
        help="Optional existing run UUID to resume.",
    )
    run_mode.add_argument(
        "--new-run",
        action="store_true",
        help="Create a fresh run instead of resuming the latest active run for --preset.",
    )
    parser.add_argument(
        "--start-date",
        default="2019-12-04",
        help="Walk-forward start date (YYYY-MM-DD).",
    )
    parser.add_argument("--window-size", type=int, default=1)
    parser.add_argument(
        "--window-unit",
        choices=("day", "month"),
        default="month",
    )
    parser.add_argument("--is-window-size", type=int, default=3)
    parser.add_argument("--oos-window-size", type=int, default=1)
    parser.add_argument("--cycle", type=int, default=2)
    parser.add_argument(
        "--embargo-days",
        type=int,
        default=None,
        help="Optional trading-day embargo gap between IS end and OOS start (overrides preset [oos_selection].embargo_days).",
    )
    oos_mode = parser.add_mutually_exclusive_group()
    oos_mode.add_argument(
        "--skip-oos",
        action="store_true",
        help="Skip OOS preset selection and execution after IS missions finish.",
    )
    oos_mode.add_argument(
        "--oos-only",
        action="store_true",
        help="Run OOS preset selection and execution on an existing completed IS --run-id without re-running IS.",
    )
    parser.add_argument(
        "--oos-selector",
        choices=("plateau_risk", "composite", "sharpe"),
        default=None,
        help="Override OOS preset selector algorithm (default from preset [oos_selection]).",
    )
    parser.add_argument(
        "--oos-top-k",
        type=int,
        default=None,
        help="Override number of top IS presets to advance to OOS per cycle.",
    )
    parser.add_argument(
        "--oos-min-trades",
        type=int,
        default=None,
        help="Override minimum IS closed trade count quality gate.",
    )
    parser.add_argument(
        "--oos-max-drawdown",
        type=float,
        default=None,
        help="Override maximum IS fractional drawdown quality gate (e.g. 0.25 for 25%%).",
    )
    parser.add_argument(
        "--oos-plateau-weight",
        type=float,
        default=None,
        help="Override plateau neighbor score weight in [0, 1] for plateau_risk selector.",
    )
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Promote highest-scoring IS preset even if no preset passes all quality gates.",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        help="Optional explicit symbol list (uses StaticUniverseProvider instead of Postgres).",
    )
    parser.add_argument(
        "--exchanges",
        nargs="+",
        default=["AMEX", "NASDAQ", "NYSE"],
        help="Exchanges filter for PostgresUniverseProvider.",
    )
    parser.add_argument(
        "--statuses",
        nargs="+",
        default=["active"],
        help="Asset statuses filter for PostgresUniverseProvider.",
    )
    parser.add_argument(
        "--strict-coverage",
        action="store_true",
        help="Raise CatalogCoverageError if any requested symbol-month is missing/failed.",
    )
    parser.add_argument(
        "--exclude-corporate-actions",
        nargs="+",
        help="Optional corporate action types to exclude inside a mission window (e.g. forward_splits reverse_splits).",
    )
    parser.add_argument("--symbol-size", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=15)
    parser.add_argument(
        "--full-run",
        action="store_true",
        help="Run cycle_run() across all symbols/rounds instead of debug_cycle_run().",
    )
    parser.add_argument(
        "--actor-name",
        default=None,
        help="Optional override for preset.actor_name.",
    )
    parser.add_argument(
        "--strategy-name",
        default=None,
        help="Optional override for preset.strategy_name.",
    )
    parser.add_argument("--trader-id", default="trader-nobody")
    parser.add_argument("--log-level", choices=("INFO", "DEBUG"), default="INFO")
    parser.add_argument(
        "--event-record-level",
        choices=("summary", "standard", "full"),
        default="standard",
        help="Event log verbosity: summary, standard (default), or full.",
    )
    parser.add_argument(
        "--record-dir",
        help="Override output record root (defaults to [nautilus].record_path).",
    )
    parser.add_argument(
        "--catalog-path",
        help="Override Nautilus catalog path (defaults to [nautilus].catalog_path).",
    )
    return parser


def run_backtest(args: argparse.Namespace) -> None:
    from config import (
        NAUTILUS_CONFIG,
        POSTGRES_CONFIG,
        VENUE_ENV_CONFIG,
    )
    from event.schemas import EventRecordLevel
    from event.store import ParquetEventStore
    from market_data.asset.repository import AssetRepository
    from market_data.calendar.repository import MarketCalendarRepository
    from market_data.corporate_actions.repository import CorporateActionsRepository
    from market_data.db.pool import DatabasePool
    from market_data.provider import (
        CatalogBarLoader,
        CorporateActionIndex,
        PostgresUniverseProvider,
        StaticUniverseProvider,
        TradingCalendarService,
        UniverseProvider,
    )
    from market_data.transformer.repository import NautilusBarIndexRepository
    from mission.builder import MissionConfigBuilder
    from mission.manager import MissionManager
    from mission.store import PostgresMissionStore
    from oos.orchestrator import OOSOrchestrator
    from oos.schemas import OOSSelectionConfig
    from preset.loader import load_preset
    from runner import BacktestingRunner

    if args.oos_only and not args.run_id:
        raise ValueError("--oos-only requires --run-id <UUID>.")

    record_dir = Path(args.record_dir or NAUTILUS_CONFIG.record_path)
    catalog_path = Path(args.catalog_path or NAUTILUS_CONFIG.catalog_path)
    window_unit: Literal["day", "month"] = args.window_unit
    start_date = datetime.date.fromisoformat(args.start_date)
    parsed_run_id = UUID(args.run_id) if args.run_id else None

    pool = DatabasePool(POSTGRES_CONFIG)
    pool.open()
    try:
        mission_store = PostgresMissionStore(pool)
        mission_store.init_schema()

        preset_name = Path(args.preset).stem
        if parsed_run_id is not None:
            existing_run = mission_store.get_run(parsed_run_id)
            if existing_run is not None:
                preset_name = existing_run.preset_name

        calendar_service = TradingCalendarService(MarketCalendarRepository(pool))
        nautilus_index_repo = NautilusBarIndexRepository(pool)

        universe_provider: UniverseProvider
        if args.symbols:
            universe_provider = StaticUniverseProvider(args.symbols)
        else:
            ca_index = (
                CorporateActionIndex(CorporateActionsRepository(pool))
                if args.exclude_corporate_actions
                else None
            )
            universe_provider = PostgresUniverseProvider(
                asset_repo=AssetRepository(pool),
                nautilus_index_repo=nautilus_index_repo,
                venue=VENUE_ENV_CONFIG.name,
                exchanges=args.exchanges,
                statuses=args.statuses,
                corporate_action_index=ca_index,
                exclude_action_types=args.exclude_corporate_actions,
            )

        catalog_loader = CatalogBarLoader(
            catalog_path=catalog_path,
            nautilus_index_repo=nautilus_index_repo,
            strict_coverage=args.strict_coverage,
        )

        builder = MissionConfigBuilder(
            catalog_loader=catalog_loader,
            calendar_service=calendar_service,
        )
        mission_manager = MissionManager(
            store=mission_store,
            builder=builder,
            preset_name=preset_name,
            window_size=args.window_size,
            window_unit=window_unit,
            is_window_size=args.is_window_size,
            oos_window_size=args.oos_window_size,
            cycle=args.cycle,
            start_date=start_date,
            universe_provider=universe_provider,
            calendar_service=calendar_service,
            embargo_days=args.embargo_days if args.embargo_days is not None else 0,
        )
        run_id = mission_manager.prepare_run(
            None
            if args.oos_only
            else (
                lambda: load_preset(
                    args.preset,
                    presets_dir=DEFAULT_PRESETS_DIR,
                    venue_defaults=VENUE_ENV_CONFIG,
                    nautilus_defaults=NAUTILUS_CONFIG,
                )
            ),
            run_id=parsed_run_id,
            new_run=args.new_run,
            allow_completed=args.oos_only,
        )
        run_output_dir = record_dir / preset_name / str(run_id)
        event_store = ParquetEventStore(record_dir / preset_name)

        runner = BacktestingRunner(
            run_id=run_id,
            output_dir=run_output_dir,
            mission_manager=mission_manager,
            trader_id=args.trader_id,
            log_level=args.log_level,
            time_bars_timestamp_on_close=True,
            time_bars_build_with_no_updates=True,
            time_bars_skip_first_non_full_bar=True,
            actor_name=args.actor_name,
            strategy_name=args.strategy_name,
            calendar_service=calendar_service,
            event_store=event_store,
            event_record_level=EventRecordLevel(args.event_record_level),
            require_oos=not args.skip_oos,
        )

        if not args.oos_only:
            if args.full_run:
                runner.cycle_run()
            else:
                runner.debug_cycle_run(symbol_size=args.symbol_size, rounds=args.rounds)

        if args.skip_oos:
            mission_manager.finalize_run_if_done(run_id, mark_oos_skipped=True)
        elif args.oos_only or not mission_manager.has_unfinished_missions(
            run_id, kind="is"
        ):
            stored_presets = mission_manager.load_presets(run_id)
            base_oos_cfg = (
                next(iter(stored_presets.values())).oos_selection
                if stored_presets
                else OOSSelectionConfig()
            )
            oos_updates: dict[str, object] = {}
            if args.oos_selector is not None:
                oos_updates["selector"] = args.oos_selector
            if args.oos_top_k is not None:
                oos_updates["top_k"] = args.oos_top_k
            if args.oos_min_trades is not None:
                oos_updates["min_trades"] = args.oos_min_trades
            if args.oos_max_drawdown is not None:
                oos_updates["max_drawdown"] = args.oos_max_drawdown
            if args.oos_plateau_weight is not None:
                oos_updates["plateau_weight"] = args.oos_plateau_weight
            if args.embargo_days is not None:
                oos_updates["embargo_days"] = args.embargo_days
            if args.allow_fallback:
                oos_updates["allow_fallback"] = True
            effective_oos_cfg = (
                base_oos_cfg.model_copy(update=oos_updates)
                if oos_updates
                else base_oos_cfg
            )
            orchestrator = OOSOrchestrator(
                run_id=run_id,
                mission_manager=mission_manager,
                runner=runner,
                event_store=event_store,
                output_dir=run_output_dir,
                config=effective_oos_cfg,
                symbol_size=None if args.full_run else args.symbol_size,
            )
            orchestrator.run()
    finally:
        pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_backtest(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
