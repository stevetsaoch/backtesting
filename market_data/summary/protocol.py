from __future__ import annotations

import datetime
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import pyarrow as pa
import pyarrow.parquet as pq

from market_data.schemas import BarIndexRecord, MarketCalendarFields
from market_data.summary.timezones import DEFAULT_MARKET_TIMEZONE

ET_TIMEZONE = DEFAULT_MARKET_TIMEZONE

BAR_SUMMARY_ARROW_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("date", pa.date32(), nullable=False),
        pa.field("started_at_local", pa.timestamp("us"), nullable=False),
        pa.field("ended_at_local", pa.timestamp("us"), nullable=False),
        pa.field("started_at_utc", pa.timestamp("us"), nullable=False),
        pa.field("ended_at_utc", pa.timestamp("us"), nullable=False),
        pa.field("session", pa.string(), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("volume", pa.float64(), nullable=False),
        pa.field("vwap", pa.float64(), nullable=True),
        pa.field("dollar_volume", pa.float64(), nullable=False),
        pa.field("trade_count", pa.int64(), nullable=False),
        pa.field("bar_count", pa.int32(), nullable=False),
    ]
)


def empty_bar_summary_table() -> pa.Table:
    """Return an empty PyArrow table matching ``BAR_SUMMARY_ARROW_SCHEMA``."""
    return pa.Table.from_arrays(
        [pa.array([], type=field.type) for field in BAR_SUMMARY_ARROW_SCHEMA],
        schema=BAR_SUMMARY_ARROW_SCHEMA,
    )


@dataclass(frozen=True)
class MonthSummaryContext:
    """Inputs provided to a summary job for a single market-local calendar month."""

    year: int
    month: int
    source_timeframe: str
    primary_records: tuple[BarIndexRecord, ...]
    prev_records: tuple[BarIndexRecord, ...]
    next_records: tuple[BarIndexRecord, ...]
    calendar_days: tuple[MarketCalendarFields, ...]
    market_timezone: str = DEFAULT_MARKET_TIMEZONE
    max_workers: int = 4


@dataclass(frozen=True)
class SummaryJobOutput:
    """Result produced by a summary job for a single market-local calendar month."""

    timeframe: str
    table: pa.Table
    started_at_utc: datetime.datetime | None
    ended_at_utc: datetime.datetime | None
    row_count: int
    symbol_count: int
    started_at_local: datetime.datetime | None = None
    ended_at_local: datetime.datetime | None = None
    market_timezone: str = DEFAULT_MARKET_TIMEZONE
    symbol_row_counts: tuple[tuple[str, int], ...] = ()


@runtime_checkable
class SummaryJob(Protocol):
    """Protocol for a single monthly market_data summary job."""

    @property
    def name(self) -> str: ...

    @property
    def source_timeframe(self) -> str: ...

    def run_month(self, context: MonthSummaryContext) -> SummaryJobOutput: ...


@runtime_checkable
class MultiOutputSummaryJob(Protocol):
    """Protocol for a summary bundle that produces multiple summaries in one read pass."""

    @property
    def job_names(self) -> tuple[str, ...]: ...

    @property
    def source_timeframe(self) -> str: ...

    def run_month_batch(
        self,
        context: MonthSummaryContext,
        target_names: Sequence[str],
    ) -> dict[str, SummaryJobOutput]: ...


def write_parquet_atomic(
    table: pa.Table,
    output_path: Path,
    *,
    compression: str = "zstd",
) -> Path:
    """Atomically write a PyArrow table to ``output_path`` via a temporary file rename."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(
        f".{output_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        pq.write_table(
            table,
            tmp_path,
            compression=compression,
            use_dictionary=True,
        )
        os.replace(tmp_path, output_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return output_path
