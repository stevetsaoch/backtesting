"""Topological DAG runtime hub for incremental and batch indicator evaluation."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from graphlib import CycleError, TopologicalSorter
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from indicator.contract import (
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorPlugin,
    IndicatorState,
    IndicatorValue,
)
from indicator.plugins.registry import get_indicator_plugin


class IndicatorBinding(BaseModel):
    """Parameter and upstream-slot wiring for one indicator instance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    plugin_name: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    input_bindings: dict[str, str] = Field(default_factory=dict)
    feed_override: str | None = None

    @field_validator("id", "plugin_name")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Indicator binding id/plugin_name must be non-empty.")
        if stripped != value:
            raise ValueError(
                f"Indicator binding identifier {value!r} must not have leading/trailing whitespace."
            )
        return stripped

    @field_validator("input_bindings")
    @classmethod
    def _validate_slot_refs(cls, value: dict[str, str]) -> dict[str, str]:
        for slot, ref in value.items():
            if not slot.strip():
                raise ValueError("Upstream slot name must be non-empty.")
            if "." not in ref:
                raise ValueError(
                    f"Upstream binding for slot {slot!r} must use 'alias.output_field' format, got {ref!r}."
                )
            alias, output_name = ref.split(".", 1)
            if not alias or not output_name or "." in output_name:
                raise ValueError(
                    f"Invalid upstream reference {ref!r} for slot {slot!r}; expected 'alias.output_field'."
                )
        return value


class IndicatorView(Mapping[str, IndicatorValue]):
    """Read-only snapshot view keyed by ``'indicator_id.output_name'``."""

    def __init__(self, values: Mapping[str, IndicatorValue]) -> None:
        self._values: dict[str, IndicatorValue] = dict(values)

    def __getitem__(self, key: str) -> IndicatorValue:
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def get_float(self, key: str) -> float | None:
        raw = self._values.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        fval = float(raw)
        return fval if math.isfinite(fval) else None

    def as_dict(self) -> dict[str, IndicatorValue]:
        return dict(self._values)


class _ResolvedBinding:
    __slots__ = ("binding", "plugin", "params", "outputs")

    def __init__(
        self,
        binding: IndicatorBinding,
        plugin: IndicatorPlugin[Any],
        params: BaseModel,
        outputs: tuple[IndicatorOutputSpec, ...],
    ) -> None:
        self.binding = binding
        self.plugin = plugin
        self.params = params
        self.outputs = outputs


class IndicatorRuntimeHub:
    """Evaluates a validated DAG of ``IndicatorBinding`` instances.

    Supports both per-instrument incremental event streaming (``on_event``) and
    DataFrame batch evaluation (``evaluate_dataframe_batch``).
    """

    def __init__(
        self,
        bindings: Sequence[IndicatorBinding],
        *,
        market_tz: ZoneInfo | None = None,
        plugin_lookup: Callable[[str], IndicatorPlugin[Any]] | None = None,
    ) -> None:
        self._market_tz = market_tz or ZoneInfo("America/New_York")
        lookup = plugin_lookup or get_indicator_plugin

        resolved_by_id: dict[str, _ResolvedBinding] = {}
        for binding in bindings:
            if binding.id in resolved_by_id:
                raise ValueError(f"Duplicate indicator binding id {binding.id!r}.")
            try:
                plugin = lookup(binding.plugin_name)
            except KeyError as exc:
                raise ValueError(
                    f"Indicator binding {binding.id!r} references unknown plugin {binding.plugin_name!r}."
                ) from exc
            params = plugin.params_model.model_validate(binding.params)
            outputs = tuple(plugin.outputs_for(params))
            resolved_by_id[binding.id] = _ResolvedBinding(
                binding=binding,
                plugin=plugin,
                params=params,
                outputs=outputs,
            )

        # Validate upstream slot wiring and construct DAG graph.
        graph: dict[str, set[str]] = {}
        for binding_id, entry in resolved_by_id.items():
            declared_slots = set(entry.plugin.upstream_slots)
            provided_slots = set(entry.binding.input_bindings.keys())
            missing_slots = sorted(declared_slots - provided_slots)
            if missing_slots:
                raise ValueError(
                    f"Indicator binding {binding_id!r} ({entry.binding.plugin_name!r}) "
                    f"is missing required upstream slot binding(s): {missing_slots}."
                )
            unknown_slots = sorted(provided_slots - declared_slots)
            if unknown_slots:
                raise ValueError(
                    f"Indicator binding {binding_id!r} ({entry.binding.plugin_name!r}) "
                    f"provided unknown upstream slot(s): {unknown_slots}."
                )
            deps: set[str] = set()
            for slot, ref in entry.binding.input_bindings.items():
                upstream_id, output_name = ref.split(".", 1)
                upstream_entry = resolved_by_id.get(upstream_id)
                if upstream_entry is None:
                    raise ValueError(
                        f"Indicator binding {binding_id!r} slot {slot!r} references "
                        f"missing upstream binding {upstream_id!r}."
                    )
                upstream_outputs = {out.name for out in upstream_entry.outputs}
                if output_name not in upstream_outputs:
                    raise ValueError(
                        f"Indicator binding {binding_id!r} slot {slot!r} references "
                        f"unknown output {output_name!r} on upstream binding {upstream_id!r} "
                        f"(available: {sorted(upstream_outputs)})."
                    )
                deps.add(upstream_id)
            graph[binding_id] = deps

        try:
            order = tuple(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError(f"Indicator binding DAG contains a cycle: {exc}") from exc

        self._order: tuple[str, ...] = order
        self._resolved: dict[str, _ResolvedBinding] = resolved_by_id
        self._states: dict[str, dict[str, IndicatorState]] = {}
        self._latest: dict[str, dict[str, IndicatorValue]] = {}

    @property
    def execution_order(self) -> tuple[str, ...]:
        """Topological binding evaluation order."""
        return self._order

    @property
    def output_keys(self) -> tuple[str, ...]:
        """All ``'binding_id.output_name'`` keys in topological order."""
        keys: list[str] = []
        for binding_id in self._order:
            for output in self._resolved[binding_id].outputs:
                keys.append(f"{binding_id}.{output.name}")
        return tuple(keys)

    def _ensure_instrument(
        self, instrument_id: str
    ) -> tuple[dict[str, IndicatorState], dict[str, IndicatorValue]]:
        states = self._states.get(instrument_id)
        if states is None:
            states = {
                binding_id: self._resolved[binding_id].plugin.create_state(
                    self._resolved[binding_id].params,
                    self._market_tz,
                )
                for binding_id in self._order
            }
            self._states[instrument_id] = states
            self._latest[instrument_id] = {}
        return states, self._latest[instrument_id]

    def on_event(
        self,
        instrument_id: str,
        event: IndicatorEvent,
        *,
        feed_tag: str | None = None,
    ) -> IndicatorView:
        """Process one market data event for ``instrument_id`` in DAG order."""
        states, latest = self._ensure_instrument(instrument_id)
        for binding_id in self._order:
            entry = self._resolved[binding_id]
            override = entry.binding.feed_override
            if override is not None and feed_tag is not None and feed_tag != override:
                continue
            upstream_values = {
                slot: latest.get(ref)
                for slot, ref in entry.binding.input_bindings.items()
            }
            result = states[binding_id].on_event(event, upstream_values)
            for output in entry.outputs:
                latest[f"{binding_id}.{output.name}"] = result.get(output.name)
        return IndicatorView(latest)

    def view(self, instrument_id: str) -> IndicatorView:
        """Return a read-only snapshot of the latest outputs for ``instrument_id``."""
        return IndicatorView(self._latest.get(instrument_id, {}))

    def reset_session(self, instrument_id: str | None = None) -> None:
        """Reset session-scoped indicator states for one or all instruments."""
        targets = (
            [instrument_id] if instrument_id is not None else list(self._states.keys())
        )
        for iid in targets:
            states = self._states.get(iid)
            if states is None:
                continue
            for state in states.values():
                state.reset_session()
            self._latest[iid].clear()

    def reset(self, instrument_id: str | None = None) -> None:
        """Fully reset indicator states for one or all instruments."""
        targets = (
            [instrument_id] if instrument_id is not None else list(self._states.keys())
        )
        for iid in targets:
            states = self._states.get(iid)
            if states is None:
                continue
            for state in states.values():
                state.reset()
            self._latest[iid].clear()

    def evaluate_dataframe_batch(self, events_df: pd.DataFrame) -> pd.DataFrame:
        """Evaluate all bindings in topological order over a bar/event DataFrame.

        Returns a DataFrame indexed identically to ``events_df`` with columns
        named ``'{binding_id}.{output_name}'``.
        """
        columns: dict[str, pd.Series] = {}
        for binding_id in self._order:
            entry = self._resolved[binding_id]
            compute_batch = getattr(entry.plugin, "compute_batch", None)
            if not callable(compute_batch):
                raise ValueError(
                    f"Indicator plugin {entry.binding.plugin_name!r} (binding {binding_id!r}) "
                    "does not implement compute_batch()."
                )
            upstream_df: pd.DataFrame | None = None
            if entry.binding.input_bindings:
                upstream_cols = {
                    slot: columns[ref]
                    for slot, ref in entry.binding.input_bindings.items()
                }
                upstream_df = pd.DataFrame(upstream_cols, index=events_df.index)
            batch_out = compute_batch(
                events_df,
                upstream_df,
                entry.params,
                self._market_tz,
            )
            if not isinstance(batch_out, pd.DataFrame):
                raise ValueError(
                    f"compute_batch() for plugin {entry.binding.plugin_name!r} "
                    f"must return a pandas DataFrame, got {type(batch_out).__name__}."
                )
            for output in entry.outputs:
                if output.name not in batch_out.columns:
                    raise ValueError(
                        f"compute_batch() for plugin {entry.binding.plugin_name!r} "
                        f"omitted declared output column {output.name!r}."
                    )
                col = batch_out[output.name]
                if not isinstance(col, pd.Series):
                    raise ValueError(
                        f"compute_batch() for plugin {entry.binding.plugin_name!r} "
                        f"returned non-Series for output column {output.name!r}."
                    )
                columns[f"{binding_id}.{output.name}"] = col
        return pd.DataFrame(columns, index=events_df.index)


__all__ = [
    "IndicatorBinding",
    "IndicatorRuntimeHub",
    "IndicatorView",
]
