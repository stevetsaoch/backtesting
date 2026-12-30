from __future__ import annotations

import argparse
import calendar as py_calendar
import datetime
import inspect
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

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
    MarketBarSummaryBundle,
    build_calendar_month_segments,
    build_calendar_week_segments,
    local_month_bounds,
)
from market_data.summary.protocol import (
    MonthSummaryContext,
    MultiOutputSummaryJob,
    SummaryJob,
    SummaryJobOutput,
    write_parquet_atomic,
)
from market_data.summary.timeframes import (
    RAW_TO_SUMMARY_TIMEFRAMES,
    RawTimeframe,
    SummaryAssignment,
    normalize_raw_timeframe,
    resolve_summary_assignments,
    validate_summary_assignment,
)
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
    timezone_to_slug,
)
from schemas import SummaryConfig

DEFAULT_SUMMARY_JOBS: tuple[str, ...] = (JOB_BAR_1HOUR_ET, JOB_BAR_1DAY_ET)
_CALENDAR_BUFFER_DAYS = 14


@dataclass(frozen=True)
class ResolvedSummaryPlan:
    """Validated timezone and raw-to-summary assignment plan for a summary run."""

    market_timezone: str
    timezone_slug: str
    assignments: tuple[SummaryAssignment, ...]


def parse_assign_spec(spec: str) -> SummaryAssignment:
    """Parse a CLI ``--assign SOURCE=TARGET1,TARGET2`` specification."""
    if "=" not in spec:
        raise ValueError(
            f"Invalid --assign value {spec!r}; expected 'SOURCE=TARGET1,TARGET2' "
            "(e.g. '1Min=5Min,1Hour,1Day')."
        )
    raw_source, raw_targets_str = spec.split("=", 1)
    raw_source = raw_source.strip()
    if not raw_source:
        raise ValueError(
            f"Invalid --assign value {spec!r}; source timeframe before '=' must not be empty."
        )
    raw_targets = [part.strip() for part in raw_targets_str.split(",") if part.strip()]
    if not raw_targets:
        raise ValueError(
            f"Invalid --assign value {spec!r}; at least one comma-separated target timeframe "
            "is required after '='."
        )
    return validate_summary_assignment(raw_source, raw_targets)


def resolve_cli_summary_plan(
    *,
    timezone: str | None = None,
    assign: Sequence[str] | None = None,
    timeframe: str | None = None,
    jobs: Sequence[str] | None = None,
    summary_config: SummaryConfig | None = None,
) -> ResolvedSummaryPlan:
    """Resolve CLI flags and ``SummaryConfig`` into a validated ``ResolvedSummaryPlan``."""
    cfg = summary_config if summary_config is not None else SummaryConfig()
    effective_tz = normalize_market_timezone(
        timezone if timezone is not None else cfg.market_timezone
    )
    tz_slug = timezone_to_slug(effective_tz)

    has_assign = bool(assign)
    has_legacy = timeframe is not None or jobs is not None
    if has_assign and has_legacy:
        raise ValueError(
            "Cannot combine --assign with legacy --timeframe or --jobs flags; "
            "use either --assign or --timeframe/--jobs."
        )

    if has_assign and assign is not None:
        raw_mapping: dict[RawTimeframe, list[str]] = {}
        for spec in assign:
            parsed = parse_assign_spec(spec)
            if parsed.source_timeframe in raw_mapping:
                raise ValueError(
                    f"Duplicate --assign entry for raw source {parsed.source_timeframe!r}."
                )
            raw_mapping[parsed.source_timeframe] = list(parsed.target_timeframes)
        resolved = resolve_summary_assignments(raw_mapping)
    elif has_legacy:
        src = normalize_raw_timeframe(timeframe if timeframe is not None else "1Min")
        targets = list(jobs) if jobs is not None else list(DEFAULT_SUMMARY_JOBS)
        resolved = resolve_summary_assignments({src: targets})
    else:
        resolved = cfg.iter_assignments()

    return ResolvedSummaryPlan(
        market_timezone=effective_tz,
        timezone_slug=tz_slug,
        assignments=resolved,
    )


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
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> dict[str, SummaryIndexRecord]:
        return {}

    def upsert(
        self,
        record: SummaryIndexRecord,
        *,
        symbol_row_counts: Sequence[tuple[str, int]] | None = None,
    ) -> None:
        return None


def _supports_kwarg(fn: object, kwarg_name: str) -> bool:
    sig = inspect.signature(cast(Callable[..., object], fn))
    return kwarg_name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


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
    """Orchestrates incremental multi-source, multi-timezone monthly market_data summary jobs."""

    def __init__(
        self,
        *,
        summary_dir: Path,
        bar_index_repo: RawBarIndexReader,
        calendar_repo: CalendarRangeReader,
        summary_index_repo: SummaryIndexStore,
        source_timeframe: str = "1Min",
        market_timezone: str = DEFAULT_MARKET_TIMEZONE,
        bundles: Sequence[MultiOutputSummaryJob] | None = None,
        jobs: Sequence[SummaryJob] | None = None,
        index_tracking_enabled: bool = True,
        now_fn: Callable[[], datetime.datetime] = datetime.datetime.now,
    ) -> None:
        self._summary_dir = Path(summary_dir)
        self._bar_index_repo = bar_index_repo
        self._calendar_repo = calendar_repo
        self._summary_index_repo = summary_index_repo
        self._market_timezone = normalize_market_timezone(market_timezone)
        self._tz_slug = timezone_to_slug(self._market_timezone)
        self._source_timeframe = source_timeframe
        self._index_tracking_enabled = index_tracking_enabled
        self._now_fn = now_fn
        self._cal_supports_tz = _supports_kwarg(calendar_repo.get_range, "timezone")
        self._idx_supports_tz = _supports_kwarg(
            summary_index_repo.get_by_month, "timezone"
        )

        self._bundles: dict[str, MultiOutputSummaryJob] = {}
        self._standalone_jobs: dict[str, SummaryJob] = {}

        effective_bundles: Sequence[MultiOutputSummaryJob]
        if bundles is not None:
            effective_bundles = bundles
        else:
            norm_src = normalize_raw_timeframe(source_timeframe)
            allowed_targets = RAW_TO_SUMMARY_TIMEFRAMES[norm_src]
            if not allowed_targets:
                raise ValueError(
                    f"Raw source {norm_src!r} does not support any summary timeframes."
                )
            effective_bundles = (
                MarketBarSummaryBundle(
                    source_timeframe=norm_src,
                    target_timeframes=allowed_targets,
                    market_timezone=self._market_timezone,
                ),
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
    def market_timezone(self) -> str:
        return self._market_timezone

    @property
    def timezone_slug(self) -> str:
        return self._tz_slug

    @property
    def registered_jobs(self) -> tuple[str, ...]:
        return tuple(list(self._bundles.keys()) + list(self._standalone_jobs.keys()))

    def _get_calendar_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[MarketCalendarFields]:
        if self._cal_supports_tz:
            return self._calendar_repo.get_range(
                start_date, end_date, timezone=self._market_timezone  # type: ignore[call-arg]
            )
        return [
            c
            for c in self._calendar_repo.get_range(start_date, end_date)
            if normalize_market_timezone(c.timezone) == self._market_timezone
        ]

    def _get_existing_by_month(
        self,
        year: int,
        month: int,
        *,
        timeframes: Sequence[str],
    ) -> dict[str, SummaryIndexRecord]:
        if self._idx_supports_tz:
            return self._summary_index_repo.get_by_month(
                year,
                month,
                timeframes=timeframes,
                timezone=self._market_timezone,  # type: ignore[call-arg]
            )
        return self._summary_index_repo.get_by_month(
            year, month, timeframes=timeframes
        )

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
        return (
            self._summary_dir
            / self._tz_slug
            / timeframe
            / f"{year:04d}-{month:02d}.parquet"
        )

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
        source_timeframe: str | None = None,
        bundle_override: MultiOutputSummaryJob | None = None,
        is_subset: bool = False,
        max_workers: int = 4,
        force: bool = False,
        dry_run: bool = False,
    ) -> list[MonthSummaryResult]:
        eff_source_tf = (
            source_timeframe if source_timeframe is not None else self._source_timeframe
        )
        if bundle_override is not None:
            resolved_jobs = tuple(dict.fromkeys(job_names))
        else:
            resolved_jobs = self._resolve_requested_jobs(job_names)

        segments = build_calendar_month_segments(
            year, month, calendar_days, market_timezone=self._market_timezone
        )
        m_start_utc, m_end_utc = _month_utc_bounds(year, month)

        # Standard contributing records for non-weekly timeframes.
        std_contributing: list[BarIndexRecord] = list(primary_records)
        if segments is not None:
            if segments.window_start_utc < m_start_utc:
                std_contributing.extend(prev_records)
            if segments.window_end_utc > m_end_utc:
                std_contributing.extend(next_records)
        std_file_count, std_max_audited = _compute_source_watermark(std_contributing)
        std_cand_syms = len({r.symbol for r in std_contributing})

        # Weekly contributing records may additionally depend on prev_records for cross-month weeks.
        week_file_count = std_file_count
        week_max_audited = std_max_audited
        week_cand_syms = std_cand_syms
        if "1Week" in resolved_jobs:
            week_segments, _weeks = build_calendar_week_segments(
                year, month, calendar_days, market_timezone=self._market_timezone
            )
            week_contributing: list[BarIndexRecord] = list(primary_records)
            if week_segments is not None:
                if week_segments.window_start_utc < m_start_utc:
                    week_contributing.extend(prev_records)
                if week_segments.window_end_utc > m_end_utc:
                    week_contributing.extend(next_records)
            week_file_count, week_max_audited = _compute_source_watermark(
                week_contributing
            )
            week_cand_syms = len({r.symbol for r in week_contributing})

        def _watermark_for_job(
            jname: str,
        ) -> tuple[int, datetime.datetime | None, int]:
            if jname == "1Week":
                return week_file_count, week_max_audited, week_cand_syms
            return std_file_count, std_max_audited, std_cand_syms

        existing_by_job = self._get_existing_by_month(
            year, month, timeframes=resolved_jobs
        )

        results: list[MonthSummaryResult] = []
        pending_jobs: list[str] = []
        for jname in resolved_jobs:
            existing = existing_by_job.get(jname)
            j_file_count, j_max_audited, j_cand_syms = _watermark_for_job(jname)
            if is_subset:
                if (
                    existing is not None
                    and existing.symbol_count > j_cand_syms
                    and not force
                ):
                    logger.warning(
                        "Skipping protected month {} ({}) {:04d}-{:02d} during subset run "
                        "(existing symbol_count={} > subset symbol_count={}; pass --force, "
                        "--dry-run, or a custom --summary-dir to override).",
                        jname,
                        self._market_timezone,
                        year,
                        month,
                        existing.symbol_count,
                        j_cand_syms,
                    )
                    results.append(
                        MonthSummaryResult(
                            timezone=self._market_timezone,
                            timeframe=jname,
                            year=year,
                            month=month,
                            status="skipped_protected",
                            started_at_local=existing.started_at_local,
                            ended_at_local=existing.ended_at_local,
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
                source_file_count=j_file_count,
                source_max_audited_at=j_max_audited,
            ):
                results.append(
                    MonthSummaryResult(
                        timezone=self._market_timezone,
                        timeframe=jname,
                        year=year,
                        month=month,
                        status="skipped_up_to_date",
                        started_at_local=existing.started_at_local if existing else None,
                        ended_at_local=existing.ended_at_local if existing else None,
                        started_at_utc=existing.started_at_utc if existing else None,
                        ended_at_utc=existing.ended_at_utc if existing else None,
                        output_file_path=existing.output_file_path if existing else None,
                        source_file_count=j_file_count,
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
            source_timeframe=eff_source_tf,
            primary_records=tuple(primary_records),
            prev_records=tuple(prev_records),
            next_records=tuple(next_records),
            calendar_days=tuple(calendar_days),
            market_timezone=self._market_timezone,
            max_workers=max_workers,
        )

        # Group pending jobs by bundle instance so bundled jobs share a single read pass.
        bundle_groups: dict[int, tuple[MultiOutputSummaryJob, list[str]]] = {}
        standalone_pending: list[SummaryJob] = []
        if bundle_override is not None:
            bundle_groups[id(bundle_override)] = (bundle_override, list(pending_jobs))
        else:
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
                    "Summary bundle failed for {:04d}-{:02d} tz={} jobs={}: {}",
                    year,
                    month,
                    self._market_timezone,
                    target_names,
                    err_msg,
                )
                for jname in target_names:
                    j_file_count, _, _ = _watermark_for_job(jname)
                    results.append(
                        MonthSummaryResult(
                            timezone=self._market_timezone,
                            timeframe=jname,
                            year=year,
                            month=month,
                            status="failed",
                            source_file_count=j_file_count,
                            error_message=err_msg,
                        )
                    )
                continue

            for jname in target_names:
                out = outputs[jname]
                j_file_count, j_max_audited, _ = _watermark_for_job(jname)
                results.append(
                    self._persist_job_output(
                        out,
                        year=year,
                        month=month,
                        source_timeframe=eff_source_tf,
                        source_file_count=j_file_count,
                        source_max_audited_at=j_max_audited,
                        dry_run=dry_run,
                    )
                )

        for job in standalone_pending:
            j_file_count, j_max_audited, _ = _watermark_for_job(job.name)
            try:
                out = job.run_month(context)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "Summary job {} failed for {:04d}-{:02d} tz={}: {}",
                    job.name,
                    year,
                    month,
                    self._market_timezone,
                    err_msg,
                )
                results.append(
                    MonthSummaryResult(
                        timezone=self._market_timezone,
                        timeframe=job.name,
                        year=year,
                        month=month,
                        status="failed",
                        source_file_count=j_file_count,
                        error_message=err_msg,
                    )
                )
                continue

            results.append(
                self._persist_job_output(
                    out,
                    year=year,
                    month=month,
                    source_timeframe=eff_source_tf,
                    source_file_count=j_file_count,
                    source_max_audited_at=j_max_audited,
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
        source_timeframe: str,
        source_file_count: int,
        source_max_audited_at: datetime.datetime | None,
        dry_run: bool,
    ) -> MonthSummaryResult:
        if output.row_count == 0:
            return MonthSummaryResult(
                timezone=self._market_timezone,
                timeframe=output.timeframe,
                year=year,
                month=month,
                status="skipped_empty",
                source_file_count=source_file_count,
            )

        now = self._now_fn()
        default_s_local, default_e_local, default_s_utc, default_e_utc = (
            local_month_bounds(year, month, self._market_timezone)
        )
        started_at_local = output.started_at_local or default_s_local
        ended_at_local = output.ended_at_local or default_e_local
        started_at_utc = output.started_at_utc or default_s_utc
        ended_at_utc = output.ended_at_utc or default_e_utc
        symbol_row_counts = _extract_symbol_row_counts(output)

        out_path = self._output_path(output.timeframe, year, month)
        if not dry_run:
            write_parquet_atomic(output.table, out_path)
            self._summary_index_repo.upsert(
                SummaryIndexRecord(
                    timezone=self._market_timezone,
                    timeframe=output.timeframe,
                    source_timeframe=source_timeframe,
                    year=year,
                    month=month,
                    started_at_local=started_at_local,
                    ended_at_local=ended_at_local,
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
            timezone=self._market_timezone,
            timeframe=output.timeframe,
            year=year,
            month=month,
            status="built",
            started_at_local=started_at_local,
            ended_at_local=ended_at_local,
            started_at_utc=started_at_utc,
            ended_at_utc=ended_at_utc,
            output_file_path=str(out_path),
            source_file_count=source_file_count,
            row_count=output.row_count,
            symbol_count=output.symbol_count,
        )

    def _run_source_group(
        self,
        *,
        source_timeframe: str,
        resolved_jobs: Sequence[str],
        bundle_override: MultiOutputSummaryJob | None,
        start_ym: tuple[int, int] | None,
        end_ym: tuple[int, int] | None,
        symbols: Sequence[str] | None,
        exchanges: Sequence[str] | None,
        statuses: Sequence[str] | None,
        max_workers: int,
        force: bool,
        dry_run: bool,
    ) -> SummaryRunReport:
        is_subset = bool(symbols or exchanges or statuses)
        if is_subset and not dry_run and self._index_tracking_enabled:
            logger.warning(
                "Running subset summary filter without --dry-run or custom --summary-dir; "
                "months with a larger existing symbol_count will be protected unless --force is set."
            )

        audited_rows = self._bar_index_repo.get_audited(
            timeframe=source_timeframe,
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
            timezone=self._market_timezone,
            timezone_slug=self._tz_slug,
            source_timeframe=source_timeframe,
            assignments={source_timeframe: list(resolved_jobs)},
            jobs=list(resolved_jobs),
            dry_run=dry_run,
            index_tracking_enabled=self._index_tracking_enabled,
            months_total=len(target_yms) * len(resolved_jobs),
        )
        if not target_yms:
            logger.info(
                "No audited {} months matched for summary (tz={}).",
                source_timeframe,
                self._market_timezone,
            )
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
        all_calendar = self._get_calendar_range(cal_start, cal_end)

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
                source_timeframe=source_timeframe,
                bundle_override=bundle_override,
                is_subset=is_subset,
                max_workers=max_workers,
                force=force,
                dry_run=dry_run,
            )

            for res in month_results:
                if res.status == "built":
                    report.months_built += 1
                    logger.info(
                        "[{}/{}] Built {} ({}) {:04d}-{:02d}: rows={} symbols={} files={} local=[{}, {}] utc=[{}, {}]",
                        idx,
                        len(target_yms),
                        res.timeframe,
                        self._tz_slug,
                        year,
                        month,
                        res.row_count,
                        res.symbol_count,
                        res.source_file_count,
                        res.started_at_local,
                        res.ended_at_local,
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

    def run_assignments(
        self,
        assignments: Sequence[SummaryAssignment],
        *,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        max_workers: int = 4,
        force: bool = False,
        dry_run: bool = False,
    ) -> SummaryRunReport:
        """Validate and execute one or more raw-to-summary assignments in ``self.market_timezone``."""
        if not assignments:
            raise ValueError("At least one SummaryAssignment is required.")
        validated = resolve_summary_assignments(
            {a.source_timeframe: a.target_timeframes for a in assignments}
        )

        reports: list[SummaryRunReport] = []
        for assignment in validated:
            bundle = MarketBarSummaryBundle(
                source_timeframe=assignment.source_timeframe,
                target_timeframes=assignment.target_timeframes,
                market_timezone=self._market_timezone,
            )
            reports.append(
                self._run_source_group(
                    source_timeframe=assignment.source_timeframe,
                    resolved_jobs=assignment.target_timeframes,
                    bundle_override=bundle,
                    start_ym=start_ym,
                    end_ym=end_ym,
                    symbols=symbols,
                    exchanges=exchanges,
                    statuses=statuses,
                    max_workers=max_workers,
                    force=force,
                    dry_run=dry_run,
                )
            )

        if len(reports) == 1:
            return reports[0]

        merged_jobs: list[str] = []
        merged_failed: list[str] = []
        merged_assignments: dict[str, list[str]] = {}
        for assignment, rep in zip(validated, reports, strict=True):
            merged_assignments[assignment.source_timeframe] = list(
                assignment.target_timeframes
            )
            merged_jobs.extend(rep.jobs)
            merged_failed.extend(rep.failed_items)

        return SummaryRunReport(
            summary_dir=str(self._summary_dir),
            timezone=self._market_timezone,
            timezone_slug=self._tz_slug,
            source_timeframe=",".join(a.source_timeframe for a in validated),
            assignments=merged_assignments,
            jobs=merged_jobs,
            dry_run=dry_run,
            index_tracking_enabled=self._index_tracking_enabled,
            months_total=sum(r.months_total for r in reports),
            months_built=sum(r.months_built for r in reports),
            months_skipped_up_to_date=sum(r.months_skipped_up_to_date for r in reports),
            months_skipped_protected=sum(r.months_skipped_protected for r in reports),
            months_skipped_empty=sum(r.months_skipped_empty for r in reports),
            months_failed=sum(r.months_failed for r in reports),
            failed_items=merged_failed,
        )

    def run(
        self,
        *,
        job_names: Sequence[str] | None = None,
        assignments: Sequence[SummaryAssignment] | None = None,
        start_ym: tuple[int, int] | None = None,
        end_ym: tuple[int, int] | None = None,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        max_workers: int = 4,
        force: bool = False,
        dry_run: bool = False,
    ) -> SummaryRunReport:
        if assignments is not None:
            if job_names is not None:
                raise ValueError("Cannot pass both 'assignments' and 'job_names'.")
            return self.run_assignments(
                assignments,
                start_ym=start_ym,
                end_ym=end_ym,
                symbols=symbols,
                exchanges=exchanges,
                statuses=statuses,
                max_workers=max_workers,
                force=force,
                dry_run=dry_run,
            )

        resolved_jobs = self._resolve_requested_jobs(job_names)
        return self._run_source_group(
            source_timeframe=self._source_timeframe,
            resolved_jobs=resolved_jobs,
            bundle_override=None,
            start_ym=start_ym,
            end_ym=end_ym,
            symbols=symbols,
            exchanges=exchanges,
            statuses=statuses,
            max_workers=max_workers,
            force=force,
            dry_run=dry_run,
        )


def run_market_data_summary(
    *,
    db: object | None = None,
    summary_dir: Path | None = None,
    job_names: Sequence[str] | None = None,
    source_timeframe: str | None = None,
    market_timezone: str | None = None,
    assignments: Sequence[SummaryAssignment] | None = None,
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
    from config import MARKET_DATA_CONFIG, POSTGRES_CONFIG, SUMMARY_CONFIG
    from market_data.calendar.repository import MarketCalendarRepository
    from market_data.data.repository import BarIndexRepository
    from market_data.db import DatabasePool, init_schema
    from market_data.summary.repository import SummaryIndexRepository

    if assignments is not None and (job_names is not None or source_timeframe is not None):
        raise ValueError(
            "Cannot pass 'assignments' together with 'job_names' or 'source_timeframe'."
        )

    effective_timezone = normalize_market_timezone(
        market_timezone if market_timezone is not None else SUMMARY_CONFIG.market_timezone
    )
    if assignments is not None:
        effective_assignments: tuple[SummaryAssignment, ...] = tuple(assignments)
    elif job_names is not None or source_timeframe is not None:
        src = normalize_raw_timeframe(
            source_timeframe if source_timeframe is not None else "1Min"
        )
        targets = list(job_names) if job_names is not None else list(DEFAULT_SUMMARY_JOBS)
        effective_assignments = resolve_summary_assignments({src: targets})
    else:
        effective_assignments = SUMMARY_CONFIG.iter_assignments()

    logger.info(
        "Resolved summary plan: timezone={} ({}) assignments={}",
        effective_timezone,
        timezone_to_slug(effective_timezone),
        {a.source_timeframe: list(a.target_timeframes) for a in effective_assignments},
    )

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
            source_timeframe=effective_assignments[0].source_timeframe,
            market_timezone=effective_timezone,
            index_tracking_enabled=index_tracking_enabled,
        )
        return runner.run_assignments(
            effective_assignments,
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
            "(defaults to [market-data.summary] in env/config.toml)."
        )
    )
    parser.add_argument(
        "--timezone",
        type=str,
        default=None,
        help=(
            "Market timezone (IANA name, slug, or alias such as 'America/New_York', "
            "'tokyo', 'utc'; defaults to SUMMARY_CONFIG.market_timezone)."
        ),
    )
    parser.add_argument(
        "--assign",
        action="append",
        default=None,
        metavar="SOURCE=TARGET1,TARGET2",
        help=(
            "Repeatable raw-to-summary assignment (e.g. --assign 1Sec=5Sec,15Sec "
            "--assign 1Min=5Min,1Hour,1Day,1Week). Mutually exclusive with --timeframe/--jobs."
        ),
    )
    parser.add_argument(
        "--jobs",
        nargs="+",
        default=None,
        help=(
            "Legacy summary timeframe/job names to run against --timeframe "
            f"(default when --timeframe is set: {' '.join(DEFAULT_SUMMARY_JOBS)})."
        ),
    )
    parser.add_argument(
        "--timeframe",
        default=None,
        help="Legacy source bar timeframe in market_data.bar_index (default: 1Min when --jobs is set).",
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


def main(
    argv: Sequence[str] | None = None,
    *,
    summary_config: SummaryConfig | None = None,
) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    start_ym = parse_year_month(args.start_ym) if args.start_ym else None
    end_ym = parse_year_month(args.end_ym) if args.end_ym else None
    if start_ym is not None and end_ym is not None and start_ym > end_ym:
        parser.error(f"--start-ym ({args.start_ym}) must be <= --end-ym ({args.end_ym})")

    if summary_config is None:
        from config import SUMMARY_CONFIG

        effective_config = SUMMARY_CONFIG
    else:
        effective_config = summary_config

    try:
        plan = resolve_cli_summary_plan(
            timezone=args.timezone,
            assign=args.assign,
            timeframe=args.timeframe,
            jobs=args.jobs,
            summary_config=effective_config,
        )
    except ValueError as exc:
        parser.error(str(exc))

    report = run_market_data_summary(
        summary_dir=args.summary_dir,
        market_timezone=plan.market_timezone,
        assignments=plan.assignments,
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
