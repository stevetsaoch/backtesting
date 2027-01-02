"""Multi-factor cross-sectional candidate scorer."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from candidate.schemas import AggregationMethod, TieBreakingMethod
from indicator.contract import SearchSpaceSpec

NormalizationMode = Literal["percentile", "zscore", "raw"]
ScoringAggregation = Literal["weighted_sum", "min", "max", "average"]

_AGG_ALIASES: dict[str, ScoringAggregation] = {
    "weighted_sum": "weighted_sum",
    "min": "min",
    "minimum": "min",
    "max": "max",
    "maximum": "max",
    "average": "average",
    "avgerage": "average",  # legacy typo compatibility alias
}


class MultiFactorScoringSpec(BaseModel):
    """Configuration for cross-sectional multi-factor candidate scoring."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    normalization: NormalizationMode = "percentile"
    tie_breaking: TieBreakingMethod = TieBreakingMethod.AVERAGE
    aggregation: ScoringAggregation = "weighted_sum"
    weights: dict[str, float] = Field(default_factory=dict)
    weight_sweeps: dict[str, SearchSpaceSpec] = Field(default_factory=dict)
    min_composite_score: float | None = None
    max_candidates_per_bar: int = Field(default=10, ge=1)

    @field_validator("aggregation", mode="before")
    @classmethod
    def _normalize_aggregation(cls, value: object) -> object:
        if isinstance(value, AggregationMethod):
            return value.value
        if isinstance(value, str):
            mapped = _AGG_ALIASES.get(value.strip().lower())
            if mapped is not None:
                return mapped
        return value

    @field_validator("weights")
    @classmethod
    def _validate_weights(cls, value: dict[str, float]) -> dict[str, float]:
        for key, weight in value.items():
            if "." not in key:
                raise ValueError(
                    f"Weight key {key!r} must use 'signal_id.factor_name' format."
                )
            signal_id, factor_name = key.split(".", 1)
            if not signal_id or not factor_name or "." in factor_name:
                raise ValueError(
                    f"Invalid weight key {key!r}; expected 'signal_id.factor_name'."
                )
            if not math.isfinite(weight):
                raise ValueError(f"Weight for {key!r} must be finite, got {weight!r}.")
        return value


class ScoredCandidate(BaseModel):
    """Ranked candidate emitted by ``MultiFactorScorer.score``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instrument_id: str
    composite_score: float
    rank: int = Field(ge=1)
    raw_factors: dict[str, float] = Field(default_factory=dict)
    normalized_factors: dict[str, float] = Field(default_factory=dict)


class MultiFactorScorer:
    """Scores and ranks candidates across 1+ ``'signal_id.factor_name'`` inputs."""

    def __init__(self, spec: MultiFactorScoringSpec) -> None:
        self._spec = spec

    @property
    def spec(self) -> MultiFactorScoringSpec:
        return self._spec

    def _normalize_column(self, raw: Mapping[str, float]) -> dict[str, float]:
        if not raw:
            return {}
        if self._spec.normalization == "raw":
            return {sym: float(val) for sym, val in raw.items()}

        keys = sorted(raw.keys())
        series = pd.Series([float(raw[sym]) for sym in keys], index=keys, dtype="float64")
        if self._spec.normalization == "percentile":
            ranked = series.rank(pct=True, method=self._spec.tie_breaking.value)
            return {sym: float(ranked.loc[sym]) for sym in keys}

        # zscore
        arr = series.to_numpy(dtype=float)
        mean = float(arr.mean())
        std = float(arr.std(ddof=0))
        if std == 0.0 or not math.isfinite(std):
            return {sym: 0.0 for sym in keys}
        return {sym: (float(raw[sym]) - mean) / std for sym in keys}

    def score(
        self,
        factor_matrix: Mapping[str, Mapping[str, float]],
    ) -> tuple[ScoredCandidate, ...]:
        """Score candidates from ``{instrument_id: {'signal_id.factor_name': value}}``."""
        if not factor_matrix:
            return ()

        weights = self._spec.weights
        factor_keys = (
            tuple(weights.keys())
            if weights
            else tuple(
                sorted({k for row in factor_matrix.values() for k in row.keys()})
            )
        )
        if not factor_keys:
            return ()

        # Collect finite raw values per factor and normalize cross-sectionally.
        norm_by_factor: dict[str, dict[str, float]] = {}
        raw_by_inst: dict[str, dict[str, float]] = {sym: {} for sym in factor_matrix}
        for fkey in factor_keys:
            col_raw: dict[str, float] = {}
            for sym, row in factor_matrix.items():
                val = row.get(fkey)
                if val is not None and not isinstance(val, bool) and math.isfinite(float(val)):
                    fval = float(val)
                    col_raw[sym] = fval
                    raw_by_inst[sym][fkey] = fval
            norm_by_factor[fkey] = self._normalize_column(col_raw)

        scored_rows: list[tuple[str, float, dict[str, float], dict[str, float]]] = []
        for sym in sorted(factor_matrix.keys()):
            norm_scores: dict[str, float] = {}
            weighted_terms: list[tuple[float, float]] = []
            for fkey in factor_keys:
                nval = norm_by_factor[fkey].get(sym)
                if nval is None:
                    continue
                norm_scores[fkey] = nval
                w = float(weights.get(fkey, 1.0)) if weights else 1.0
                weighted_terms.append((nval, w))
            if not weighted_terms:
                continue

            agg = self._spec.aggregation
            if agg == "weighted_sum":
                composite = sum(v * w for v, w in weighted_terms)
            elif agg == "average":
                w_sum = sum(abs(w) for _, w in weighted_terms)
                composite = (
                    sum(v * w for v, w in weighted_terms) / w_sum
                    if w_sum > 0.0
                    else sum(v for v, _ in weighted_terms) / len(weighted_terms)
                )
            elif agg == "min":
                composite = min(v * w for v, w in weighted_terms)
            else:
                composite = max(v * w for v, w in weighted_terms)

            if (
                self._spec.min_composite_score is not None
                and composite < self._spec.min_composite_score
            ):
                continue
            scored_rows.append((sym, composite, raw_by_inst[sym], norm_scores))

        scored_rows.sort(key=lambda item: (-item[1], item[0]))
        capped = scored_rows[: self._spec.max_candidates_per_bar]
        return tuple(
            ScoredCandidate(
                instrument_id=sym,
                composite_score=comp,
                rank=idx + 1,
                raw_factors=raw_f,
                normalized_factors=norm_f,
            )
            for idx, (sym, comp, raw_f, norm_f) in enumerate(capped)
        )


__all__ = [
    "MultiFactorScorer",
    "MultiFactorScoringSpec",
    "NormalizationMode",
    "ScoredCandidate",
    "ScoringAggregation",
]
