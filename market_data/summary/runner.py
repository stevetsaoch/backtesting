from __future__ import annotations

import argparse
import calendar as py_calendar
import datetime
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
from loguru import logger

from market_data.schemas import (
    BarIndexRecord,
    MarketCalendarFields,
    MonthSummaryResult,
    SummaryIndexRecord,
    SummaryRunReport,
)
from market_data.summary.bar_aggregator import (
    JOB_BAR_1DAY_ET,
    JOB_BAR_1HOUR_ET,
    ETBarSummaryBundle,
    build_calendar_month_segments,
    et_month_bounds,
)
from market_data.summary.protocol import (
    MonthSummaryContext,
    MultiOutputSummaryJob,
    SummaryJob,
    SummaryJobOutput,
    write_parquet_atomic,
)

DEFAULT_SUMMARY_JOBS: tuple[str, ...] = (JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET)
_CALENDAR_BUFFER_DAYS = 14


def _extract_symbol_row_counts(output: SummaryJobOutput) -> tuple[tuple[str, int], ...]:
    if output.symbol_row_counts:
        return output.symbol_row_counts
    if output.row_count == 0 or "symbol" not in output.table.column_names:
        return ()
    sym_arr = output.table["symbol"].to_numpy(zero_copy_only=False)
    uniq_syms, uniq_cnts = np.unique(sym_arr, return_counts=True)
    return tuple(
        (str(sym), int(cnt))
        for sym, cnt in zip(uniq_syms, uniq_cnts, strict=True)
    )


class RawBarIndexReader(Protocol):
    def get_audited(
        self,
        *,
        timeframe: str | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[BarIndexRecord]: ...


class CalendarRangeReader(Protocol):
    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[MarketCalendarFields]: ...


class SummaryIndexStore(Protocol):
    def get_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str] | None = None,
    ) -> dict[str, SummaryIndexRecord]: ...

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None: ...


class _NoOpSummaryIndexStore:
    """Inert store used when writing to a custom ``--summary-dir`` outside Postgres tracking."""

    def get_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str] | None = None,
    ) -> dict[str, SummaryIndexRecord]:
        return {}

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        return None


def _prev_ym(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _next_ym(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _month_utc_bounds(year: int, month: int) -> tuple[datetime.datetime, datetime.datetime]:
    start = datetime.datetime(year, month, 1)
    ny, nm = _next_ym(year, month)
    end = datetime.datetime(ny, nm, 1)
    return start, end


def parse_year_month(value: str) -> tuple[int, int]:
    """Parse ``YYYY-MM`` into a validated ``(year, month)`` tuple."""
    parts = value.strip().split("-")
    if len(parts) != 2:
        raise ValueError(f"Expected YYYY-MM format, got: {value!r}")
    year = int(parts[0])
    month = int(parts[1])
    if month < 1 or month > 12:
        raise ValueError(f"Month must be between 1 and 12, got: {value!r}")
    return year, month


def _compute_source_watermark(
    records: Sequence[BarIndexRecord],
) -> tuple[int, datetime.datetime | None]:
    count = len(records)
    audited_times = [r.audited_at for r in records if r.audited_at is not None]
    max_audited = max(audited_times) if audited_times else None
    return count, max_audited


def _is_up_to_date(
    existing: SummaryIndexRecord | None,
    *,
    source_file_count: int,
    source_max_audited_at: datetime.datetime | None,
) -> bool:
    if existing is None:
        return False
    if existing.source_file_count != source_file_count:
        return False
    if source_max_audited_at is not None:
        if (
            existing.source_max_audited_at is None
            or source_max_audited_at > existing.source_max_audited_at
        ):
            return False
    elif existing.source_max_audited_at is not None:
        return False
    if not Path(existing.output_file_path).is_file():
        return False
    return True


class MarketDataSummaryRunner:
    """Orchestrates incremental monthly market_data summary jobs."""

    def __init__(
        self,
        *,
        summary_dir: Path,
        bar_index_repo: RawBarIndexReader,
        calendar_repo: CalendarRangeReader,
        summary_index_repo: SummaryIndexStore,
        source_timeframe: str = "1Min",
        bundles: Sequence[MultiOutputSummaryJob] | None = None,
        jobs: Sequence[SummaryJob] | None = None,
        index_tracking_enabled: bool = True,
        now_fn: Callable[[], datetime.datetime] = datetime.datetime.now,
    ) -> None:
        self._summary_dir = Path(summary_dir)
        self._bar_index_repo = bar_index_repo
        self._calendar_repo = calendar_repo
        self._summary_index_repo = summary_index_repo
        self._source_timeframe = source_timeframe
        self._index_tracking_enabled = index_tracking_enabled
        self._now_fn = now_fn

        self._bundles: dict[str, MultiOutputSummaryJob] = {}
        self._standalone_jobs: dict[str, SummaryJob] = {}

        effective_bundles: Sequence[MultiOutputSummaryJob] = (
            bundles
            if bundles is not None
            else (ETBarSummaryBundle(source_timeframe=source_timeframe),)
        )
        for bundle in effective_bundles:
            for jname in bundle.job_names:
                if jname in self._bundles or jname in self._standalone_jobs:
                    raise ValueError(f"Duplicate summary job registration: {jname!r}")
                self._bundles[jname] = bundle

        if jobs is not None:
            for job in jobs:
                if job.name in self._bundles or job.name in self._standalone_jobs:
                    raise ValueError(f"Duplicate summary job registration: {job.name!r}")
                self._standalone_jobs[job.name] = job

    @property
    def registered_jobs(self) -> tuple[str, ...]:
        return tuple(list(self._bundles.keys()) + list(self._standalone_jobs.keys()))

    def _resolve_requested_jobs(
        self, job_names: Sequence[str] | None
    ) -> tuple[str, ...]:
        names = tuple(job_names) if job_names is not None else DEFAULT_SUMMARY_JOBS
        if not names:
            raise ValueError("At least one summary job must be requested.")
        deduped: list[str] = []
        seen: set[str] = set()
        for name in names:
            if name not in self._bundles and name not in self._standalone_jobs:
                raise ValueError(
                    f"Unknown summary job {name!r}. Registered jobs: {self.registered_jobs}"
                )
            if name not in seen:
                deduped.append(name)
                seen.add(name)
        return tuple(deduped)

    def _output_path(self, timeframe: str, year: int, month: int) -> Path:
        return self._summary_dir / timeframe / f"{year:04d}-{month:02d}.parquet"

    def run_month(
        self,
        *,
        year: int,
        month: int,
        job_names: Sequence[str],
        primary_records: Sequence[BarIndexRecord],
        prev_records: Sequence[BarIndexRecord],
        next_records: Sequence[BarIndexRecord],
        calendar_days: Sequence[MarketCalendarFields],
        is_subset: bool = False,
        max_workers: int = 4,
        force: bool = False,
        dry_run: bool = False,
    ) -> list[MonthSummaryResult]:
        resolved_jobs = self._resolve_requested_jobs(job_names)
        segments = build_calendar_month_segments(year, month, calendar_days)

        # Determine which source records actually contribute to this ET month's UTC window.
        contributing: list[BarIndexRecord] = list(primary_records)
        if segments is not None:
            m_start_utc, m_end_utc = _month_utc_bounds(year, month)
            if segments.window_start_utc < m_start_utc:
                contributing.extend(prev_records)
            if segments.window_end_utc > m_end_utc:
                contributing.extend(next_records)

        source_file_count, source_max_audited_at = _compute_source_watermark(contributing)
        candidate_symbol_count = len({r.symbol for r in contributing})

        existing_by_job = self._summary_index_repo.get_by_month(
            year, month, timeframes=resolved_jobs
        )

        results: list[MonthSummaryResult] = []
        pending_jobs: list[str] = []
        for jname in resolved_jobs:
            existing = existing_by_job.get(jname)
            if is_subset:
                if (
                    existing is not None
                    and existing.symbol_count > candidate_symbol_count
                    and not force
                ):
                    logger.warning(
                        "Skipping protected month {} {:04d}-{:02d} during subset run "
                        "(existing symbol_count={} > subset symbol_count={}; pass --force, "
                        "--dry-run, or a custom --summary-dir to override).",
                        jname,
                        year,
                        month,
                        existing.symbol_count,
                        candidate_symbol_count,
                    )
                    results.append(
                        MonthSummaryResult(
                            timeframe=jname,
                            year=year,
                            month=month,
                            status="skipped_protected",
                            started_at_et=existing.started_at_et,
                            ended_at_et=existing.ended_at_et,
                            started_at_utc=existing.started_at_utc,
                            ended_at_utc=existing.ended_at_utc,
                            output_file_path=existing.output_file_path,
                            source_file_count=existing.source_file_count,
                            row_count=existing.row_count,
                            symbol_count=existing.symbol_count,
                        )
                    )
                    continue
                pending_jobs.append(jname)
                continue

            if not force and _is_up_to_date(
                existing,
                source_file_count=source_file_count,
                source_max_audited_at=source_max_audited_at,
            ):
                results.append(
                    MonthSummaryResult(
                        timeframe=jname,
                        year=year,
                        month=month,
                        status="skipped_up_to_date",
                        started_at_et=existing.started_at_et if existing else None,
                        ended_at_et=existing.ended_at_et if existing else None,
                        started_at_utc=existing.started_at_utc if existing else None,
                        ended_at_utc=existing.ended_at_utc if existing else None,
                        output_file_path=existing.output_file_path if existing else None,
                        source_file_count=source_file_count,
                        row_count=existing.row_count if existing else 0,
                        symbol_count=existing.symbol_count if existing else 0,
                    )
                )
            else:
                pending_jobs.append(jname)

        if not pending_jobs:
            return results

        context = MonthSummaryContext(
            year=year,
            month=month,
            source_timeframe=self._source_timeframe,
            primary_records=tuple(primary_records),
            prev_records=tuple(prev_records),
            next_records=tuple(next_records),
            calendar_days=tuple(calendar_days),
            max_workers=max_workers,
        )

        # Group pending jobs by bundle instance so bundled jobs share a single read pass.
        bundle_groups: dict[int, tuple[MultiOutputSummaryJob, list[str]]] = {}
        standalone_pending: list[SummaryJob] = []
        for jname in pending_jobs:
            if jname in self._bundles:
                bundle = self._bundles[jname]
                bid = id(bundle)
                if bid not in bundle_groups:
                    bundle_groups[bid] = (bundle, [])
                bundle_groups[bid][1].append(jname)
            else:
                standalone_pending.append(self._standalone_jobs[jname])

        for bundle, target_names in bundle_groups.values():
            try:
                outputs = bundle.run_month_batch(context, target_names)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "Summary bundle failed for {:04d}-{:02d} jobs={}: {}",
                    year,
                    month,
                    target_names,
                    err_msg,
                )
                for jname in target_names:
                    results.append(
                        MonthSummaryResult(
                            timeframe=jname,
                            year=year,
                            month=month,
                            status="failed",
                            source_file_count=source_file_count,
                            error_message=err_msg,
                        )
                    )
                continue

            for jname in target_names:
                out = outputs[jname]
                results.append(
                    self._persist_job_output(
                        out,
                        year=year,
                        month=month,
                        source_file_count=source_file_count,
                        source_max_audited_at=source_max_audited_at,
                        dry_run=dry_run,
                    )
                )

        for job in standalone_pending:
            try:
                out = job.run_month(context)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "Summary job {} failed for {:04d}-{:02d}: {}",
                    job.name,
                    year,
                    month,
                    err_msg,
                )
                results.append(
                    MonthSummaryResult(
                        timeframe=job.name,
                        year=year,
                        month=month,
                        status="failed",
                        source_file_count=source_file_count,
                        error_message=err_msg,
                    )
                )
                continue

            results.append(
                self._persist_job_output(
                    out,
                    year=year,
                    month=month,
                    source_file_count=source_file_count,
                    source_max_audited_at=source_max_audited_at,
                    dry_run=dry_run,
                )
            )

        return results

    def _persist_job_output(
        self,
        output: SummaryJobOutput,
        *,
        year: int,
        month: int,
        source_file_count: int,
        source_max_audited_at: datetime.datetime | None,
        dry_run: bool,
    ) -> MonthSummaryResult:
        if output.row_count == 0:
            return MonthSummaryResult(
                timeframe=output.timeframe,
                year=year,
                month=month,
                status="skipped_empty",
                source_file_count=source_file_count,
            )

        now = self._now_fn()
        default_s_et, default_e_et, default_s_utc, default_e_utc = et_month_bounds(
            year, month
        )
        started_at_et = output.started_at_et or default_s_et
        ended_at_et = output.ended_at_et or default_e_et
        started_at_utc = output.started_at_utc or default_s_utc
        ended_at_utc = output.ended_at_utc or default_e_utc
        symbol_row_counts = _extract_symbol_row_counts(output)

        out_path = self._output_path(output.timeframe, year, month)
        if not dry_run:
            write_parquet_atomic(output.table, out_path)
            self._summary_index_repo.upsert(
                SummaryIndexRecord(
                    timeframe=output.timeframe,
                    source_timeframe=self._source_timeframe,
                    year=year,
                    month=month,
                    started_at_et=started_at_et,
                    ended_at_et=ended_at_et,
                    started_at_utc=started_at_utc,
                    ended_at_utc=ended_at_utc,
                    output_file_path=str(out_path),
                    source_file_count=source_file_count,
                    source_max_audited_at=source_max_audited_at,
                    row_count=output.row_count,
                    symbol_count=output.symbol_count,
                    built_at=now,
                    updated_at=now,
                ),
                symbol_row_counts=symbol_row_counts,
            )

        return MonthSummaryResult(
            timeframe=output.timeframe,
            year=year,
            month=month,
            status="built",
            started_at_et=started_at_et,
            ended_at_et=ended_at_et,
            started_at_utc=started_at_utc,
            ended_at_utc=ended_at_utc,
            output_file_path=str(out_path),
            source_file_count=source_file_count,
            row_count=output.row_count,
            symbol_count=output.symbol_count,
        )

    def run(
        self,
        *,
        job_names: Sequence[str] | None = None,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        max_workers: int = 4,
        force: bool = False,
        dry_run: bool = False,
    ) -> SummaryRunReport:
        resolved_jobs = self._resolve_requested_jobs(job_names)
        is_subset = bool(symbols or exchanges or statuses)
        if is_subset and not dry_run and self._index_tracking_enabled:
            logger.warning(
                "Running subset summary filter without --dry-run or custom --summary-dir; "
                "months with a larger existing symbol_count will be protected unless --force is set."
            )

        audited_rows = self._bar_index_repo.get_audited(
            timeframe=self._source_timeframe,
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
        )

        by_ym: dict[tuple[int, int], list[BarIndexRecord]] = defaultdict(list)
        for rec in audited_rows:
            by_ym[(rec.year, rec.month)].append(rec)

        all_yms = sorted(by_ym.keys())
        target_yms = [
            ym
            for ym in all_yms
            if (start_ym is None or ym >= start_ym)
            and (end_ym is None or ym <= end_ym)
        ]

        report = SummaryRunReport(
            summary_dir=str(self._summary_dir),
            source_timeframe=self._source_timeframe,
            jobs=list(resolved_jobs),
            dry_run=dry_run,
            index_tracking_enabled=self._index_tracking_enabled,
            months_total=len(target_yms) * len(resolved_jobs),
        )
        if not target_yms:
            logger.info("No audited {} months matched for summary.", self._source_timeframe)
            return report

        min_y, min_m = target_yms[0]
        max_y, max_m = target_yms[-1]
        cal_start = datetime.date(min_y, min_m, 1) - datetime.timedelta(
            days=_CALENDAR_BUFFER_DAYS
        )
        last_dom = py_calendar.monthrange(max_y, max_m)[1]
        cal_end = datetime.date(max_y, max_m, last_dom) + datetime.timedelta(
            days=_CALENDAR_BUFFER_DAYS
        )
        all_calendar = self._calendar_repo.get_range(cal_start, cal_end)

        for idx, (year, month) in enumerate(target_yms, start=1):
            month_start_d = datetime.date(year, month, 1) - datetime.timedelta(
                days=_CALENDAR_BUFFER_DAYS
            )
            month_last_dom = py_calendar.monthrange(year, month)[1]
            month_end_d = datetime.date(year, month, month_last_dom) + datetime.timedelta(
                days=_CALENDAR_BUFFER_DAYS
            )
            month_cal = [
                c for c in all_calendar if month_start_d <= c.date <= month_end_d
            ]

            prev_key = _prev_ym(year, month)
            next_key = _next_ym(year, month)

            month_results = self.run_month(
                year=year,
                month=month,
                job_names=resolved_jobs,
                primary_records=by_ym.get((year, month), ()),
                prev_records=by_ym.get(prev_key, ()),
                next_records=by_ym.get(next_key, ()),
                calendar_days=month_cal,
                is_subset=is_subset,
                max_workers=max_workers,
                force=force,
                dry_run=dry_run,
            )

            for res in month_results:
                if res.status == "built":
                    report.months_built += 1
                    logger.info(
                        "[{}/{}] Built {} {:04d}-{:02d}: rows={} symbols={} files={} et=[{}, {}] utc=[{}, {}]",
                        idx,
                        len(target_yms),
                        res.timeframe,
                        year,
                        month,
                        res.row_count,
                        res.symbol_count,
                        res.source_file_count,
                        res.started_at_et,
                        res.ended_at_et,
                        res.started_at_utc,
                        res.ended_at_utc,
                    )
                elif res.status == "skipped_up_to_date":
                    report.months_skipped_up_to_date += 1
                elif res.status == "skipped_protected":
                    report.months_skipped_protected += 1
                elif res.status == "skipped_empty":
                    report.months_skipped_empty += 1
                elif res.status == "failed":
                    report.months_failed += 1
                    report.failed_items.append(
                        f"{res.timeframe} {year:04d}-{month:02d}: {res.error_message}"
                    )

        return report


def run_market_data_summary(
    *,
    db: object | None = None,
    summary_dir: Path | None = None,
    job_names: Sequence[str] | None = None,
    source_timeframe: str = "1Min",
    start_ym: tuple[int, int] | None = None,
    end_ym: tuple[int, int] | None = None,
    symbols: Sequence[str] | None = None,
    exchanges: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    max_workers: int = 4,
    force: bool = False,
    dry_run: bool = False,
) -> SummaryRunReport:
    """Run registered market_data summary jobs against Postgres and disk storage."""
    from config import MARKET_DATA_CONFIG, POSTGRES_CONFIG
    from market_data.calendar.repository import MarketCalendarRepository
    from market_data.data.repository import BarIndexRepository
    from market_data.db import DatabasePool, init_schema
    from market_data.summary.repository import SummaryIndexRepository

    default_dir = MARKET_DATA_CONFIG.resolved_summary_directory
    target_dir = Path(summary_dir) if summary_dir is not None else default_dir
    index_tracking_enabled = target_dir.resolve() == default_dir.resolve()

    owns_pool = db is None
    pool: DatabasePool
    if db is None:
        pool = DatabasePool(POSTGRES_CONFIG)
        pool.open()
    else:
        if not isinstance(db, DatabasePool):
            raise TypeError(f"Expected DatabasePool, got {type(db).__name__}")
        pool = db

    try:
        index_store: SummaryIndexStore
        if index_tracking_enabled:
            init_schema(pool)
            index_store = SummaryIndexRepository(pool)
        else:
            logger.info(
                "Custom --summary-dir ({}) differs from configured default ({}); "
                "skipping Postgres market_data.summary_index / summary_symbols reads and writes.",
                target_dir,
                default_dir,
            )
            index_store = _NoOpSummaryIndexStore()

        runner = MarketDataSummaryRunner(
            summary_dir=target_dir,
            bar_index_repo=BarIndexRepository(pool),
            calendar_repo=MarketCalendarRepository(pool),
            summary_index_repo=index_store,
            source_timeframe=source_timeframe,
            index_tracking_enabled=index_tracking_enabled,
        )
        return runner.run(
            job_names=job_names,
            start_ym=start_ym,
            end_ym=end_ym,
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            max_workers=max_workers,
            force=force,
            dry_run=dry_run,
        )
    finally:
        if owns_pool:
            pool.close()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Build incremental monthly market_data Parquet summaries "
            "(default: 1Hour and 1Day ET bars from audited 1Min data)."
        )
    )
    parser.add_argument(
        "--jobs",
        nargs="+",
        default=list(DEFAULT_SUMMARY_JOBS),
        help=f"Summary timeframe/job names to run (default: {' '.join(DEFAULT_SUMMARY_JOBS)}).",
    )
    parser.add_argument(
        "--timeframe",
        default="1Min",
        help="Source bar timeframe in market_data.bar_index (default: 1Min).",
    )
    parser.add_argument(
        "--summary-dir",
        type=Path,
        default=None,
        help=(
            "Override output summary directory (defaults to MARKET_DATA_CONFIG.resolved_summary_directory; "
            "using a custom directory skips Postgres summary_index tracking)."
        ),
    )
    parser.add_argument(
        "--start-ym",
        type=str,
        default=None,
        help="Inclusive start month in YYYY-MM format.",
    )
    parser.add_argument(
        "--end-ym",
        type=str,
        default=None,
        help="Inclusive end month in YYYY-MM format.",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Optional symbol subset filter (protects months with a larger existing symbol_count unless --force).",
    )
    parser.add_argument(
        "--exchanges",
        nargs="+",
        default=None,
        help="Optional exchange subset filter (e.g. AMEX NASDAQ NYSE).",
    )
    parser.add_argument(
        "--statuses",
        nargs="+",
        default=None,
        help="Optional asset status subset filter (e.g. active inactive).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Worker threads for parallel symbol reads within each month (default: 4).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rebuild target months even if summary_index indicates they are up-to-date or have more symbols.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute summaries without writing Parquet files or updating Postgres.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    start_ym = parse_year_month(args.start_ym) if args.start_ym else None
    end_ym = parse_year_month(args.end_ym) if args.end_ym else None
    if start_ym is not None and end_ym is not None and start_ym > end_ym:
        parser.error(f"--start-ym ({args.start_ym}) must be <= --end-ym ({args.end_ym})")

    report = run_market_data_summary(
        summary_dir=args.summary_dir,
        job_names=args.jobs,
        source_timeframe=args.timeframe,
        start_ym=start_ym,
        end_ym=end_ym,
        symbols=args.symbols,
        exchanges=args.exchanges,
        statuses=args.statuses,
        max_workers=args.workers,
        force=args.force,
        dry_run=args.dry_run,
    )
    logger.info("Summary run complete: {}", report.model_dump_json())
    print(report.model_dump_json(indent=2))
    return 1 if report.months_failed > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
