from __future__ import annotations

from itertools import product
from typing import Any

from pydantic import BaseModel

from preset.schemas import Preset
from schemas import SweepConfig

type FieldPath = tuple[str | int, ...]
type SweepEntry = tuple[FieldPath, str | int, SweepConfig]


def _find_sweeps(obj: object, path: FieldPath = ()) -> list[SweepEntry]:
    """Recursively collect ``(parent_path, sweep_field, sweep_config)`` entries.

    Supports both a single ``SweepConfig`` and a ``list[SweepConfig]`` attached
    to a field on a Pydantic model or dict.
    """
    found: list[SweepEntry] = []

    if isinstance(obj, BaseModel):
        for name, value in obj:
            if isinstance(value, SweepConfig):
                found.append((path, name, value))
            elif isinstance(value, list) and value and all(
                isinstance(item, SweepConfig) for item in value
            ):
                for item in value:
                    found.append((path, name, item))
            else:
                found.extend(_find_sweeps(value, path + (name,)))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            found.extend(_find_sweeps(item, path + (i,)))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, (str, int)):
                continue
            if isinstance(v, SweepConfig):
                found.append((path, k, v))
            elif isinstance(v, list) and v and all(
                isinstance(item, SweepConfig) for item in v
            ):
                for item in v:
                    found.append((path, k, item))
            else:
                found.extend(_find_sweeps(v, path + (k,)))

    return found


def _get_at(root: object, path: FieldPath) -> Any:
    obj: Any = root
    for step in path:
        if isinstance(obj, dict) or isinstance(step, int):
            obj = obj[step]
        else:
            obj = getattr(obj, step)
    return obj


def expand_preset(preset: Preset) -> list[Preset]:
    """Expand all ``SweepConfig`` axes on ``preset`` into concrete preset copies."""
    sweeps = _find_sweeps(preset)
    if not sweeps:
        return [preset.model_copy(deep=True)]

    axes: list[list[tuple[FieldPath, str | int, str, Any]]] = []
    for parent_path, sweep_field, sweep in sweeps:
        parent_sample = _get_at(preset, parent_path)
        if not sweep.values:
            raise ValueError(
                f"SweepConfig for '{sweep.field_name}' at path {parent_path} must have at least one value."
            )
        if isinstance(parent_sample, dict):
            if sweep.field_name not in parent_sample:
                raise ValueError(
                    f"Sweep target key '{sweep.field_name}' does not exist in dict at path {parent_path}."
                )
        elif not hasattr(parent_sample, sweep.field_name):
            raise ValueError(
                f"Sweep target field '{sweep.field_name}' does not exist on "
                f"{type(parent_sample).__name__} at path {parent_path}."
            )
        axes.append(
            [(parent_path, sweep_field, sweep.field_name, v) for v in sweep.values]
        )

    results: list[Preset] = []
    for combo in product(*axes):
        new_root = preset.model_copy(deep=True)
        for parent_path, sweep_field, target_field, value in combo:
            parent = _get_at(new_root, parent_path)
            if isinstance(parent, dict):
                parent[target_field] = value
                parent[sweep_field] = None
            else:
                setattr(parent, target_field, value)
                if isinstance(sweep_field, str):
                    setattr(parent, sweep_field, None)
        results.append(Preset.model_validate(new_root.model_dump()))

    return results
