"""Strict Pydantic V2 schemas for the decoupled watchlist engine."""

from __future__ import annotations

import datetime
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from indicator.contract import SearchSpaceSpec

WatchlistCadenceMode = Literal["fixed_time", "periodic_bar", "continuous"]
WatchlistOperator = Literal[
    "lt",
    "le",
    "gt",
    "ge",
    "eq",
    "ne",
    "between",
    "percentile_gte",
    "percentile_lte",
    "top_n",
]

_COMPARISON_OPS: frozenset[str] = frozenset({"lt", "le", "gt", "ge", "eq", "ne"})


class WatchlistCadenceSpec(BaseModel):
    """When the watchlist refreshes within a market-local trading session."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: WatchlistCadenceMode = "fixed_time"
    snapshot_time_local: datetime.time | None = None
    bar_timeframe: str | None = None

    @model_validator(mode="after")
    def _validate_cadence(self) -> WatchlistCadenceSpec:
        if self.mode == "fixed_time" and self.snapshot_time_local is None:
            raise ValueError(
                "WatchlistCadenceSpec mode='fixed_time' requires snapshot_time_local."
            )
        if self.mode == "periodic_bar":
            if self.bar_timeframe is None or not self.bar_timeframe.strip():
                raise ValueError(
                    "WatchlistCadenceSpec mode='periodic_bar' requires bar_timeframe."
                )
        return self


class WatchlistRule(BaseModel):
    """Single declarative filter/rank predicate on ``'indicator_id.output_name'``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    column: str = Field(min_length=1)
    operator: WatchlistOperator
    threshold: float | None = None
    upper_threshold: float | None = None
    top_n: int | None = Field(default=None, ge=1)
    search_space: SearchSpaceSpec | None = None

    @field_validator("column")
    @classmethod
    def _validate_column_ref(cls, value: str) -> str:
        stripped = value.strip()
        if stripped != value or "." not in stripped:
            raise ValueError(
                f"WatchlistRule column {value!r} must use 'indicator_id.output_name' format."
            )
        alias, output_name = stripped.split(".", 1)
        if not alias or not output_name or "." in output_name:
            raise ValueError(
                f"Invalid WatchlistRule column {value!r}; expected 'indicator_id.output_name'."
            )
        return stripped

    @model_validator(mode="after")
    def _validate_operator_args(self) -> WatchlistRule:
        if self.operator in _COMPARISON_OPS:
            if self.threshold is None or not math.isfinite(self.threshold):
                raise ValueError(
                    f"Operator {self.operator!r} requires a finite threshold."
                )
        elif self.operator == "between":
            if (
                self.threshold is None
                or self.upper_threshold is None
                or not math.isfinite(self.threshold)
                or not math.isfinite(self.upper_threshold)
            ):
                raise ValueError(
                    "Operator 'between' requires finite threshold and upper_threshold."
                )
            if self.threshold > self.upper_threshold:
                raise ValueError(
                    f"Operator 'between' threshold ({self.threshold}) must be <= "
                    f"upper_threshold ({self.upper_threshold})."
                )
        elif self.operator in {"percentile_gte", "percentile_lte"}:
            if self.threshold is None or not math.isfinite(self.threshold):
                raise ValueError(
                    f"Operator {self.operator!r} requires a finite percentile threshold."
                )
            if not (0.0 <= self.threshold <= 100.0):
                raise ValueError(
                    f"Operator {self.operator!r} threshold ({self.threshold}) must be in [0, 100]."
                )
        elif self.operator == "top_n":
            if self.top_n is None:
                raise ValueError("Operator 'top_n' requires top_n >= 1.")
        return self


class WatchlistSpec(BaseModel):
    """Complete decoupled watchlist configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cadence: WatchlistCadenceSpec
    rules: tuple[WatchlistRule, ...] = ()
    custom_hook: str | None = None
    custom_hook_params: dict[str, object] = Field(default_factory=dict)


__all__ = [
    "WatchlistCadenceMode",
    "WatchlistCadenceSpec",
    "WatchlistOperator",
    "WatchlistRule",
    "WatchlistSpec",
]
