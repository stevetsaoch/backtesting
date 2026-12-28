from __future__ import annotations

import json
import statistics
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from oos.schemas import (
    OOSSelectionConfig,
    OOSSelectorName,
    PresetEvaluation,
    PresetMetrics,
)
from preset.schemas import Preset

_IGNORED_SWEEP_PREFIXES: tuple[str, ...] = (
    "oos_selection",
    "catalog_preset.symbols",
)


def _flatten_json(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if key in _IGNORED_SWEEP_PREFIXES:
                continue
            out.update(_flatten_json(v, key))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            key = f"{prefix}[{idx}]"
            out.update(_flatten_json(item, key))
    else:
        out[prefix] = obj
    return out


def _sort_axis_values(values: set[str]) -> list[str]:
    parsed: list[tuple[float | None, str]] = []
    all_numeric = True
    for raw in values:
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            decoded = raw
        if isinstance(decoded, bool) or not isinstance(decoded, (int, float)):
            all_numeric = False
            parsed.append((None, raw))
        else:
            parsed.append((float(decoded), raw))

    if all_numeric:
        parsed.sort(key=lambda pair: (pair[0] if pair[0] is not None else 0.0, pair[1]))
    else:
        parsed.sort(key=lambda pair: pair[1])
    return [raw for _, raw in parsed]


def infer_sweep_coordinates(
    presets: Mapping[int, Preset],
) -> dict[int, dict[str, int]]:
    """Infer integer grid coordinates along varying parameter axes across presets."""
    if len(presets) <= 1:
        return {idx: {} for idx in presets}

    flattened: dict[int, dict[str, str]] = {}
    all_keys: set[str] = set()
    for idx, preset in presets.items():
        flat = _flatten_json(preset.model_dump(mode="json"))
        canonical = {
            k: json.dumps(v, sort_keys=True, default=str) for k, v in flat.items()
        }
        flattened[idx] = canonical
        all_keys.update(canonical.keys())

    varying_axes: dict[str, dict[str, int]] = {}
    for key in sorted(all_keys):
        distinct = {flattened[idx].get(key, "null") for idx in presets}
        if len(distinct) > 1:
            ordered = _sort_axis_values(distinct)
            varying_axes[key] = {val: pos for pos, val in enumerate(ordered)}

    coords: dict[int, dict[str, int]] = {}
    for idx in presets:
        coords[idx] = {
            axis: value_map[flattened[idx].get(axis, "null")]
            for axis, value_map in varying_axes.items()
        }
    return coords


def evaluate_quality_gates(
    metrics: PresetMetrics, config: OOSSelectionConfig
) -> list[str]:
    """Return list of failed hard quality gate descriptions (empty means passed)."""
    reasons: list[str] = []
    if metrics.trade_count < config.min_trades:
        reasons.append(f"trade_count={metrics.trade_count} < min_trades={config.min_trades}")
    if metrics.max_drawdown > config.max_drawdown:
        reasons.append(
            f"max_drawdown={metrics.max_drawdown:.4f} > max_drawdown={config.max_drawdown:.4f}"
        )
    if metrics.profit_factor < config.min_profit_factor:
        reasons.append(
            f"profit_factor={metrics.profit_factor:.4f} < min_profit_factor={config.min_profit_factor:.4f}"
        )
    if metrics.win_rate < config.min_win_rate:
        reasons.append(
            f"win_rate={metrics.win_rate:.4f} < min_win_rate={config.min_win_rate:.4f}"
        )
    if config.require_positive_return and metrics.total_return <= 0.0:
        reasons.append(f"total_return={metrics.total_return:.4f} <= 0")
    return reasons


class PresetSelector(Protocol):
    def select(
        self,
        metrics_list: Sequence[PresetMetrics],
        *,
        sweep_coords: Mapping[int, dict[str, int]],
        config: OOSSelectionConfig,
    ) -> list[PresetEvaluation]: ...


def _finalize_rankings(
    raw_entries: list[
        tuple[
            PresetMetrics,
            bool,
            list[str],
            float,
            float | None,
            int,
            float,
            dict[str, int],
        ]
    ],
    config: OOSSelectionConfig,
) -> list[PresetEvaluation]:
    if not raw_entries:
        return []

    qualifying = [e for e in raw_entries if e[1]]
    use_fallback = not qualifying and config.allow_fallback
    pool = qualifying if qualifying else (raw_entries if use_fallback else [])

    # Sort descending by (final_score, base_score), tie-break by lower preset_index
    ranked_pool = sorted(
        pool,
        key=lambda e: (-e[6], -e[3], e[0].preset_index),
    )
    rank_map: dict[int, int] = {
        entry[0].preset_index: rank for rank, entry in enumerate(ranked_pool, start=1)
    }
    selected_indices: set[int] = {
        entry[0].preset_index for entry in ranked_pool[: config.top_k]
    }

    evaluations: list[PresetEvaluation] = []
    for (
        metrics,
        passed_gates,
        failed_reasons,
        base_score,
        neighbor_score,
        neighbor_count,
        final_score,
        coords,
    ) in raw_entries:
        idx = metrics.preset_index
        is_selected = idx in selected_indices
        evaluations.append(
            PresetEvaluation(
                metrics=metrics,
                passed_gates=passed_gates,
                failed_gate_reasons=failed_reasons,
                base_score=base_score,
                neighbor_score=neighbor_score,
                neighbor_count=neighbor_count,
                final_score=final_score,
                rank=rank_map.get(idx),
                selected=is_selected,
                is_fallback=use_fallback and is_selected,
                sweep_coords=coords,
            )
        )

    evaluations.sort(
        key=lambda ev: (
            0 if ev.selected else 1,
            ev.rank if ev.rank is not None else 10**9,
            -ev.final_score,
            ev.metrics.preset_index,
        )
    )
    return evaluations


class PlateauRiskSelector:
    """Quality gates + risk-adjusted score blended with sweep-neighborhood plateau stability."""

    @staticmethod
    def _base_score(metrics: PresetMetrics) -> float:
        calmar_clamped = max(-5.0, min(5.0, metrics.calmar_ratio))
        dsr = (
            metrics.deflated_sharpe_ratio
            if metrics.deflated_sharpe_ratio is not None
            else 0.0
        )
        return 0.50 * metrics.sharpe_ratio + 0.30 * calmar_clamped + 0.20 * dsr

    @staticmethod
    def _find_neighbors(
        target_idx: int,
        coords: Mapping[int, dict[str, int]],
    ) -> list[int]:
        target = coords.get(target_idx)
        if not target:
            return []
        axes = list(target.keys())
        neighbors: list[int] = []
        for other_idx, other_coord in coords.items():
            if other_idx == target_idx or not other_coord:
                continue
            max_dist = max(abs(target[a] - other_coord.get(a, target[a])) for a in axes)
            if 1 <= max_dist <= 1:
                neighbors.append(other_idx)
        return neighbors

    def select(
        self,
        metrics_list: Sequence[PresetMetrics],
        *,
        sweep_coords: Mapping[int, dict[str, int]],
        config: OOSSelectionConfig,
    ) -> list[PresetEvaluation]:
        base_scores = {m.preset_index: self._base_score(m) for m in metrics_list}
        raw_entries: list[
            tuple[
                PresetMetrics,
                bool,
                list[str],
                float,
                float | None,
                int,
                float,
                dict[str, int],
            ]
        ] = []

        for metrics in metrics_list:
            idx = metrics.preset_index
            failed = evaluate_quality_gates(metrics, config)
            base = base_scores[idx]
            neighbor_ids = [
                nid
                for nid in self._find_neighbors(idx, sweep_coords)
                if nid in base_scores
            ]
            if neighbor_ids:
                neighbor_score: float | None = float(
                    statistics.median(base_scores[nid] for nid in neighbor_ids)
                )
                final = (
                    1.0 - config.plateau_weight
                ) * base + config.plateau_weight * neighbor_score
            else:
                neighbor_score = None
                final = base

            raw_entries.append(
                (
                    metrics,
                    len(failed) == 0,
                    failed,
                    base,
                    neighbor_score,
                    len(neighbor_ids),
                    final,
                    dict(sweep_coords.get(idx, {})),
                )
            )
        return _finalize_rankings(raw_entries, config)


class CompositeSelector:
    """Quality gates + weighted multi-objective composite score (Sharpe, Calmar, Profit Factor)."""

    def select(
        self,
        metrics_list: Sequence[PresetMetrics],
        *,
        sweep_coords: Mapping[int, dict[str, int]],
        config: OOSSelectionConfig,
    ) -> list[PresetEvaluation]:
        raw_entries: list[
            tuple[
                PresetMetrics,
                bool,
                list[str],
                float,
                float | None,
                int,
                float,
                dict[str, int],
            ]
        ] = []
        for metrics in metrics_list:
            failed = evaluate_quality_gates(metrics, config)
            calmar_clamped = max(-5.0, min(5.0, metrics.calmar_ratio))
            pf_clamped = max(0.0, min(5.0, metrics.profit_factor))
            score = (
                0.45 * metrics.sharpe_ratio
                + 0.35 * calmar_clamped
                + 0.20 * pf_clamped
            )
            raw_entries.append(
                (
                    metrics,
                    len(failed) == 0,
                    failed,
                    score,
                    None,
                    0,
                    score,
                    dict(sweep_coords.get(metrics.preset_index, {})),
                )
            )
        return _finalize_rankings(raw_entries, config)


class SharpeSelector:
    """Quality gates + pure Sharpe ratio ranking."""

    def select(
        self,
        metrics_list: Sequence[PresetMetrics],
        *,
        sweep_coords: Mapping[int, dict[str, int]],
        config: OOSSelectionConfig,
    ) -> list[PresetEvaluation]:
        raw_entries: list[
            tuple[
                PresetMetrics,
                bool,
                list[str],
                float,
                float | None,
                int,
                float,
                dict[str, int],
            ]
        ] = []
        for metrics in metrics_list:
            failed = evaluate_quality_gates(metrics, config)
            score = metrics.sharpe_ratio
            raw_entries.append(
                (
                    metrics,
                    len(failed) == 0,
                    failed,
                    score,
                    None,
                    0,
                    score,
                    dict(sweep_coords.get(metrics.preset_index, {})),
                )
            )
        return _finalize_rankings(raw_entries, config)


SELECTOR_REGISTRY: dict[OOSSelectorName, PresetSelector] = {
    "plateau_risk": PlateauRiskSelector(),
    "composite": CompositeSelector(),
    "sharpe": SharpeSelector(),
}
