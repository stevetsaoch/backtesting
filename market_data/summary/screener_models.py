"""Pure-Python domain DTOs for summary discovery and universe screening."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from market_data.summary.timeframes import (
    SUMMARY_TIMEFRAMES,
    SummaryTimeframe,
    normalize_summary_timeframe,
)
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
    timezone_to_slug,
)

FilterOperator = Literal[">", ">=", "<", "<=", "==", "!="]

SummarySession = Literal["overnight", "pre", "rth", "post"]

SUMMARY_SESSIONS: tuple[SummarySession, ...] = ("overnight", "pre", "rth", "post")


class FilterRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    operator: FilterOperator
    threshold: float
    enabled: bool = True


class SummaryMonthMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timezone: str = DEFAULT_MARKET_TIMEZONE
    timeframe: SummaryTimeframe
    year: int = Field(ge=1900, le=2200)
    month: int = Field(ge=1, le=12)
    month_key: str
    file_path: Path
    file_size_bytes: int = Field(ge=0)
    row_count: int = Field(ge=0)
    mtime_ns: int = Field(ge=0)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, v: Any) -> str:
        return normalize_market_timezone(v)

    @field_validator("timeframe", mode="before")
    @classmethod
    def _validate_timeframe(cls, v: Any) -> SummaryTimeframe:
        return normalize_summary_timeframe(v)

    @property
    def timezone_slug(self) -> str:
        return timezone_to_slug(self.timezone)


class SummaryMonthDetail(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timezone: str = DEFAULT_MARKET_TIMEZONE
    timeframe: SummaryTimeframe
    month_key: str
    unique_symbols: int = Field(ge=0)
    session_counts: dict[str, int] = Field(default_factory=dict)
    date_min: str | None = None
    date_max: str | None = None
    extra_columns: list[str] = Field(default_factory=list)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, v: Any) -> str:
        return normalize_market_timezone(v)

    @field_validator("timeframe", mode="before")
    @classmethod
    def _validate_timeframe(cls, v: Any) -> SummaryTimeframe:
        return normalize_summary_timeframe(v)

    @property
    def timezone_slug(self) -> str:
        return timezone_to_slug(self.timezone)


class ScreenerFilterSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    timezone: str = DEFAULT_MARKET_TIMEZONE
    timeframe: SummaryTimeframe = "1Day"
    start_month: str | None = None
    end_month: str | None = None
    sessions: list[SummarySession] = Field(default_factory=lambda: ["rth"])
    min_close: float | None = None
    max_close: float | None = None
    min_avg_dollar_volume: float | None = None
    max_avg_dollar_volume: float | None = None
    min_avg_volume: float | None = None
    min_active_days: int | None = None
    min_active_bars: int | None = None
    min_avg_trade_count: float | None = None
    min_avg_bar_count: float | None = None
    min_return_pct: float | None = None
    max_return_pct: float | None = None
    min_avg_range_pct: float | None = None
    max_avg_range_pct: float | None = None
    extra_rules: list[FilterRule] = Field(default_factory=list)
    screener_name: str | None = None
    screener_params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, v: Any) -> str:
        return normalize_market_timezone(v)

    @field_validator("timeframe", mode="before")
    @classmethod
    def _validate_timeframe(cls, v: Any) -> SummaryTimeframe:
        return normalize_summary_timeframe(v)

    @property
    def timezone_slug(self) -> str:
        return timezone_to_slug(self.timezone)


class ScreenerSymbolRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    last_close: float
    first_open: float
    avg_close: float
    avg_daily_dollar_volume: float
    total_dollar_volume: float
    avg_volume: float
    total_volume: float
    active_days: int = Field(ge=0)
    active_bars: int = Field(ge=0)
    avg_trade_count: float = Field(ge=0.0)
    avg_bar_count: float = Field(ge=0.0)
    return_pct: float
    avg_range_pct: float = Field(ge=0.0)
    extra_metrics: dict[str, float] = Field(default_factory=dict)
    passed: bool = True


class ScreenerFunnelStage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    remaining: int = Field(ge=0)
    eliminated: int = Field(ge=0)


class ScreenerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: ScreenerFilterSpec
    total_symbols: int = Field(ge=0)
    passed_symbols: int = Field(ge=0)
    rows: list[ScreenerSymbolRow] = Field(default_factory=list)
    funnel: list[ScreenerFunnelStage] = Field(default_factory=list)
    available_extra_metrics: list[str] = Field(default_factory=list)
