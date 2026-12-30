from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Protocol

import pandas as pd
from loguru import logger

from market_data.schemas import (
    BarIndexRecord,
    CatalogTransformSummary,
    NautilusBarIndexRecord,
    SymbolTransformResult,
)
from market_data.transformer.transformer import (
    MAX_SPANNING_MONTHS_AUTO_REPAIR,
    CatalogDataTransformer,
    build_bar_type,
    build_equity_instrument,
    catalog_file_covered_months,
)

_VALID_PRIOR_STATUSES = frozenset({"transformed", "audited_match", "replaced"})


class RawBarIndexReader(Protocol):
    def get_audited(
        self,
        *,
        timeframe: str | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[BarIndexRecord]: ...


class NautilusBarIndexStore(Protocol):
    def get_by_symbol(
        self,
        symbol: str,
        bar_type: str,
    ) -> dict[tuple[int, int], NautilusBarIndexRecord]: ...

    def upsert(self, record: NautilusBarIndexRecord) -> None: ...


class CatalogTransformRunner:
    """Orchestrates transforming & auditing audited raw bar files into a Nautilus catalog."""

    def __init__(
        self,
        *,
        catalog_path: Path,
        venue: str,
        bar_index_repo: RawBarIndexReader,
        nautilus_index_repo: NautilusBarIndexStore,
        transformer_factory: Callable[[Path], CatalogDataTransformer] = CatalogDataTransformer,
        now_fn: Callable[[], datetime.datetime] = datetime.datetime.now,
    ) -> None:
        self._catalog_path = Path(catalog_path)
        self._venue = venue.upper()
        self._bar_index_repo = bar_index_repo
        self._nautilus_index_repo = nautilus_index_repo
        self._transformer_factory = transformer_factory
        self._now_fn = now_fn

    def transform_symbol(
        self,
        symbol: str,
        timeframe: str,
        month_records: Sequence[BarIndexRecord],
        *,
        force: bool = False,
        dry_run: bool = False,
    ) -> SymbolTransformResult:
        bar_type, bar_step = build_bar_type(symbol, self._venue, timeframe)
        bar_type_str = str(bar_type)
        instrument = build_equity_instrument(symbol, self._venue)
        transformer = self._transformer_factory(self._catalog_path)

        existing_map = self._nautilus_index_repo.get_by_symbol(symbol, bar_type_str)
        result = SymbolTransformResult(
            symbol=symbol,
            timeframe=timeframe,
            bar_type=bar_type_str,
        )

        for bar_rec in sorted(month_records, key=lambda r: (r.year, r.month)):
            existing = existing_map.get((bar_rec.year, bar_rec.month))
            if (
                not force
                and existing is not None
                and existing.status in _VALID_PRIOR_STATUSES
                and existing.source_audited_at is not None
                and bar_rec.audited_at is not None
                and bar_rec.audited_at <= existing.source_audited_at
            ):
                result.skipped_up_to_date += 1
                continue

            now = self._now_fn()
            raw_path = Path(bar_rec.file_path)
            if not raw_path.is_file():
                rec = NautilusBarIndexRecord(
                    symbol=symbol,
                    timeframe=timeframe,
                    venue=self._venue,
                    bar_type=bar_type_str,
                    year=bar_rec.year,
                    month=bar_rec.month,
                    status="missing_raw",
                    source_file_path=bar_rec.file_path,
                    source_audited_at=bar_rec.audited_at,
                    error_message=f"Raw parquet file not found: {raw_path}",
                    audited_at=now,
                    updated_at=now,
                )
                if not dry_run:
                    self._nautilus_index_repo.upsert(rec)
                result.missing_raw += 1
                continue

            try:
                raw_df = pd.read_parquet(raw_path)
                outcome = transformer.transform_and_audit_month(
                    raw_df,
                    year=bar_rec.year,
                    month=bar_rec.month,
                    bar_type=bar_type,
                    instrument=instrument,
                    bar_step=bar_step,
                    dry_run=dry_run,
                )
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                logger.error(
                    "Transform failed for {} {:04d}-{:02d}: {}",
                    bar_type_str,
                    bar_rec.year,
                    bar_rec.month,
                    err_msg,
                )
                rec = NautilusBarIndexRecord(
                    symbol=symbol,
                    timeframe=timeframe,
                    venue=self._venue,
                    bar_type=bar_type_str,
                    year=bar_rec.year,
                    month=bar_rec.month,
                    status="failed",
                    source_file_path=bar_rec.file_path,
                    source_audited_at=bar_rec.audited_at,
                    error_message=err_msg,
                    audited_at=now,
                    updated_at=now,
                )
                if not dry_run:
                    self._nautilus_index_repo.upsert(rec)
                result.failed += 1
                result.errors.append(
                    f"{symbol} {bar_rec.year:04d}-{bar_rec.month:02d}: {err_msg}"
                )
                continue

            now_done = self._now_fn()
            transformed_ts = (
                now_done if outcome.status in ("transformed", "replaced") else None
            )
            rec = NautilusBarIndexRecord(
                symbol=symbol,
                timeframe=timeframe,
                venue=self._venue,
                bar_type=bar_type_str,
                year=bar_rec.year,
                month=bar_rec.month,
                status=outcome.status,
                source_file_path=bar_rec.file_path,
                source_audited_at=bar_rec.audited_at,
                catalog_file_path=outcome.catalog_file_path,
                raw_bar_count=outcome.raw_bar_count,
                raw_first_bar_at=outcome.raw_first_bar_at,
                raw_last_bar_at=outcome.raw_last_bar_at,
                catalog_bar_count=outcome.catalog_bar_count,
                catalog_first_bar_at=outcome.catalog_first_bar_at,
                catalog_last_bar_at=outcome.catalog_last_bar_at,
                mismatch_reason=outcome.mismatch_reason,
                error_message=outcome.error_message,
                audited_at=now_done,
                transformed_at=transformed_ts,
                updated_at=now_done,
            )
            if not dry_run:
                self._nautilus_index_repo.upsert(rec)

            if outcome.status == "transformed":
                result.transformed += 1
            elif outcome.status == "audited_match":
                result.audited_match += 1
            elif outcome.status == "replaced":
                result.replaced += 1
            elif outcome.status == "skipped_empty":
                result.skipped_empty += 1
            elif outcome.status == "failed":
                result.failed += 1
                if outcome.error_message:
                    result.errors.append(
                        f"{symbol} {bar_rec.year:04d}-{bar_rec.month:02d}: {outcome.error_message}"
                    )

        return result

    def run(
        self,
        *,
        timeframe: str = "1Min",
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        max_workers: int = 4,
        limit: int | None = None,
        force: bool = False,
        dry_run: bool = False,
    ) -> CatalogTransformSummary:
        audited_rows = self._bar_index_repo.get_audited(
            timeframe=timeframe,
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
        )

        by_symbol: dict[str, list[BarIndexRecord]] = defaultdict(list)
        for row in audited_rows:
            by_symbol[row.symbol].append(row)

        target_symbols = sorted(by_symbol.keys())
        if limit is not None:
            target_symbols = target_symbols[:limit]

        total_months = sum(len(by_symbol[s]) for s in target_symbols)
        summary = CatalogTransformSummary(
            catalog_path=str(self._catalog_path),
            venue=self._venue,
            timeframe=timeframe,
            dry_run=dry_run,
            symbols_total=len(target_symbols),
            months_total=total_months,
        )

        logger.info(
            "Starting Nautilus catalog transform (dry_run={}, force={}, venue={}, timeframe={}, catalog={}, symbols={}, months={}, workers={})",
            dry_run,
            force,
            self._venue,
            timeframe,
            self._catalog_path,
            len(target_symbols),
            total_months,
            max(1, max_workers),
        )
        if not target_symbols:
            return summary

        workers = max(1, max_workers)

        def _process(sym: str) -> SymbolTransformResult:
            return self.transform_symbol(
                sym,
                timeframe,
                by_symbol[sym],
                force=force,
                dry_run=dry_run,
            )

        def _record(idx: int, sym_res: SymbolTransformResult) -> None:
            summary.symbols_processed += 1
            summary.months_transformed += sym_res.transformed
            summary.months_audited_match += sym_res.audited_match
            summary.months_replaced += sym_res.replaced
            summary.months_skipped_up_to_date += sym_res.skipped_up_to_date
            summary.months_skipped_empty += sym_res.skipped_empty
            summary.months_missing_raw += sym_res.missing_raw
            summary.months_failed += sym_res.failed
            if sym_res.failed > 0:
                summary.symbols_with_errors += 1
                summary.failed_items.extend(sym_res.errors)
            logger.info(
                "[{}/{}] {} done: transformed={}, audited_match={}, replaced={}, skipped_up_to_date={}, empty={}, missing_raw={}, failed={}",
                idx,
                len(target_symbols),
                sym_res.symbol,
                sym_res.transformed,
                sym_res.audited_match,
                sym_res.replaced,
                sym_res.skipped_up_to_date,
                sym_res.skipped_empty,
                sym_res.missing_raw,
                sym_res.failed,
            )

        if workers == 1 or len(target_symbols) <= 1:
            for idx, sym in enumerate(target_symbols, start=1):
                try:
                    _record(idx, _process(sym))
                except Exception as exc:
                    err = f"{sym}: {type(exc).__name__}: {exc}"
                    logger.error("[{}/{}] Failed transforming {}: {}", idx, len(target_symbols), sym, err)
                    summary.symbols_with_errors += 1
                    summary.months_failed += len(by_symbol[sym])
                    summary.failed_items.append(err)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_exec:
                future_to_sym = {
                    pool_exec.submit(_process, sym): sym for sym in target_symbols
                }
                completed = 0
                for fut in concurrent.futures.as_completed(future_to_sym):
                    completed += 1
                    sym = future_to_sym[fut]
                    try:
                        _record(completed, fut.result())
                    except Exception as exc:
                        err = f"{sym}: {type(exc).__name__}: {exc}"
                        logger.error(
                            "[{}/{}] Failed transforming {}: {}",
                            completed,
                            len(target_symbols),
                            sym,
                            err,
                        )
                        summary.symbols_with_errors += 1
                        summary.months_failed += len(by_symbol[sym])
                        summary.failed_items.append(err)

        return summary

    def _remove_covered_spanning_files(
        self,
        *,
        symbol: str,
        timeframe: str,
        targeted_months: set[tuple[int, int]],
        available_raw_months: set[tuple[int, int]],
        max_spanning_months: int,
    ) -> list[str]:
        """Remove spanning catalog files only when every covered month is safely targeted.

        Leaves files untouched if:
        - they cover only 1 month (not spanning),
        - they span more than ``max_spanning_months``,
        - any covered month is missing from ``targeted_months``, or
        - any covered month lacks an audited raw parquet file on disk.
        """
        bar_type, bar_step = build_bar_type(symbol, self._venue, timeframe)
        transformer = self._transformer_factory(self._catalog_path)
        bar_dir = transformer.bar_dir(bar_type)
        if not bar_dir.is_dir():
            return []

        removed: list[str] = []
        for entry in sorted(bar_dir.iterdir()):
            if not entry.is_file() or entry.suffix != ".parquet":
                continue
            covered = catalog_file_covered_months(entry.name, bar_step)
            if covered is None or len(covered) <= 1:
                continue
            if not any(ym in targeted_months for ym in covered):
                continue
            if len(covered) > max_spanning_months:
                logger.warning(
                    "Keeping spanning catalog file {} for {} ({} months > max {})",
                    entry.name,
                    bar_type,
                    len(covered),
                    max_spanning_months,
                )
                continue
            missing_targets = [ym for ym in covered if ym not in targeted_months]
            if missing_targets:
                logger.warning(
                    "Keeping spanning catalog file {} for {}: uncovered month(s) {}",
                    entry.name,
                    bar_type,
                    missing_targets,
                )
                continue
            missing_raw = [ym for ym in covered if ym not in available_raw_months]
            if missing_raw:
                logger.warning(
                    "Keeping spanning catalog file {} for {}: missing audited raw file(s) for {}",
                    entry.name,
                    bar_type,
                    missing_raw,
                )
                continue
            logger.info(
                "Removing spanning catalog file {} for {} covered by targeted repair months {}",
                entry.name,
                bar_type,
                covered,
            )
            entry.unlink()
            removed.append(entry.name)
        return removed

    def transform_target_months(
        self,
        target_months: Mapping[str, Collection[tuple[int, int]]],
        *,
        timeframe: str = "1Min",
        max_workers: int = 4,
        force: bool = True,
        dry_run: bool = False,
        max_spanning_months: int = MAX_SPANNING_MONTHS_AUTO_REPAIR,
    ) -> CatalogTransformSummary:
        """Transform/audit only the exact targeted (symbol, year, month) pairs."""
        normalized: dict[str, list[tuple[int, int]]] = {}
        for sym, yms in target_months.items():
            unique_yms = sorted(set(yms))
            if unique_yms:
                normalized[sym] = unique_yms

        target_symbols = sorted(normalized.keys())
        total_months = sum(len(v) for v in normalized.values())
        summary = CatalogTransformSummary(
            catalog_path=str(self._catalog_path),
            venue=self._venue,
            timeframe=timeframe,
            dry_run=dry_run,
            symbols_total=len(target_symbols),
            months_total=total_months,
        )
        if not target_symbols:
            return summary

        audited_rows = self._bar_index_repo.get_audited(
            timeframe=timeframe,
            symbols=target_symbols,
        )
        indexed_by_key: dict[tuple[str, int, int], BarIndexRecord] = {
            (r.symbol, r.year, r.month): r for r in audited_rows
        }

        by_symbol: dict[str, list[BarIndexRecord]] = {}
        missing_by_symbol: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for sym in target_symbols:
            matched: list[BarIndexRecord] = []
            for year, month in normalized[sym]:
                rec = indexed_by_key.get((sym, year, month))
                if rec is not None:
                    matched.append(rec)
                else:
                    missing_by_symbol[sym].append((year, month))
            if matched:
                by_symbol[sym] = matched

        logger.info(
            "Starting targeted Nautilus catalog transform (dry_run={}, force={}, venue={}, timeframe={}, symbols={}, months={}, missing_audited_index={})",
            dry_run,
            force,
            self._venue,
            timeframe,
            len(target_symbols),
            total_months,
            sum(len(v) for v in missing_by_symbol.values()),
        )

        workers = max(1, max_workers)

        def _record_missing_index(sym: str) -> None:
            for year, month in missing_by_symbol.get(sym, ()):
                err = f"{sym} {year:04d}-{month:02d}: No audited raw bar_index record found"
                logger.warning("{}", err)
                summary.months_missing_raw += 1
                summary.failed_items.append(err)

        def _process(sym: str) -> SymbolTransformResult | None:
            recs = by_symbol.get(sym)
            if not recs:
                return None
            if not dry_run:
                targeted_set = set(normalized[sym])
                available_raw_months = {
                    (r.year, r.month)
                    for r in recs
                    if Path(r.file_path).is_file()
                }
                self._remove_covered_spanning_files(
                    symbol=sym,
                    timeframe=timeframe,
                    targeted_months=targeted_set,
                    available_raw_months=available_raw_months,
                    max_spanning_months=max_spanning_months,
                )
            return self.transform_symbol(
                sym,
                timeframe,
                recs,
                force=force,
                dry_run=dry_run,
            )

        def _record(idx: int, sym: str, sym_res: SymbolTransformResult | None) -> None:
            summary.symbols_processed += 1
            missing_cnt = len(missing_by_symbol.get(sym, ()))
            _record_missing_index(sym)
            if sym_res is None:
                if missing_cnt > 0:
                    summary.symbols_with_errors += 1
                return
            summary.months_transformed += sym_res.transformed
            summary.months_audited_match += sym_res.audited_match
            summary.months_replaced += sym_res.replaced
            summary.months_skipped_up_to_date += sym_res.skipped_up_to_date
            summary.months_skipped_empty += sym_res.skipped_empty
            summary.months_missing_raw += sym_res.missing_raw
            summary.months_failed += sym_res.failed
            if sym_res.failed > 0 or missing_cnt > 0:
                summary.symbols_with_errors += 1
                summary.failed_items.extend(sym_res.errors)
            logger.info(
                "[{}/{}] {} targeted transform done: transformed={}, audited_match={}, replaced={}, empty={}, missing_raw={}, failed={}",
                idx,
                len(target_symbols),
                sym,
                sym_res.transformed,
                sym_res.audited_match,
                sym_res.replaced,
                sym_res.skipped_empty,
                sym_res.missing_raw,
                sym_res.failed,
            )

        if workers == 1 or len(target_symbols) <= 1:
            for idx, sym in enumerate(target_symbols, start=1):
                try:
                    _record(idx, sym, _process(sym))
                except Exception as exc:
                    err = f"{sym}: {type(exc).__name__}: {exc}"
                    logger.error(
                        "[{}/{}] Failed targeted transform for {}: {}",
                        idx,
                        len(target_symbols),
                        sym,
                        err,
                    )
                    summary.symbols_with_errors += 1
                    summary.months_failed += len(normalized[sym])
                    summary.failed_items.append(err)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_exec:
                future_to_sym = {
                    pool_exec.submit(_process, sym): sym for sym in target_symbols
                }
                completed = 0
                for fut in concurrent.futures.as_completed(future_to_sym):
                    completed += 1
                    sym = future_to_sym[fut]
                    try:
                        _record(completed, sym, fut.result())
                    except Exception as exc:
                        err = f"{sym}: {type(exc).__name__}: {exc}"
                        logger.error(
                            "[{}/{}] Failed targeted transform for {}: {}",
                            completed,
                            len(target_symbols),
                            sym,
                            err,
                        )
                        summary.symbols_with_errors += 1
                        summary.months_failed += len(normalized[sym])
                        summary.failed_items.append(err)

        return summary


def launch_transform_background(
    extra_args: Sequence[str] = (),
    log_path: Path = Path("logs/transform_data.log"),
) -> int:
    """Spawn `python -m market_data.transformer.runner` detached in the background."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "market_data.transformer.runner", *extra_args]
    with open(log_path, "a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info(
        "Launched background Nautilus transform (pid={}, log={}, args={})",
        proc.pid,
        log_path,
        list(extra_args),
    )
    return proc.pid


def run_catalog_transform(
    *,
    catalog_path: Path | None = None,
    venue: str | None = None,
    timeframe: str | None = None,
    symbols: Sequence[str] | None = None,
    exchanges: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    max_workers: int = 4,
    limit: int | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> CatalogTransformSummary:
    """Initialize schema and run CatalogTransformRunner against configured Postgres."""
    from config import (
        DATA_AUDIT_CONFIG,
        NAUTILUS_CONFIG,
        POSTGRES_CONFIG,
        VENUE_ENV_CONFIG,
    )
    from market_data.data.repository import BarIndexRepository
    from market_data.db import DatabasePool, init_schema
    from market_data.transformer.repository import NautilusBarIndexRepository

    target_catalog = Path(catalog_path or NAUTILUS_CONFIG.catalog_path)
    target_venue = venue or VENUE_ENV_CONFIG.name
    target_timeframe = timeframe or DATA_AUDIT_CONFIG.timeframe

    pool = DatabasePool(POSTGRES_CONFIG)
    pool.open()
    try:
        init_schema(pool)
        runner = CatalogTransformRunner(
            catalog_path=target_catalog,
            venue=target_venue,
            bar_index_repo=BarIndexRepository(pool),
            nautilus_index_repo=NautilusBarIndexRepository(pool),
        )
        return runner.run(
            timeframe=target_timeframe,
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            max_workers=max_workers,
            limit=limit,
            force=force,
            dry_run=dry_run,
        )
    finally:
        pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Transform audited raw bar parquet files into the Nautilus ParquetDataCatalog, "
            "audit existing catalog bars by count and first/last timestamp, and record results in Postgres."
        )
    )
    parser.add_argument(
        "--catalog-path",
        help="Override target Nautilus catalog directory (default from env/config.toml [nautilus].catalog_path).",
    )
    parser.add_argument(
        "--venue",
        help="Override Nautilus venue name (default from env/config.toml [venue].name).",
    )
    parser.add_argument(
        "--timeframe",
        help="Target raw bar timeframe (default from env/config.toml [market-data.audit].timeframe).",
    )
    parser.add_argument("--symbols", nargs="+", help="Explicit list of symbols to transform.")
    parser.add_argument(
        "--exchanges",
        nargs="+",
        help="Filter audited symbols by exchange (e.g. AMEX NASDAQ NYSE).",
    )
    parser.add_argument(
        "--statuses",
        nargs="+",
        help="Filter audited symbols by asset status (e.g. active inactive).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent worker threads (each operates on disjoint symbol dirs; default: 4).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of symbols processed (useful for smoke testing).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-audit all audited months ignoring prior source_audited_at skip check.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Audit and report without deleting/writing catalog files or updating Postgres.",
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
        default="logs/transform_data.log",
        help="Log file path when running with --background (default: logs/transform_data.log).",
    )
    args = parser.parse_args(argv)

    if args.background:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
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
        pid = launch_transform_background(
            extra_args=forwarded,
            log_path=Path(args.log_file),
        )
        print(f"Background transform started (pid={pid}, log={args.log_file})")
        return 0

    summary = run_catalog_transform(
        catalog_path=Path(args.catalog_path) if args.catalog_path else None,
        venue=args.venue,
        timeframe=args.timeframe,
        symbols=args.symbols,
        exchanges=args.exchanges,
        statuses=args.statuses,
        max_workers=args.workers,
        limit=args.limit,
        force=args.force,
        dry_run=args.dry_run,
    )
    print(summary.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
