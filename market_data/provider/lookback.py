"""Point-in-time trailing lookback and warmup boundary resolution."""

from __future__ import annotations

import calendar
import datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from market_data.provider.calendar import UTC_TZ, TradingCalendarService
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    normalize_market_timezone,
)

LookbackUnit = Literal["trading_days", "months"]


class WarmupDeltaSpec(Protocol):
    """Structural interface matching ``WarmupDataDatetimeDeltaPreset``."""

    unit: Literal["day", "second", "minute"]
    value: int


class TrailingLookbackConfig(BaseModel):
    """Configuration for a point-in-time trailing lookback window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: int = Field(ge=1)
    unit: LookbackUnit = "trading_days"


class LookbackWindow(BaseModel):
    """Resolved inclusive ``[start_date, end_date]`` strictly before ``reference_start_date``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_date: datetime.date
    end_date: datetime.date
    reference_start_date: datetime.date

    @model_validator(mode="after")
    def _validate_strict_prior_bounds(self) -> LookbackWindow:
        if self.start_date > self.end_date:
            raise ValueError(
                f"Lookback start_date ({self.start_date.isoformat()}) "
                f"must be <= end_date ({self.end_date.isoformat()})."
            )
        if self.end_date >= self.reference_start_date:
            raise ValueError(
                f"Lookback end_date ({self.end_date.isoformat()}) must be strictly "
                f"before reference_start_date ({self.reference_start_date.isoformat()})."
            )
        return self


def to_market_trading_date(
    value: datetime.datetime | datetime.date,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> datetime.date:
    """Convert a date or UTC datetime (naive treated as UTC) to its market-local date."""
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            aware_utc = value.replace(tzinfo=UTC_TZ)
        else:
            aware_utc = value.astimezone(UTC_TZ)
        tz = ZoneInfo(normalize_market_timezone(timezone))
        return aware_utc.astimezone(tz).date()
    return value


def to_ny_trading_date(value: datetime.datetime | datetime.date) -> datetime.date:
    """Convert a date or UTC datetime (naive treated as UTC) to its America/New_York date."""
    return to_market_trading_date(value, DEFAULT_MARKET_TIMEZONE)


def _subtract_calendar_months(d: datetime.date, months: int) -> datetime.date:
    """Shift ``d`` back by ``months`` calendar months, clamping day-of-month if needed."""
    total_months = (d.year * 12 + (d.month - 1)) - months
    target_year = total_months // 12
    target_month = (total_months % 12) + 1
    max_day = calendar.monthrange(target_year, target_month)[1]
    return datetime.date(target_year, target_month, min(d.day, max_day))


def resolve_trailing_lookback(
    window_start: datetime.datetime | datetime.date,
    config: TrailingLookbackConfig,
    calendar_service: TradingCalendarService | None = None,
    *,
    timezone: str | None = None,
) -> LookbackWindow:
    """Compute an exact trailing ``[start_date, end_date]`` strictly before ``window_start``.

    UTC ``datetime`` inputs are converted to the market timezone date before
    computing prior trading days so midnight-UTC / late-ETH timestamps never
    leak the target trading day into the lookback window.
    """
    eff_tz = (
        normalize_market_timezone(timezone)
        if timezone is not None
        else (
            calendar_service.timezone
            if calendar_service is not None
            else DEFAULT_MARKET_TIMEZONE
        )
    )
    ref_date = to_market_trading_date(window_start, eff_tz)

    if config.unit == "trading_days":
        if calendar_service is not None:
            lookback_end = calendar_service.shift_trading_days(ref_date, -1)
            if config.value == 1:
                lookback_start = lookback_end
            else:
                lookback_start = calendar_service.shift_trading_days(
                    ref_date, -config.value
                )
        else:
            lookback_end = ref_date - datetime.timedelta(days=1)
            lookback_start = ref_date - datetime.timedelta(days=config.value)
    elif config.unit == "months":
        if calendar_service is not None:
            lookback_end = calendar_service.shift_trading_days(ref_date, -1)
        else:
            lookback_end = ref_date - datetime.timedelta(days=1)
        lookback_start = _subtract_calendar_months(ref_date, config.value)
        if lookback_start > lookback_end:
            lookback_start = lookback_end
    else:
        raise ValueError(f"Unsupported lookback unit: {config.unit!r}")

    return LookbackWindow(
        start_date=lookback_start,
        end_date=lookback_end,
        reference_start_date=ref_date,
    )


def resolve_warmup_start_datetime(
    data_start_datetime: datetime.datetime,
    delta_preset: WarmupDeltaSpec,
    calendar_service: TradingCalendarService | None = None,
) -> datetime.datetime:
    """Compute the warmup bar start datetime from ``data_start_datetime`` and a delta preset."""
    if delta_preset.unit == "day":
        if calendar_service is not None:
            shifted_date = calendar_service.shift_trading_days(
                data_start_datetime.date(), delta_preset.value
            )
            return datetime.datetime.combine(
                shifted_date, data_start_datetime.time()
            )
        return data_start_datetime + datetime.timedelta(days=delta_preset.value)
    if delta_preset.unit == "minute":
        return data_start_datetime + datetime.timedelta(minutes=delta_preset.value)
    if delta_preset.unit == "second":
        return data_start_datetime + datetime.timedelta(seconds=delta_preset.value)
    raise ValueError(f"Unsupported warmup delta unit: {delta_preset.unit!r}")
