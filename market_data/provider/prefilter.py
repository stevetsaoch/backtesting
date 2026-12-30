"""Composable coarse universe pre-filter backed by trailing summary Parquets."""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from market_data.provider.calendar import TradingCalendarService
from market_data.provider.lookback import (
    LookbackWindow,
    TrailingLookbackConfig,
    resolve_trailing_lookback,
    to_market_trading_date,
)
from market_data.provider.universe import (
    PostgresUniverseProvider,
    UniverseProvider,
    iter_year_months,
)
from market_data.summary.screener import discover_summary_months, run_screener
from market_data.summary.screener_models import (
    ScreenerFilterSpec,
    ScreenerFunnelStage,
    SummaryTimeframe,
)
from market_data.summary.timezones import DEFAULT_MARKET_TIMEZONE

MissingSummaryPolicy = Literal["raise", "empty", "bypass"]


class MissingSummaryDataError(RuntimeError):
    """Raised when one or more required trailing summary Parquet months are missing."""

    def __init__(
        self,
        *,
        summary_dir: Path,
        timeframe: SummaryTimeframe,
        lookback: LookbackWindow,
        missing_months: Sequence[str],
        timezone: str = DEFAULT_MARKET_TIMEZONE,
    ) -> None:
        self.summary_dir = summary_dir
        self.timeframe = timeframe
        self.timezone = timezone
        self.lookback = lookback
        self.missing_months = tuple(missing_months)
        missing_csv = ", ".join(self.missing_months)
        super().__init__(
            f"Missing {timeframe} ({timezone}) summary Parquet month(s) [{missing_csv}] in "
            f"'{summary_dir}' for trailing lookback "
            f"{lookback.start_date.isoformat()}..{lookback.end_date.isoformat()} "
            f"(reference window start {lookback.reference_start_date.isoformat()})."
        )


class PreFilterDiagnostics(BaseModel):
    """Structured audit diagnostics for a single window pre-filter evaluation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_start_date: datetime.date
    window_end_date: datetime.date
    lookback: LookbackWindow
    spec: ScreenerFilterSpec
    screener_name: str | None = None
    base_count: int = Field(ge=0)
    screened_count: int = Field(ge=0)
    passed_count: int = Field(ge=0)
    funnel: list[ScreenerFunnelStage] = Field(default_factory=list)
    missing_summary_months: list[str] = Field(default_factory=list)
    bypassed: bool = False


@runtime_checkable
class DiagnosticUniverseProvider(Protocol):
    """Structural protocol for universe providers emitting ``PreFilterDiagnostics``."""

    def get_symbols(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
    ) -> list[str]: ...

    def resolve_with_diagnostics(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
    ) -> tuple[list[str], PreFilterDiagnostics]: ...


class CoarsePreFilterUniverseProvider:
    """Composable ``UniverseProvider`` applying a point-in-time trailing summary screen."""

    def __init__(
        self,
        *,
        base_provider: UniverseProvider,
        summary_dir: Path | str,
        spec: ScreenerFilterSpec,
        lookback: TrailingLookbackConfig,
        calendar_service: TradingCalendarService | None = None,
        on_missing_summary: MissingSummaryPolicy = "raise",
    ) -> None:
        self._base_provider = base_provider
        self._summary_dir = Path(summary_dir)
        self._spec = spec
        self._lookback = lookback
        self._calendar_service = calendar_service
        self._on_missing_summary: MissingSummaryPolicy = on_missing_summary

    @property
    def base_provider(self) -> UniverseProvider:
        return self._base_provider

    @property
    def summary_dir(self) -> Path:
        return self._summary_dir

    @property
    def spec(self) -> ScreenerFilterSpec:
        return self._spec

    @property
    def lookback(self) -> TrailingLookbackConfig:
        return self._lookback

    @property
    def on_missing_summary(self) -> MissingSummaryPolicy:
        return self._on_missing_summary

    def get_symbols(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
        *,
        coverage_start_dt: datetime.datetime | datetime.date | None = None,
    ) -> list[str]:
        symbols, _ = self.resolve_with_diagnostics(
            start_dt,
            end_dt,
            coverage_start_dt=coverage_start_dt,
        )
        return symbols

    def resolve_with_diagnostics(
        self,
        start_dt: datetime.datetime | datetime.date,
        end_dt: datetime.datetime | datetime.date,
        *,
        coverage_start_dt: datetime.datetime | datetime.date | None = None,
    ) -> tuple[list[str], PreFilterDiagnostics]:
        """Resolve passing symbols and structured funnel/lookback diagnostics.

        ``coverage_start_dt`` is forwarded only to the underlying catalog coverage
        check (e.g. warmup-aligned months). The trailing pre-filter lookback always
        anchors strictly to ``start_dt``.
        """
        tz_name = self._spec.timezone
        window_start_date = to_market_trading_date(start_dt, tz_name)
        window_end_date = to_market_trading_date(end_dt, tz_name)
        lookback_window = resolve_trailing_lookback(
            start_dt, self._lookback, self._calendar_service, timezone=tz_name
        )

        # 1. Structural & catalog eligibility from base provider
        if coverage_start_dt is not None and isinstance(
            self._base_provider,
            (PostgresUniverseProvider, CoarsePreFilterUniverseProvider),
        ):
            base_symbols = self._base_provider.get_symbols(
                start_dt, end_dt, coverage_start_dt=coverage_start_dt
            )
        else:
            base_symbols = self._base_provider.get_symbols(start_dt, end_dt)

        if not base_symbols:
            return [], PreFilterDiagnostics(
                window_start_date=window_start_date,
                window_end_date=window_end_date,
                lookback=lookback_window,
                spec=self._spec,
                screener_name=self._spec.screener_name,
                base_count=0,
                screened_count=0,
                passed_count=0,
                funnel=[],
                missing_summary_months=[],
                bypassed=False,
            )

        # 2. Strict any-missing-month check across the entire trailing lookback
        required_months = [
            f"{year:04d}-{month:02d}"
            for year, month in iter_year_months(
                lookback_window.start_date, lookback_window.end_date
            )
        ]
        discovered_months = {
            meta.month_key
            for meta in discover_summary_months(
                self._summary_dir, timeframe=self._spec.timeframe, timezone=tz_name
            )
        }
        missing_months = [m for m in required_months if m not in discovered_months]

        if missing_months:
            if self._on_missing_summary == "raise":
                raise MissingSummaryDataError(
                    summary_dir=self._summary_dir,
                    timeframe=self._spec.timeframe,
                    timezone=tz_name,
                    lookback=lookback_window,
                    missing_months=missing_months,
                )
            if self._on_missing_summary == "empty":
                logger.warning(
                    "Coarse pre-filter returning empty universe: missing {} summary "
                    "month(s) {} in '{}' for lookback {}..{}",
                    self._spec.timeframe,
                    missing_months,
                    self._summary_dir,
                    lookback_window.start_date.isoformat(),
                    lookback_window.end_date.isoformat(),
                )
                return [], PreFilterDiagnostics(
                    window_start_date=window_start_date,
                    window_end_date=window_end_date,
                    lookback=lookback_window,
                    spec=self._spec,
                    screener_name=self._spec.screener_name,
                    base_count=len(base_symbols),
                    screened_count=0,
                    passed_count=0,
                    funnel=[],
                    missing_summary_months=missing_months,
                    bypassed=False,
                )
            # on_missing_summary == "bypass"
            bypassed_symbols = sorted({str(s) for s in base_symbols})
            logger.warning(
                "Coarse pre-filter bypassed (returning {} base symbols): missing {} "
                "summary month(s) {} in '{}' for lookback {}..{}",
                len(bypassed_symbols),
                self._spec.timeframe,
                missing_months,
                self._summary_dir,
                lookback_window.start_date.isoformat(),
                lookback_window.end_date.isoformat(),
            )
            return bypassed_symbols, PreFilterDiagnostics(
                window_start_date=window_start_date,
                window_end_date=window_end_date,
                lookback=lookback_window,
                spec=self._spec,
                screener_name=self._spec.screener_name,
                base_count=len(base_symbols),
                screened_count=0,
                passed_count=len(bypassed_symbols),
                funnel=[],
                missing_summary_months=missing_months,
                bypassed=True,
            )

        # 3. Stream summary Parquets strictly over [lookback.start_date, lookback.end_date]
        effective_spec = self._spec.model_copy(
            update={"start_month": None, "end_month": None}
        )
        result = run_screener(
            self._summary_dir,
            effective_spec,
            start_date=lookback_window.start_date,
            end_date=lookback_window.end_date,
            symbols=base_symbols,
        )
        passed_symbols = sorted(row.symbol for row in result.rows if row.passed)

        diagnostics = PreFilterDiagnostics(
            window_start_date=window_start_date,
            window_end_date=window_end_date,
            lookback=lookback_window,
            spec=self._spec,
            screener_name=self._spec.screener_name,
            base_count=len(base_symbols),
            screened_count=result.total_symbols,
            passed_count=len(passed_symbols),
            funnel=list(result.funnel),
            missing_summary_months=[],
            bypassed=False,
        )
        return passed_symbols, diagnostics
