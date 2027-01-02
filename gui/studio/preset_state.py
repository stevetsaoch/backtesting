"""Bi-directional Preset Studio state, CRUD, trial estimator, and screener handoff."""

from __future__ import annotations

import datetime
import math
import tomllib
from pathlib import Path

from indicator.contract import Categorical, FloatRange, IntRange
from indicator.runtime import IndicatorBinding
from market_data.summary.screener_models import ScreenerFilterSpec
from optimization.search_space import extract_search_axes
from preset.io import (
    DEFAULT_PRESETS_DIR,
    dump_preset_toml,
    load_preset_spec,
    save_preset_spec,
    validate_preset_integrity,
)
from preset.schemas import PresetSpec, UniversePreFilterConfig, UniverseSpec
from trading_signal.contract import SignalBindingSpec
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec


class SharedScreenerDraft:
    """In-memory handoff carrying a ``ScreenerFilterSpec`` from ``/summary``."""

    def __init__(self) -> None:
        self._spec: ScreenerFilterSpec | None = None

    def set(self, spec: ScreenerFilterSpec) -> None:
        self._spec = spec.model_copy(deep=True)

    def get(self) -> ScreenerFilterSpec | None:
        return self._spec.model_copy(deep=True) if self._spec is not None else None

    def pop(self) -> ScreenerFilterSpec | None:
        current = self._spec
        self._spec = None
        return current.model_copy(deep=True) if current is not None else None

    def clear(self) -> None:
        self._spec = None


SHARED_SCREENER_DRAFT = SharedScreenerDraft()


def _default_preset_spec(name: str = "new_preset") -> PresetSpec:
    return PresetSpec(
        name=name,
        description="Preset authored in Preset Studio.",
        market_timezone="America/New_York",
        indicators=(
            IndicatorBinding(id="session_high", plugin_name="session_high"),
            IndicatorBinding(id="session_low", plugin_name="session_low"),
        ),
        watchlist=WatchlistSpec(
            cadence=WatchlistCadenceSpec(
                mode="fixed_time",
                snapshot_time_local=datetime.time(10, 30),
            ),
            rules=(
                WatchlistRule(
                    column="session_high.value",
                    operator="gt",
                    threshold=0.0,
                ),
            ),
        ),
        signals=(
            SignalBindingSpec(
                id="orb_entry",
                plugin_name="orb_breakout_entry",
                params={
                    "session_high_key": "session_high.value",
                    "session_low_key": "session_low.value",
                },
            ),
        ),
    )


class PresetStudioState:
    """Manages ``preset/presets/*.toml`` CRUD and form <-> TOML synchronization."""

    def __init__(
        self,
        *,
        presets_dir: Path | None = None,
        initial_spec: PresetSpec | None = None,
    ) -> None:
        self._presets_dir = presets_dir or DEFAULT_PRESETS_DIR
        self._spec: PresetSpec = initial_spec or _default_preset_spec()
        self._toml_text: str = dump_preset_toml(self._spec)
        self._errors: list[str] = []
        self._dirty: bool = False
        self._revalidate()

    @property
    def presets_dir(self) -> Path:
        return self._presets_dir

    @property
    def spec(self) -> PresetSpec:
        return self._spec

    @property
    def toml_text(self) -> str:
        return self._toml_text

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(self._errors)

    @property
    def is_valid(self) -> bool:
        return not self._errors

    @property
    def dirty(self) -> bool:
        return self._dirty

    def _revalidate(self) -> None:
        self._errors.clear()
        try:
            validate_preset_integrity(self._spec)
        except Exception as exc:  # noqa: BLE001 - surface diagnostics inline
            self._errors.append(str(exc))

    def list_presets(self) -> list[str]:
        if not self._presets_dir.is_dir():
            return []
        return sorted(
            p.stem
            for p in self._presets_dir.glob("*.toml")
            if not p.name.startswith("_")
        )

    def new_preset(self, name: str = "new_preset") -> PresetSpec:
        self._spec = _default_preset_spec(name)
        self._toml_text = dump_preset_toml(self._spec)
        self._dirty = True
        self._revalidate()
        return self._spec

    def clone_preset(self, new_name: str) -> PresetSpec:
        self._spec = self._spec.model_copy(update={"name": new_name.strip()})
        self._toml_text = dump_preset_toml(self._spec)
        self._dirty = True
        self._revalidate()
        return self._spec

    def load_preset(self, name_or_path: str | Path) -> PresetSpec:
        self._spec = load_preset_spec(name_or_path, presets_dir=self._presets_dir)
        self._toml_text = dump_preset_toml(self._spec)
        self._dirty = False
        self._revalidate()
        return self._spec

    def save_preset(self, filename: str | None = None) -> Path:
        if self._errors:
            raise ValueError(
                "Cannot save invalid PresetSpec:\n" + "\n".join(self._errors)
            )
        self._revalidate()
        if self._errors:
            raise ValueError(
                "Cannot save invalid PresetSpec:\n" + "\n".join(self._errors)
            )
        stem = (filename or self._spec.name).strip()
        if stem.endswith(".toml"):
            stem = stem[:-5]
        target = self._presets_dir / f"{stem}.toml"
        saved = save_preset_spec(self._spec, target)
        self._dirty = False
        return saved

    def delete_preset(self, name: str) -> bool:
        stem = name[:-5] if name.endswith(".toml") else name
        target = self._presets_dir / f"{stem}.toml"
        if not target.is_file():
            return False
        target.unlink()
        return True

    def update_spec(self, spec: PresetSpec) -> None:
        """Apply a structured form mutation and regenerate TOML text."""
        self._spec = spec
        self._toml_text = dump_preset_toml(spec)
        self._dirty = True
        self._revalidate()

    def apply_toml_text(self, raw_toml: str) -> bool:
        """Parse raw TOML edits back into ``spec``, surfacing errors without losing state."""
        self._toml_text = raw_toml
        self._dirty = True
        try:
            parsed = tomllib.loads(raw_toml)
            new_spec = PresetSpec.model_validate(parsed)
            validate_preset_integrity(new_spec)
        except Exception as exc:  # noqa: BLE001 - show parse/schema/integrity errors
            self._errors = [str(exc)]
            return False
        self._spec = new_spec
        self._errors = []
        return True

    def attach_screener_spec(self, screener_spec: ScreenerFilterSpec) -> PresetSpec:
        """Attach a ``/summary`` ``ScreenerFilterSpec`` into ``spec.universe.prefilter``."""
        prefilter = UniversePreFilterConfig(
            enabled=True,
            spec=screener_spec.model_copy(deep=True),
        )
        new_universe = UniverseSpec(
            symbols=self._spec.universe.symbols,
            exchanges=self._spec.universe.exchanges,
            prefilter=prefilter,
        )
        updated = self._spec.model_copy(update={"universe": new_universe})
        self.update_spec(updated)
        return updated

    def estimate_trial_count(self) -> int:
        """Estimate trial breadth for the active optimization sampler."""
        opt = self._spec.optimization
        if not opt.enabled:
            return 1
        if opt.sampler != "grid":
            return opt.n_trials
        axes = extract_search_axes(self._spec)
        if not axes:
            return 1
        total = 1
        for axis in axes:
            sp = axis.space
            if isinstance(sp, Categorical):
                count = len(sp.choices)
            elif isinstance(sp, IntRange):
                count = max(1, ((sp.high - sp.low) // sp.step) + 1)
            else:
                assert isinstance(sp, FloatRange)
                count = (
                    max(1, int(math.floor((sp.high - sp.low) / sp.step)) + 1)
                    if sp.step is not None
                    else 3
                )
            total *= count
        return total


__all__ = [
    "PresetStudioState",
    "SHARED_SCREENER_DRAFT",
    "SharedScreenerDraft",
]
