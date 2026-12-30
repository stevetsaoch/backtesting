"""Protocols and context DTOs for custom screener and metric plugins."""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from market_data.summary.screener_models import (
    ScreenerFilterSpec,
    ScreenerResult,
    ScreenerSymbolRow,
    SummarySession,
    SummaryTimeframe,
)

ScreenerMetricFormatKind = Literal["price", "currency", "integer", "percent", "float"]


@runtime_checkable
class CustomMetricPlugin(Protocol):
    """Protocol for drop-in per-symbol custom metric formulas.

    Plugins compute a mapping of ``{symbol: float_value}`` from the aggregated
    per-symbol rows. Finite float values are merged into
    ``ScreenerSymbolRow.extra_metrics[plugin.key]`` and surfaced automatically
    in ``available_extra_metrics``, ``FilterRule`` evaluation, and CSV exports.
    """

    key: str
    label: str
    unit: str
    format_kind: ScreenerMetricFormatKind

    def compute(self, rows: Sequence[ScreenerSymbolRow]) -> dict[str, float]:
        """Compute per-symbol metric values for the aggregated universe."""
        ...


class ScreenerContext(BaseModel):
    """Immutable context passed to ``CustomScreenerPlugin.screen``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary_dir: Path
    timeframe: SummaryTimeframe
    start_date: datetime.date | None = None
    end_date: datetime.date | None = None
    sessions: tuple[SummarySession, ...] = ("rth",)
    candidate_symbols: tuple[str, ...] | None = None
    rows: tuple[ScreenerSymbolRow, ...] = ()
    available_extra_metrics: tuple[str, ...] = ()
    spec: ScreenerFilterSpec


@runtime_checkable
class CustomScreenerPlugin(Protocol):
    """Protocol for drop-in named custom screeners."""

    name: str
    description: str
    default_params: dict[str, Any]

    def screen(
        self,
        context: ScreenerContext,
        params: dict[str, Any],
    ) -> ScreenerResult:
        """Evaluate ``context.rows`` (or read summaries) and return a ``ScreenerResult``."""
        ...
