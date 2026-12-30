"""Targeted error-file recovery orchestrator: query -> audit -> transform."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from loguru import logger

from market_data.schemas import (
    CatalogTransformSummary,
    DataAuditSummary,
    NautilusBarIndexRecord,
    RepairErrorsSummary,
    RepairTargetGroupResult,
)
from market_data.transformer.transformer import (
    MAX_SPANNING_MONTHS_AUTO_REPAIR,
    catalog_file_covered_months,
    parse_spanning_filenames_from_error,
    resolve_bar_spec,
)

_SPANNING_MARKER = "span outside month window"


class ErrorRecordReader(Protocol):
    def get_error_records(
        self,
        *,
        timeframe: str | None = None,
        venue: str | None = None,
        symbols: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[NautilusBarIndexRecord]: ...


class TargetMonthAuditor(Protocol):
    def audit_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str | None = None,
        max_workers: int | None = None,
    ) -> DataAuditSummary: ...


class TargetMonthTransformer(Protocol):
    def transform_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str = "1Min",
        max_workers: int = 4,
        force: bool = True,
        dry_run: bool = False,
    ) -> CatalogTransformSummary: ...


def is_spanning_catalog_error(message: str | None) -> bool:
    """Return True if an error message describes a cross-month spanning catalog file."""
    return bool(message and _SPANNING_MARKER in message.lower())


def group_error_records(
    records: Sequence[NautilusBarIndexRecord],
) -> dict[tuple[str, str], dict[str, set[tuple[int, int]]]]:
    """Group error records by (timeframe, venue) -> symbol -> {(year, month), ...}."""
    grouped: dict[tuple[str, str], dict[str, set[tuple[int, int]]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for rec in records:
        grouped[(rec.timeframe, rec.venue)][rec.symbol].add((rec.year, rec.month))
    return {
        key: {sym: set(yms) for sym, yms in sorted(sym_map.items())}
        for key, sym_map in sorted(grouped.items())
    }


def expand_spanning_error_targets(
    records: Sequence[NautilusBarIndexRecord],
    *,
    max_spanning_months: int = MAX_SPANNING_MONTHS_AUTO_REPAIR,
) -> tuple[
    dict[tuple[str, str], dict[str, set[tuple[int, int]]]],
    dict[tuple[str, str], int],
]:
    """Group error records and expand bounded cross-month spanning files.

    When an error record reports a spanning catalog parquet file whose covered calendar
    months are bounded (``2 <= len(covered) <= max_spanning_months``), all covered
    ``(year, month)`` pairs are added to that symbol's repair batch so the adjacent
    boundary-leaked month is re-audited and re-transformed alongside the failed month.
    Files spanning more than ``max_spanning_months`` are NOT expanded.
    """
    grouped = group_error_records(records)
    base_counts: dict[tuple[str, str], dict[str, set[tuple[int, int]]]] = {
        key: {sym: set(yms) for sym, yms in sym_map.items()}
        for key, sym_map in grouped.items()
    }
    expanded_counts: dict[tuple[str, str], int] = defaultdict(int)

    for rec in records:
        if not is_spanning_catalog_error(rec.error_message):
            continue
        try:
            _, _, bar_step = resolve_bar_spec(rec.timeframe)
        except ValueError:
            logger.warning(
                "Cannot expand spanning error for {} {} {:04d}-{:02d}: unsupported timeframe",
                rec.symbol,
                rec.timeframe,
                rec.year,
                rec.month,
            )
            continue
        filenames = parse_spanning_filenames_from_error(rec.error_message)
        key = (rec.timeframe, rec.venue)
        sym_months = grouped[key][rec.symbol]
        for fname in filenames:
            covered = catalog_file_covered_months(fname, bar_step)
            if covered is None or len(covered) <= 1:
                continue
            if len(covered) > max_spanning_months:
                logger.warning(
                    "Skipping auto-expansion for spanning catalog file {} on {} {} ({} months > max {}); manual remediation required",
                    fname,
                    rec.symbol,
                    rec.timeframe,
                    len(covered),
                    max_spanning_months,
                )
                continue
            for ym in covered:
                if ym not in sym_months:
                    sym_months.add(ym)
                    if ym not in base_counts[key][rec.symbol]:
                        expanded_counts[key] += 1

    return grouped, dict(expanded_counts)


def launch_repair_process(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/repair_errors.log"),
) -> subprocess.Popen[bytes]:
    """Spawn `python -m market_data.repair` detached and return its Popen handle.

    Long-lived callers (such as the /data GUI) should retain the handle and call
    ``poll()`` so exited child processes are reaped instead of becoming zombies.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "market_data.repair", *extra_args]
    with open(log_path, "a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info(
        "Launched background error repair (pid={}, log={}, args={})",
        proc.pid,
        log_path,
        list(extra_args),
    )
    return proc


def launch_repair_background(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/repair_errors.log"),
) -> int:
    """Spawn `python -m market_data.repair` detached in the background."""
    return launch_repair_process(extra_args=extra_args, log_path=log_path).pid


def _strip_background_args(raw_argv: Sequence[str]) -> list[str]:
    forwarded: list[str] = []
    skip_next = False
    for token in raw_argv:
        if skip_next:
            skip_next = False
            continue
        if token in ("--background", "--bg"):
            continue
        if token == "--log-file":
            skip_next = True
            continue
        if token.startswith("--log-file="):
            continue
        forwarded.append(token)
    return forwarded


def _execute_repair_groups(
    *,
    error_records: Sequence[NautilusBarIndexRecord],
    auditor: TargetMonthAuditor | None,
    transformer_factory: Callable[[str], TargetMonthTransformer] | None,
    max_workers: int | None,
    dry_run: bool,
) -> RepairErrorsSummary:
    grouped, expanded_by_group = expand_spanning_error_targets(error_records)
    all_symbols: set[str] = {r.symbol for r in error_records}

    known_spanning_by_group: dict[tuple[str, str], list[str]] = defaultdict(list)
    for rec in error_records:
        if is_spanning_catalog_error(rec.error_message):
            known_spanning_by_group[(rec.timeframe, rec.venue)].append(
                f"{rec.symbol} {rec.year:04d}-{rec.month:02d}: {rec.error_message}"
            )

    summary = RepairErrorsSummary(
        dry_run=dry_run,
        targeted_count=sum(
            len(yms) for sym_map in grouped.values() for yms in sym_map.values()
        ),
        targeted_symbols=len(all_symbols),
        expanded_months=sum(expanded_by_group.values()),
    )

    if not grouped:
        logger.info("No error/missing_raw rows found in nautilus_bar_index.")
        return summary

    workers = max(1, max_workers if max_workers is not None else 4)

    for (tf, vn), target_map in grouped.items():
        group_months = sum(len(yms) for yms in target_map.values())
        group_expanded = expanded_by_group.get((tf, vn), 0)
        group_res = RepairTargetGroupResult(
            timeframe=tf,
            venue=vn,
            targeted_months=group_months,
            targeted_symbols=len(target_map),
            expanded_months=group_expanded,
            spanning_catalog_items=list(known_spanning_by_group.get((tf, vn), [])),
        )

        if dry_run:
            logger.info(
                "DRY RUN repair group: timeframe={}, venue={}, symbols={}, months={} (expanded={}), known_spanning={}",
                tf,
                vn,
                len(target_map),
                group_months,
                group_expanded,
                len(group_res.spanning_catalog_items),
            )
            summary.groups.append(group_res)
            summary.spanning_catalog_items.extend(group_res.spanning_catalog_items)
            continue

        if auditor is None or transformer_factory is None:
            raise ValueError(
                "auditor and transformer_factory are required when dry_run is False"
            )

        logger.info(
            "Repairing group: timeframe={}, venue={}, symbols={}, months={}",
            tf,
            vn,
            len(target_map),
            group_months,
        )
        audit_summary = auditor.audit_target_months(
            target_map,
            timeframe=tf,
            max_workers=max_workers,
        )
        group_res.audit_summary = audit_summary

        runner = transformer_factory(vn)
        transform_summary = runner.transform_target_months(
            target_map,
            timeframe=tf,
            max_workers=workers,
            force=True,
            dry_run=False,
        )
        group_res.transform_summary = transform_summary

        spanning_items = [
            item
            for item in transform_summary.failed_items
            if is_spanning_catalog_error(item)
        ]
        group_res.spanning_catalog_items = spanning_items
        group_res.remaining_failed = list(transform_summary.failed_items)
        for failed_sym in audit_summary.failed_symbols:
            entry = f"{failed_sym}: raw audit failed"
            if entry not in group_res.remaining_failed:
                group_res.remaining_failed.append(entry)

        summary.groups.append(group_res)
        summary.audit_files_downloaded += audit_summary.files_downloaded
        summary.audit_files_audited += audit_summary.files_audited
        summary.audit_files_replaced += audit_summary.files_replaced_on_mismatch
        summary.audit_symbols_failed += audit_summary.symbols_failed
        summary.transform_months_transformed += transform_summary.months_transformed
        summary.transform_months_audited_match += transform_summary.months_audited_match
        summary.transform_months_replaced += transform_summary.months_replaced
        summary.transform_months_skipped_empty += transform_summary.months_skipped_empty
        summary.transform_months_missing_raw += transform_summary.months_missing_raw
        summary.transform_months_failed += transform_summary.months_failed
        summary.remaining_failed.extend(group_res.remaining_failed)
        summary.spanning_catalog_items.extend(group_res.spanning_catalog_items)

    return summary


def run_error_repair(
    *,
    timeframe: str | None = None,
    venue: str | None = None,
    symbols: Sequence[str] | None = None,
    catalog_path: Path | None = None,
    limit: int | None = None,
    max_workers: int | None = None,
    requests_per_minute: int | None = None,
    dry_run: bool = False,
    nautilus_index_repo: ErrorRecordReader | None = None,
    auditor: TargetMonthAuditor | None = None,
    transformer_factory: Callable[[str], TargetMonthTransformer] | None = None,
) -> RepairErrorsSummary:
    """Query failed/missing_raw rows and run targeted audit -> transform recovery."""
    if nautilus_index_repo is not None:
        error_records = nautilus_index_repo.get_error_records(
            timeframe=timeframe,
            venue=venue,
            symbols=symbols,
            limit=limit,
        )
        return _execute_repair_groups(
            error_records=error_records,
            auditor=auditor,
            transformer_factory=transformer_factory,
            max_workers=max_workers,
            dry_run=dry_run,
        )

    from alpaca.data.historical import StockHistoricalDataClient

    from config import (
        ALPACA_CONFIG,
        DATA_AUDIT_CONFIG,
        MARKET_DATA_CONFIG,
        NAUTILUS_CONFIG,
        POSTGRES_CONFIG,
    )
    from market_data.asset.repository import AssetRepository
    from market_data.data.auditor.core import BarDataAuditor
    from market_data.data.repository import BarIndexRepository, SymbolAuditStateRepository
    from market_data.db import DatabasePool, init_schema
    from market_data.transformer.repository import NautilusBarIndexRepository
    from market_data.transformer.runner import CatalogTransformRunner

    target_catalog = Path(catalog_path or NAUTILUS_CONFIG.catalog_path)
    pool = DatabasePool(POSTGRES_CONFIG)
    pool.open()
    try:
        init_schema(pool)
        nautilus_repo = NautilusBarIndexRepository(pool)
        error_records = nautilus_repo.get_error_records(
            timeframe=timeframe,
            venue=venue,
            symbols=symbols,
            limit=limit,
        )
        if dry_run or not error_records:
            return _execute_repair_groups(
                error_records=error_records,
                auditor=None,
                transformer_factory=None,
                max_workers=max_workers,
                dry_run=dry_run,
            )

        updates: dict[str, Any] = {}
        if requests_per_minute is not None:
            updates["requests_per_minute"] = requests_per_minute
        if max_workers is not None:
            updates["max_workers"] = max_workers
        cfg = DATA_AUDIT_CONFIG.model_copy(update=updates) if updates else DATA_AUDIT_CONFIG

        client = StockHistoricalDataClient(
            api_key=ALPACA_CONFIG.api_key,
            secret_key=ALPACA_CONFIG.secret_key,
        )
        bar_index_repo = BarIndexRepository(pool)
        live_auditor = BarDataAuditor(
            client=client,
            root_directory=MARKET_DATA_CONFIG.root_directory,
            asset_repository=AssetRepository(pool),
            bar_index_repository=bar_index_repo,
            symbol_state_repository=SymbolAuditStateRepository(pool),
            audit_config=cfg,
        )

        def _make_runner(group_venue: str) -> CatalogTransformRunner:
            return CatalogTransformRunner(
                catalog_path=target_catalog,
                venue=group_venue,
                bar_index_repo=bar_index_repo,
                nautilus_index_repo=nautilus_repo,
            )

        return _execute_repair_groups(
            error_records=error_records,
            auditor=live_auditor,
            transformer_factory=_make_runner,
            max_workers=max_workers,
            dry_run=False,
        )
    finally:
        pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Recover nautilus_bar_index rows with status IN ('failed', 'missing_raw') "
            "by running targeted month-level audit followed by targeted month-level transform."
        )
    )
    parser.add_argument(
        "--timeframe",
        help="Optional timeframe filter (e.g. 1Min, 5Min, 1Day).",
    )
    parser.add_argument(
        "--venue",
        help="Optional venue filter (e.g. XNAS).",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        help="Optional explicit list of symbols to repair.",
    )
    parser.add_argument(
        "--catalog-path",
        help="Override target Nautilus catalog directory (default from env/config.toml [nautilus].catalog_path).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of error rows targeted (useful for smoke testing).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        help="Concurrent worker threads for audit and transform steps.",
    )
    parser.add_argument(
        "--rpm",
        "--requests-per-minute",
        dest="requests_per_minute",
        type=int,
        help="Override Alpaca pacing limit in requests/min.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List targeted error groups and counts without calling Alpaca or mutating files/DB.",
    )
    parser.add_argument(
        "--background",
        "--bg",
        dest="background",
        action="store_true",
        help="Run detached in the background and log output to --log-file.",
    )
    parser.add_argument(
        "--log-file",
        default="logs/repair_errors.log",
        help="Log file path when running with --background (default: logs/repair_errors.log).",
    )
    args = parser.parse_args(argv)

    if args.background:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        forwarded = _strip_background_args(raw_argv)
        pid = launch_repair_background(
            extra_args=forwarded,
            log_path=Path(args.log_file),
        )
        print(f"Background error repair started (pid={pid}, log={args.log_file})")
        return 0

    summary = run_error_repair(
        timeframe=args.timeframe,
        venue=args.venue,
        symbols=args.symbols,
        catalog_path=Path(args.catalog_path) if args.catalog_path else None,
        limit=args.limit,
        max_workers=args.workers,
        requests_per_minute=args.requests_per_minute,
        dry_run=args.dry_run,
    )
    print(summary.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
