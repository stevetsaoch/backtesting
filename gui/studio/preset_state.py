"""Bi-directional Preset Studio state, CRUD, trial estimator, and screener handoff."""

from __future__ import annotations

import datetime
import math
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from candidate.scoring import MultiFactorScoringSpec
from indicator.contract import Categorical, FloatRange, IntRange
from indicator.plugins.registry import get_indicator_plugin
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
from preset.schemas import (
    FeedSubscriptionSpec,
    OptimizationSpec,
    PresetSpec,
    SizingAndRiskSpec,
    UniversePreFilterConfig,
    UniverseSpec,
    WalkForwardSpec,
)
from trading_signal.contract import SignalBindingSpec
from trading_signal.plugins.registry import discover_signal_plugins, get_signal_plugin
from watchlist.schemas import WatchlistCadenceSpec, WatchlistRule, WatchlistSpec


@dataclass(frozen=True)
class ScreenerDraftEntry:
    """Timestamped screener draft stored in ``ScreenerDraftStore``."""

    spec: ScreenerFilterSpec
    created_at_monotonic: float


class ScreenerDraftStore:
    """Thread-safe keyed TTL store for ``/summary`` -> ``/studio/presets`` handoffs."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 300.0,
        max_entries: int = 32,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_entries = max(1, max_entries)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.RLock()
        self._entries: dict[str, ScreenerDraftEntry] = {}

    def _evict_expired(self, now: float) -> None:
        expired = [
            token
            for token, entry in self._entries.items()
            if (now - entry.created_at_monotonic) > self._ttl_seconds
        ]
        for token in expired:
            self._entries.pop(token, None)

    def put(self, spec: ScreenerFilterSpec) -> str:
        """Store a deep copy of ``spec`` under a fresh token and return it."""
        with self._lock:
            now = self._clock()
            self._evict_expired(now)
            while len(self._entries) >= self._max_entries:
                oldest_key = next(iter(self._entries))
                self._entries.pop(oldest_key, None)
            token = uuid.uuid4().hex[:16]
            self._entries[token] = ScreenerDraftEntry(
                spec=spec.model_copy(deep=True),
                created_at_monotonic=now,
            )
            return token

    def get(self, token: str) -> ScreenerFilterSpec | None:
        with self._lock:
            self._evict_expired(self._clock())
            entry = self._entries.get(token)
            return entry.spec.model_copy(deep=True) if entry is not None else None

    def pop(self, token: str) -> ScreenerFilterSpec | None:
        with self._lock:
            self._evict_expired(self._clock())
            entry = self._entries.pop(token, None)
            return entry.spec.model_copy(deep=True) if entry is not None else None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class PresetValidationSummary(BaseModel):
    """Snapshot of current validation status, live keys, and trial estimate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_valid: bool
    errors: tuple[str, ...] = ()
    output_keys: tuple[str, ...] = ()
    factor_keys: tuple[str, ...] = ()
    estimated_trials: int = 1


_UNSET: Final[object] = object()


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


SCREENER_DRAFT_STORE = ScreenerDraftStore()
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
        return self.update_universe(prefilter=prefilter)

    def update_universe(
        self,
        *,
        symbols: Sequence[str] | None = None,
        exchanges: Sequence[str] | None = None,
        prefilter: UniversePreFilterConfig | None | object = _UNSET,
    ) -> PresetSpec:
        """Update universe symbols, exchanges, and/or prefilter configuration."""
        cur = self._spec.universe
        if prefilter is _UNSET:
            next_prefilter: UniversePreFilterConfig | None = cur.prefilter
        elif prefilter is None or isinstance(prefilter, UniversePreFilterConfig):
            next_prefilter = prefilter
        else:
            raise TypeError(
                f"Expected UniversePreFilterConfig or None for prefilter, got {type(prefilter).__name__}."
            )
        new_universe = UniverseSpec(
            symbols=tuple(s.strip() for s in symbols if s.strip())
            if symbols is not None
            else cur.symbols,
            exchanges=tuple(e.strip() for e in exchanges if e.strip())
            if exchanges is not None
            else cur.exchanges,
            prefilter=next_prefilter,
        )
        updated = self._spec.model_copy(update={"universe": new_universe})
        self.update_spec(updated)
        return updated

    def add_catalog_feed(self, feed: FeedSubscriptionSpec) -> PresetSpec:
        """Append a ``FeedSubscriptionSpec`` to ``spec.catalog_feeds``."""
        updated = self._spec.model_copy(
            update={"catalog_feeds": (*self._spec.catalog_feeds, feed)}
        )
        self.update_spec(updated)
        return updated

    def remove_catalog_feed(self, index: int) -> PresetSpec:
        """Remove a catalog feed subscription by index."""
        feeds = list(self._spec.catalog_feeds)
        if not (0 <= index < len(feeds)):
            raise IndexError(f"Catalog feed index {index} out of range.")
        feeds.pop(index)
        updated = self._spec.model_copy(update={"catalog_feeds": tuple(feeds)})
        self.update_spec(updated)
        return updated

    def upsert_indicator(self, binding: IndicatorBinding) -> PresetSpec:
        """Insert or replace an ``IndicatorBinding`` keyed by ``binding.id``."""
        items = list(self._spec.indicators)
        for i, existing in enumerate(items):
            if existing.id == binding.id:
                items[i] = binding
                break
        else:
            items.append(binding)
        updated = self._spec.model_copy(update={"indicators": tuple(items)})
        self.update_spec(updated)
        return updated

    def remove_indicator(self, binding_id: str) -> PresetSpec:
        """Remove an ``IndicatorBinding`` by id and revalidate downstream references."""
        items = tuple(b for b in self._spec.indicators if b.id != binding_id)
        updated = self._spec.model_copy(update={"indicators": items})
        self.update_spec(updated)
        return updated

    def available_output_keys(self) -> tuple[str, ...]:
        """Derive ``'binding_id.output_name'`` keys from current indicator bindings."""
        keys: list[str] = []
        for binding in self._spec.indicators:
            try:
                plugin = get_indicator_plugin(binding.plugin_name)
                params = plugin.params_model.model_validate(binding.params)
                for out in plugin.outputs_for(params):
                    keys.append(f"{binding.id}.{out.name}")
            except (KeyError, TypeError, ValueError):
                keys.append(f"{binding.id}.value")
        return tuple(dict.fromkeys(keys))

    def update_watchlist_cadence(self, cadence: WatchlistCadenceSpec) -> PresetSpec:
        """Update the watchlist refresh cadence."""
        updated = self._spec.model_copy(
            update={"watchlist": self._spec.watchlist.model_copy(update={"cadence": cadence})}
        )
        self.update_spec(updated)
        return updated

    def upsert_watchlist_rule(
        self, rule: WatchlistRule, index: int | None = None
    ) -> PresetSpec:
        """Append a watchlist rule or replace an existing rule at ``index``."""
        rules = list(self._spec.watchlist.rules)
        if index is None:
            rules.append(rule)
        elif 0 <= index < len(rules):
            rules[index] = rule
        else:
            raise IndexError(f"Watchlist rule index {index} out of range.")
        updated = self._spec.model_copy(
            update={
                "watchlist": self._spec.watchlist.model_copy(
                    update={"rules": tuple(rules)}
                )
            }
        )
        self.update_spec(updated)
        return updated

    def remove_watchlist_rule(self, index: int) -> PresetSpec:
        """Remove a watchlist rule by index."""
        rules = list(self._spec.watchlist.rules)
        if not (0 <= index < len(rules)):
            raise IndexError(f"Watchlist rule index {index} out of range.")
        rules.pop(index)
        updated = self._spec.model_copy(
            update={
                "watchlist": self._spec.watchlist.model_copy(
                    update={"rules": tuple(rules)}
                )
            }
        )
        self.update_spec(updated)
        return updated

    def update_watchlist_hook(
        self,
        hook_name: str | None,
        params: Mapping[str, object] | None = None,
    ) -> PresetSpec:
        """Set or clear the optional custom watchlist hook and its parameters."""
        cleaned = hook_name.strip() if hook_name and hook_name.strip() else None
        updated = self._spec.model_copy(
            update={
                "watchlist": self._spec.watchlist.model_copy(
                    update={
                        "custom_hook": cleaned,
                        "custom_hook_params": dict(params or {}),
                    }
                )
            }
        )
        self.update_spec(updated)
        return updated

    def upsert_signal(self, binding: SignalBindingSpec) -> PresetSpec:
        """Insert or replace a ``SignalBindingSpec`` keyed by ``binding.id``."""
        items = list(self._spec.signals)
        for i, existing in enumerate(items):
            if existing.id == binding.id:
                items[i] = binding
                break
        else:
            items.append(binding)
        updated = self._spec.model_copy(update={"signals": tuple(items)})
        self.update_spec(updated)
        return updated

    def remove_signal(self, signal_id: str) -> PresetSpec:
        """Remove a ``SignalBindingSpec`` by id."""
        items = tuple(s for s in self._spec.signals if s.id != signal_id)
        updated = self._spec.model_copy(update={"signals": items})
        self.update_spec(updated)
        return updated

    def available_factor_keys(self) -> tuple[str, ...]:
        """Derive ``'signal_id.factor_name'`` keys exposed by bound signal plugins."""
        discover_signal_plugins()
        keys: list[str] = []
        for binding in self._spec.signals:
            try:
                plugin = get_signal_plugin(binding.plugin_name)
                for fname in plugin.factor_names:
                    keys.append(f"{binding.id}.{fname}")
            except KeyError:
                continue
        return tuple(dict.fromkeys(keys))

    def update_scoring(self, scoring: MultiFactorScoringSpec) -> PresetSpec:
        """Update the multi-factor scoring configuration."""
        updated = self._spec.model_copy(update={"scoring": scoring})
        self.update_spec(updated)
        return updated

    def update_sizing_and_risk(self, risk: SizingAndRiskSpec) -> PresetSpec:
        """Update native-Decimal sizing and risk parameters."""
        updated = self._spec.model_copy(update={"sizing_and_risk": risk})
        self.update_spec(updated)
        return updated

    def update_walk_forward(self, wf: WalkForwardSpec) -> PresetSpec:
        """Update walk-forward geometry and quick-test bounds."""
        updated = self._spec.model_copy(update={"walk_forward": wf})
        self.update_spec(updated)
        return updated

    def update_optimization(self, opt: OptimizationSpec) -> PresetSpec:
        """Update optimization sampler and parameter override configuration."""
        updated = self._spec.model_copy(update={"optimization": opt})
        self.update_spec(updated)
        return updated

    def validation_summary(self) -> PresetValidationSummary:
        """Return a frozen snapshot of validation state, keys, and trial estimate."""
        return PresetValidationSummary(
            is_valid=self.is_valid,
            errors=self.errors,
            output_keys=self.available_output_keys(),
            factor_keys=self.available_factor_keys(),
            estimated_trials=self.estimate_trial_count(),
        )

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
    "PresetValidationSummary",
    "SCREENER_DRAFT_STORE",
    "SHARED_SCREENER_DRAFT",
    "ScreenerDraftEntry",
    "ScreenerDraftStore",
    "SharedScreenerDraft",
]
