"""Search-space extraction, immutable trial binding, and seeded samplers."""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

import indicator.builtins  # noqa: F401 - register built-in plugins
from indicator.contract import (
    Categorical,
    FloatRange,
    IndicatorPlugin,
    IntRange,
    SearchSpaceSpec,
)
from indicator.plugins.registry import get_indicator_plugin
from preset.schemas import PresetSpec
from trading_signal.contract import SignalPlugin
from trading_signal.plugins.registry import get_signal_plugin

AxisSection = Literal["indicator", "watchlist", "signal", "scoring", "risk", "override"]
SamplerKind = Literal["optuna_tpe", "random", "grid"]

_SPACE_ADAPTER: TypeAdapter[SearchSpaceSpec] = TypeAdapter(SearchSpaceSpec)


class ParameterAxis(BaseModel):
    """Single optimizable parameter axis extracted from a ``PresetSpec``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    section: AxisSection
    space: SearchSpaceSpec


def _axis_from_field(field_info: Any, path: str, section: AxisSection) -> ParameterAxis | None:
    extra = getattr(field_info, "json_schema_extra", None)
    if not isinstance(extra, Mapping):
        return None
    raw_space = extra.get("search_space")
    if raw_space is None:
        return None
    space = _SPACE_ADAPTER.validate_python(raw_space)
    return ParameterAxis(path=path, section=section, space=space)


def _infer_override_section(path: str) -> AxisSection:
    if path.startswith("indicators."):
        return "indicator"
    if path.startswith("watchlist."):
        return "watchlist"
    if path.startswith("signals."):
        return "signal"
    if path.startswith("scoring."):
        return "scoring"
    if path.startswith("sizing_and_risk."):
        return "risk"
    return "override"


def extract_search_axes(
    spec: PresetSpec,
    *,
    indicator_lookup: Callable[[str], IndicatorPlugin[Any]] | None = None,
    signal_lookup: Callable[[str], SignalPlugin[Any]] | None = None,
) -> tuple[ParameterAxis, ...]:
    """Extract all declared ``SearchSpaceSpec`` axes from ``spec``."""
    ind_lookup = indicator_lookup or get_indicator_plugin
    sig_lookup = signal_lookup or get_signal_plugin

    axes_by_path: dict[str, ParameterAxis] = {}

    for binding in spec.indicators:
        try:
            plugin = ind_lookup(binding.plugin_name)
        except KeyError:
            continue
        for fname, finfo in plugin.params_model.model_fields.items():
            axis = _axis_from_field(
                finfo, f"indicators.{binding.id}.params.{fname}", "indicator"
            )
            if axis is not None:
                axes_by_path[axis.path] = axis

    for idx, rule in enumerate(spec.watchlist.rules):
        if rule.search_space is not None:
            path = f"watchlist.rules.{idx}.threshold"
            axes_by_path[path] = ParameterAxis(
                path=path, section="watchlist", space=rule.search_space
            )

    for binding in spec.signals:
        try:
            plugin = sig_lookup(binding.plugin_name)
        except KeyError:
            continue
        for fname, finfo in plugin.params_model.model_fields.items():
            axis = _axis_from_field(
                finfo, f"signals.{binding.id}.params.{fname}", "signal"
            )
            if axis is not None:
                axes_by_path[axis.path] = axis

    for weight_key, space in spec.scoring.weight_sweeps.items():
        path = f"scoring.weights.{weight_key}"
        axes_by_path[path] = ParameterAxis(
            path=path, section="scoring", space=space
        )

    for path, space in spec.optimization.parameter_overrides.items():
        axes_by_path[path] = ParameterAxis(
            path=path, section=_infer_override_section(path), space=space
        )

    return tuple(axes_by_path.values())


def _apply_path(data: dict[str, Any], path: str, value: object) -> None:
    parts = path.split(".")
    if len(parts) < 2:
        raise ValueError(f"Invalid parameter path {path!r}.")
    root = parts[0]

    if root == "indicators" and len(parts) == 4 and parts[2] == "params":
        target_id, field_name = parts[1], parts[3]
        for ind in data["indicators"]:
            if ind["id"] == target_id:
                ind["params"] = {**ind.get("params", {}), field_name: value}
                return
        raise ValueError(f"Unknown indicator alias {target_id!r} in path {path!r}.")

    if root == "signals" and len(parts) == 4 and parts[2] == "params":
        target_id, field_name = parts[1], parts[3]
        for sig in data["signals"]:
            if sig["id"] == target_id:
                sig["params"] = {**sig.get("params", {}), field_name: value}
                return
        raise ValueError(f"Unknown signal alias {target_id!r} in path {path!r}.")

    if root == "watchlist" and len(parts) == 4 and parts[1] == "rules":
        idx = int(parts[2])
        field_name = parts[3]
        rules = data["watchlist"]["rules"]
        if not (0 <= idx < len(rules)):
            raise ValueError(f"Watchlist rule index {idx} out of range in path {path!r}.")
        rules[idx][field_name] = value
        return

    if root == "scoring" and parts[1] == "weights" and len(parts) >= 3:
        weight_key = ".".join(parts[2:])
        data["scoring"]["weights"] = {
            **data["scoring"].get("weights", {}),
            weight_key: value,
        }
        return

    # Generic nested attribute/dict assignment (e.g. scoring.min_composite_score, sizing_and_risk.intraday_risk_ratio)
    cursor: Any = data
    for key in parts[:-1]:
        if isinstance(cursor, dict) and key in cursor:
            cursor = cursor[key]
        else:
            raise ValueError(f"Invalid parameter path segment {key!r} in {path!r}.")
    cursor[parts[-1]] = value


def bind_trial_preset(
    base_preset: PresetSpec,
    params: Mapping[str, object],
) -> PresetSpec:
    """Return a strictly validated ``PresetSpec`` copy with ``params`` applied."""
    raw = base_preset.model_dump(mode="python")
    # Convert tuples of dicts to mutable lists for indexed edits.
    raw["indicators"] = [dict(item) for item in raw["indicators"]]
    raw["signals"] = [dict(item) for item in raw["signals"]]
    raw["watchlist"] = dict(raw["watchlist"])
    raw["watchlist"]["rules"] = [dict(item) for item in raw["watchlist"]["rules"]]
    raw["scoring"] = dict(raw["scoring"])
    raw["sizing_and_risk"] = dict(raw["sizing_and_risk"])

    for path, value in params.items():
        _apply_path(raw, path, value)

    return PresetSpec.model_validate(raw)


def _grid_values_for_space(space: SearchSpaceSpec) -> list[object]:
    if isinstance(space, Categorical):
        return list(space.choices)
    if isinstance(space, IntRange):
        return list(range(space.low, space.high + 1, space.step))
    assert isinstance(space, FloatRange)
    if space.step is None:
        if space.low == space.high:
            return [space.low]
        mid = (space.low + space.high) / 2.0
        return [space.low, mid, space.high]
    values: list[float] = []
    cur = space.low
    while cur <= space.high + 1e-12:
        values.append(round(min(cur, space.high), 10))
        cur += space.step
    return list(values)


def _sample_one_stdlib(space: SearchSpaceSpec, rng: random.Random) -> object:
    if isinstance(space, Categorical):
        return rng.choice(space.choices)
    if isinstance(space, IntRange):
        choices = list(range(space.low, space.high + 1, space.step))
        return rng.choice(choices)
    assert isinstance(space, FloatRange)
    if space.log:
        val = math.exp(rng.uniform(math.log(space.low), math.log(space.high)))
    else:
        val = rng.uniform(space.low, space.high)
    if space.step is not None:
        steps = round((val - space.low) / space.step)
        val = min(space.high, max(space.low, space.low + steps * space.step))
    return float(val)


def sample_trial_vectors(
    axes: Sequence[ParameterAxis],
    *,
    sampler: SamplerKind = "optuna_tpe",
    n_trials: int = 10,
    seed: int = 42,
) -> tuple[dict[str, object], ...]:
    """Generate deterministic trial parameter vectors for a fixed ``seed``."""
    if not axes or n_trials <= 0:
        return tuple({} for _ in range(max(0, n_trials)))

    if sampler == "grid":
        grid_lists = [_grid_values_for_space(axis.space) for axis in axes]
        combos = list(itertools.product(*grid_lists))
        rng = random.Random(seed)
        if len(combos) > n_trials:
            # Deterministic order controlled by seed when capping grid size
            combos = rng.sample(combos, n_trials)
        return tuple(
            {axis.path: val for axis, val in zip(axes, combo, strict=True)}
            for combo in combos
        )

    try:
        import optuna  # type: ignore[import-not-found]

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        optuna_sampler = (
            optuna.samplers.TPESampler(seed=seed)
            if sampler == "optuna_tpe"
            else optuna.samplers.RandomSampler(seed=seed)
        )
        study = optuna.create_study(direction="maximize", sampler=optuna_sampler)
        vectors: list[dict[str, object]] = []
        for _ in range(n_trials):
            trial = study.ask()
            vec: dict[str, object] = {}
            for axis in axes:
                sp = axis.space
                if isinstance(sp, Categorical):
                    vec[axis.path] = trial.suggest_categorical(axis.path, list(sp.choices))
                elif isinstance(sp, IntRange):
                    vec[axis.path] = trial.suggest_int(
                        axis.path, sp.low, sp.high, step=sp.step, log=sp.log
                    )
                else:
                    vec[axis.path] = trial.suggest_float(
                        axis.path, sp.low, sp.high, step=sp.step, log=sp.log
                    )
            vectors.append(vec)
            study.tell(trial, 0.0)
        return tuple(vectors)
    except ImportError:
        rng = random.Random(seed)
        return tuple(
            {axis.path: _sample_one_stdlib(axis.space, rng) for axis in axes}
            for _ in range(n_trials)
        )


__all__ = [
    "AxisSection",
    "ParameterAxis",
    "SamplerKind",
    "bind_trial_preset",
    "extract_search_axes",
    "sample_trial_vectors",
]
