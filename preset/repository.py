from __future__ import annotations

from itertools import product
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel

from mixin.mixin import FileNameMixin
from preset.schemas import PresetOutbound
from schemas import SweepConfig

type FieldPath = tuple[str | int, ...]


def _find_sweeps(
    obj: object, path: FieldPath = ()
) -> list[tuple[FieldPath, SweepConfig]]:
    found: list[tuple[FieldPath, SweepConfig]] = []

    if isinstance(obj, SweepConfig):
        found.append((path, obj))
        return found

    if isinstance(obj, BaseModel):
        for name, value in obj:
            found.extend(_find_sweeps(value, path + (name,)))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            found.extend(_find_sweeps(item, path + (i,)))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, (str, int)):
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


def expand_preset(preset: PresetOutbound) -> list[PresetOutbound]:
    """Expand all ``SweepConfig`` axes on ``preset`` into concrete preset copies."""
    sweeps = _find_sweeps(preset)
    if not sweeps:
        return [preset.model_copy(deep=True)]

    axes: list[list[tuple[FieldPath, str | int, str, Any]]] = []
    for sweep_path, sweep in sweeps:
        if not sweep_path:
            raise ValueError("SweepConfig cannot be the root object.")
        parent_path = sweep_path[:-1]
        sweep_field = sweep_path[-1]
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

    results: list[PresetOutbound] = []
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
        results.append(PresetOutbound.model_validate(new_root.model_dump()))

    return results


class PresetRepository(FileNameMixin):
    """Legacy/utility Parquet exporter for expanded presets."""

    def __init__(
        self, root_dir: Path, preset_pairs: dict[str, PresetOutbound]
    ) -> None:
        self._preset_pairs: dict[str, PresetOutbound] = preset_pairs
        self._root_dir: Path = root_dir
        self._file_name: str = self.PRESETS_PARQUET

    def save_presets(self) -> None:
        """Save expanded presets to ``root_dir / <name> / presets.parquet``."""
        self._root_dir.mkdir(parents=True, exist_ok=True)

        for name, preset in self._preset_pairs.items():
            file_dir = self._root_dir / name
            file_dir.mkdir(parents=True, exist_ok=True)
            flat_preset = expand_preset(preset)
            data = pd.DataFrame([p.model_dump() for p in flat_preset])
            data.to_parquet(
                path=file_dir / self._file_name,
                engine="pyarrow",
                compression="snappy",
                index=False,
            )
