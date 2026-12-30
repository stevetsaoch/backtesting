"""Canonical raw and summary timeframe registry and lineage validation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

RawTimeframe = Literal["1Tick", "1Sec", "1Min"]
SummaryTimeframe = Literal[
    "5Sec",
    "10Sec",
    "15Sec",
    "30Sec",
    "5Min",
    "10Min",
    "15Min",
    "30Min",
    "1Hour",
    "1Day",
    "1Week",
    "1Month",
]
TimeframeKind = Literal["subminute", "intraday", "daily", "weekly", "monthly"]

RAW_TIMEFRAMES: tuple[RawTimeframe, ...] = ("1Tick", "1Sec", "1Min")
SUMMARY_TIMEFRAMES: tuple[SummaryTimeframe, ...] = (
    "5Sec",
    "10Sec",
    "15Sec",
    "30Sec",
    "5Min",
    "10Min",
    "15Min",
    "30Min",
    "1Hour",
    "1Day",
    "1Week",
    "1Month",
)

RAW_TO_SUMMARY_TIMEFRAMES: dict[RawTimeframe, tuple[SummaryTimeframe, ...]] = {
    "1Tick": (),
    "1Sec": ("5Sec", "10Sec", "15Sec", "30Sec"),
    "1Min": (
        "5Min",
        "10Min",
        "15Min",
        "30Min",
        "1Hour",
        "1Day",
        "1Week",
        "1Month",
    ),
}

SUMMARY_TO_RAW_TIMEFRAME: dict[SummaryTimeframe, RawTimeframe] = {
    target: source
    for source, targets in RAW_TO_SUMMARY_TIMEFRAMES.items()
    for target in targets
}

_US_PER_SECOND = 1_000_000
_US_PER_MINUTE = 60 * _US_PER_SECOND
_US_PER_HOUR = 60 * _US_PER_MINUTE

_INTRADAY_SIDECAR_KEYS: tuple[str, ...] = ("symbol", "started_at_utc", "session")
_DAILY_PLUS_SIDECAR_KEYS: tuple[str, ...] = ("symbol", "date", "session")


@dataclass(frozen=True)
class TimeframeSpec:
    """Metadata describing a canonical summary timeframe."""

    name: SummaryTimeframe
    source_timeframe: RawTimeframe
    kind: TimeframeKind
    bucket_us: int | None
    sidecar_join_keys: tuple[str, ...]
    approx_rth_bars_per_month: int
    group_label: str


TIMEFRAME_SPECS: dict[SummaryTimeframe, TimeframeSpec] = {
    "5Sec": TimeframeSpec(
        name="5Sec",
        source_timeframe="1Sec",
        kind="subminute",
        bucket_us=5 * _US_PER_SECOND,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=98_280,
        group_label="Sub-minute",
    ),
    "10Sec": TimeframeSpec(
        name="10Sec",
        source_timeframe="1Sec",
        kind="subminute",
        bucket_us=10 * _US_PER_SECOND,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=49_140,
        group_label="Sub-minute",
    ),
    "15Sec": TimeframeSpec(
        name="15Sec",
        source_timeframe="1Sec",
        kind="subminute",
        bucket_us=15 * _US_PER_SECOND,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=32_760,
        group_label="Sub-minute",
    ),
    "30Sec": TimeframeSpec(
        name="30Sec",
        source_timeframe="1Sec",
        kind="subminute",
        bucket_us=30 * _US_PER_SECOND,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=16_380,
        group_label="Sub-minute",
    ),
    "5Min": TimeframeSpec(
        name="5Min",
        source_timeframe="1Min",
        kind="intraday",
        bucket_us=5 * _US_PER_MINUTE,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=1_638,
        group_label="Intraday",
    ),
    "10Min": TimeframeSpec(
        name="10Min",
        source_timeframe="1Min",
        kind="intraday",
        bucket_us=10 * _US_PER_MINUTE,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=819,
        group_label="Intraday",
    ),
    "15Min": TimeframeSpec(
        name="15Min",
        source_timeframe="1Min",
        kind="intraday",
        bucket_us=15 * _US_PER_MINUTE,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=546,
        group_label="Intraday",
    ),
    "30Min": TimeframeSpec(
        name="30Min",
        source_timeframe="1Min",
        kind="intraday",
        bucket_us=30 * _US_PER_MINUTE,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=273,
        group_label="Intraday",
    ),
    "1Hour": TimeframeSpec(
        name="1Hour",
        source_timeframe="1Min",
        kind="intraday",
        bucket_us=_US_PER_HOUR,
        sidecar_join_keys=_INTRADAY_SIDECAR_KEYS,
        approx_rth_bars_per_month=147,
        group_label="Intraday",
    ),
    "1Day": TimeframeSpec(
        name="1Day",
        source_timeframe="1Min",
        kind="daily",
        bucket_us=None,
        sidecar_join_keys=_DAILY_PLUS_SIDECAR_KEYS,
        approx_rth_bars_per_month=21,
        group_label="Daily",
    ),
    "1Week": TimeframeSpec(
        name="1Week",
        source_timeframe="1Min",
        kind="weekly",
        bucket_us=None,
        sidecar_join_keys=_DAILY_PLUS_SIDECAR_KEYS,
        approx_rth_bars_per_month=4,
        group_label="Weekly",
    ),
    "1Month": TimeframeSpec(
        name="1Month",
        source_timeframe="1Min",
        kind="monthly",
        bucket_us=None,
        sidecar_join_keys=_DAILY_PLUS_SIDECAR_KEYS,
        approx_rth_bars_per_month=1,
        group_label="Monthly",
    ),
}

_RAW_TIMEFRAME_ALIASES: dict[str, RawTimeframe] = {
    "1t": "1Tick",
    "1tick": "1Tick",
    "1ticks": "1Tick",
    "1s": "1Sec",
    "1sec": "1Sec",
    "1secs": "1Sec",
    "1second": "1Sec",
    "1seconds": "1Sec",
    "1m": "1Min",
    "1min": "1Min",
    "1mins": "1Min",
    "1minute": "1Min",
    "1minutes": "1Min",
}

_SUMMARY_TIMEFRAME_ALIASES: dict[str, SummaryTimeframe] = {
    "5s": "5Sec",
    "5sec": "5Sec",
    "5secs": "5Sec",
    "5second": "5Sec",
    "5seconds": "5Sec",
    "10s": "10Sec",
    "10sec": "10Sec",
    "10secs": "10Sec",
    "10second": "10Sec",
    "10seconds": "10Sec",
    "15s": "15Sec",
    "15sec": "15Sec",
    "15secs": "15Sec",
    "15second": "15Sec",
    "15seconds": "15Sec",
    "30s": "30Sec",
    "30sec": "30Sec",
    "30secs": "30Sec",
    "30second": "30Sec",
    "30seconds": "30Sec",
    "5m": "5Min",
    "5min": "5Min",
    "5mins": "5Min",
    "5minute": "5Min",
    "5minutes": "5Min",
    "10m": "10Min",
    "10min": "10Min",
    "10mins": "10Min",
    "10minute": "10Min",
    "10minutes": "10Min",
    "15m": "15Min",
    "15min": "15Min",
    "15mins": "15Min",
    "15minute": "15Min",
    "15minutes": "15Min",
    "30m": "30Min",
    "30min": "30Min",
    "30mins": "30Min",
    "30minute": "30Min",
    "30minutes": "30Min",
    "1h": "1Hour",
    "1hr": "1Hour",
    "1hrs": "1Hour",
    "1hour": "1Hour",
    "1hours": "1Hour",
    "1d": "1Day",
    "1day": "1Day",
    "1days": "1Day",
    "1w": "1Week",
    "1wk": "1Week",
    "1wks": "1Week",
    "1week": "1Week",
    "1weeks": "1Week",
    "1mo": "1Month",
    "1mon": "1Month",
    "1mth": "1Month",
    "1month": "1Month",
    "1months": "1Month",
}


def _clean_timeframe_key(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Expected string for {label}, got {type(value).__name__}.")
    cleaned = value.strip().lower()
    if not cleaned:
        raise ValueError(f"{label} must not be empty.")
    return cleaned


def normalize_raw_timeframe(value: str) -> RawTimeframe:
    """Normalize a raw timeframe or case-insensitive alias to its canonical PascalCase name."""
    key = _clean_timeframe_key(value, label="raw timeframe")
    canonical = _RAW_TIMEFRAME_ALIASES.get(key)
    if canonical is not None:
        return canonical

    allowed_str = ", ".join(RAW_TIMEFRAMES)
    if key in _SUMMARY_TIMEFRAME_ALIASES:
        summary_name = _SUMMARY_TIMEFRAME_ALIASES[key]
        raise ValueError(
            f"Summary-to-summary chaining is not allowed: {value!r} ({summary_name}) "
            f"is a summary timeframe, not a raw source. Allowed raw sources: {allowed_str}."
        )
    raise ValueError(
        f"Invalid raw timeframe {value!r}. Allowed raw sources: {allowed_str}."
    )


def normalize_summary_timeframe(value: str) -> SummaryTimeframe:
    """Normalize a summary timeframe or case-insensitive alias to its canonical PascalCase name."""
    key = _clean_timeframe_key(value, label="summary timeframe")
    canonical = _SUMMARY_TIMEFRAME_ALIASES.get(key)
    if canonical is not None:
        return canonical

    allowed_str = ", ".join(SUMMARY_TIMEFRAMES)
    raise ValueError(
        f"Invalid summary timeframe {value!r}. Allowed summary timeframes: {allowed_str}."
    )


def get_timeframe_spec(timeframe: str) -> TimeframeSpec:
    """Return the canonical ``TimeframeSpec`` for a summary timeframe or alias."""
    canonical = normalize_summary_timeframe(timeframe)
    return TIMEFRAME_SPECS[canonical]


class SummaryAssignment(BaseModel):
    """Validated mapping from a single raw source timeframe to one or more summary targets."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_timeframe: RawTimeframe
    target_timeframes: tuple[SummaryTimeframe, ...]

    @field_validator("source_timeframe", mode="before")
    @classmethod
    def _validate_source_timeframe(cls, value: object) -> RawTimeframe:
        return normalize_raw_timeframe(cast(str, value))

    @field_validator("target_timeframes", mode="before")
    @classmethod
    def _validate_target_timeframes(cls, value: object) -> tuple[SummaryTimeframe, ...]:
        if isinstance(value, str) or not isinstance(value, Sequence):
            raise ValueError(
                "target_timeframes must be a non-empty sequence of summary timeframe names."
            )
        deduped: list[SummaryTimeframe] = []
        seen: set[SummaryTimeframe] = set()
        for item in value:
            canonical = normalize_summary_timeframe(cast(str, item))
            if canonical not in seen:
                deduped.append(canonical)
                seen.add(canonical)
        return tuple(deduped)

    @model_validator(mode="after")
    def _validate_lineage(self) -> SummaryAssignment:
        allowed = RAW_TO_SUMMARY_TIMEFRAMES[self.source_timeframe]
        if not allowed:
            raise ValueError(
                f"Raw source {self.source_timeframe!r} does not support any summary timeframes "
                "(allowed targets: none)."
            )
        if not self.target_timeframes:
            allowed_str = ", ".join(allowed)
            raise ValueError(
                f"Summary assignment for raw source {self.source_timeframe!r} must include "
                f"at least one target timeframe. Allowed targets: {allowed_str}."
            )
        invalid = [tf for tf in self.target_timeframes if tf not in allowed]
        if invalid:
            invalid_str = ", ".join(invalid)
            allowed_str = ", ".join(allowed)
            raise ValueError(
                f"Invalid summary target(s) [{invalid_str}] for raw source "
                f"{self.source_timeframe!r}. Allowed targets for {self.source_timeframe!r}: "
                f"{allowed_str}."
            )
        return self


def validate_summary_assignment(
    source_timeframe: str,
    target_timeframes: Sequence[str],
) -> SummaryAssignment:
    """Validate and normalize a single raw-source to summary-target assignment."""
    return SummaryAssignment(
        source_timeframe=cast(RawTimeframe, source_timeframe),
        target_timeframes=cast(tuple[SummaryTimeframe, ...], tuple(target_timeframes)),
    )


def resolve_summary_assignments[K: str](
    assignments: Mapping[K, Sequence[str]],
) -> tuple[SummaryAssignment, ...]:
    """Validate and normalize a mapping of raw-source -> target summary timeframes.

    Returns assignments ordered canonically by ``RAW_TIMEFRAMES``.
    """
    if not assignments:
        raise ValueError("At least one raw-to-summary assignment is required.")

    by_source: dict[RawTimeframe, SummaryAssignment] = {}
    for raw_source, raw_targets in assignments.items():
        if isinstance(raw_targets, str):
            raise ValueError(
                f"Targets for source {raw_source!r} must be a sequence of timeframes, not a single string."
            )
        assignment = validate_summary_assignment(raw_source, raw_targets)
        if assignment.source_timeframe in by_source:
            raise ValueError(
                f"Duplicate summary assignment for raw source {assignment.source_timeframe!r}."
            )
        by_source[assignment.source_timeframe] = assignment

    return tuple(by_source[src] for src in RAW_TIMEFRAMES if src in by_source)
