"""Reusable dark-themed Indicator Field & Composite Indicator workbench/drawer."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
from loguru import logger
from nicegui import run, ui

from gui.discovery import list_bar_types
from gui.models import BarTypeRef
from gui.settings import GuiSettings
from gui.studio.sandbox import (
    CatalogPreviewRequest,
    load_bars_from_parquet,
    load_catalog_preview_bars,
    run_indicator_preview,
)
from indicator.plugins.registry import (
    IndicatorPluginSummary,
    get_indicator_plugin,
    list_indicator_plugin_metadata,
)
from indicator.runtime import IndicatorBinding
from indicator.validator import (
    PluginDiagnostic,
    save_and_reload_indicator_module,
    validate_indicator_source,
)

DEFAULT_INDICATOR_PLUGINS_DIR = Path("indicator/plugins")

INDICATOR_FIELD_TEMPLATE_SOURCE = '''"""Custom indicator field (leaf plugin) authored in Indicator Studio."""

from __future__ import annotations

import math
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar
from pydantic import Field

from indicator.contract import (
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
    IntRange,
    register_indicator,
)


class CustomIndicatorParams(IndicatorParams):
    period: int = Field(
        default=14,
        ge=1,
        json_schema_extra={"search_space": IntRange(low=5, high=50, step=1).model_dump()},
    )


class _CustomIndicatorState:
    def __init__(self, period: int) -> None:
        self._period = period
        self._last: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        del upstream
        if isinstance(event, Bar):
            self._last = event.close.as_double()
        return {"value": self._last}

    def reset_session(self) -> None:
        self._last = math.nan

    def reset(self) -> None:
        self._last = math.nan


@register_indicator
class CustomIndicatorPlugin:
    name: str = "custom_indicator"
    description: str = "Custom leaf indicator field plugin."
    params_model: type[CustomIndicatorParams] = CustomIndicatorParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ()

    def outputs_for(
        self, params: CustomIndicatorParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="main"),)

    def warmup_bars(self, params: CustomIndicatorParams) -> int:
        return params.period

    def create_state(
        self, params: CustomIndicatorParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        return _CustomIndicatorState(params.period)
'''

COMPOSITE_INDICATOR_TEMPLATE_SOURCE = '''"""Custom composite indicator (DAG plugin) authored in Indicator Studio."""

from __future__ import annotations

import math
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from nautilus_trader.model.data import Bar
from pydantic import Field

from indicator.contract import (
    FloatRange,
    IndicatorEvent,
    IndicatorOutputSpec,
    IndicatorParams,
    IndicatorState,
    IndicatorValue,
    InputFeedSpec,
    register_indicator,
)


class CustomCompositeParams(IndicatorParams):
    scale: float = Field(
        default=1.0,
        gt=0.0,
        json_schema_extra={"search_space": FloatRange(low=0.5, high=5.0).model_dump()},
    )


class _CustomCompositeState:
    def __init__(self, scale: float) -> None:
        self._scale = scale
        self._last: float = math.nan

    def on_event(
        self,
        event: IndicatorEvent,
        upstream: Mapping[str, IndicatorValue],
    ) -> Mapping[str, IndicatorValue]:
        base = upstream.get("base")
        if isinstance(event, Bar) and isinstance(base, (int, float)) and not isinstance(base, bool):
            self._last = (event.close.as_double() - float(base)) * self._scale
        return {"value": self._last}

    def reset_session(self) -> None:
        self._last = math.nan

    def reset(self) -> None:
        self._last = math.nan


@register_indicator
class CustomCompositePlugin:
    name: str = "custom_composite"
    description: str = "Scaled spread between bar close and upstream base value."
    params_model: type[CustomCompositeParams] = CustomCompositeParams
    input_feeds: tuple[InputFeedSpec, ...] = (InputFeedSpec(kind="bar"),)
    upstream_slots: tuple[str, ...] = ("base",)

    def outputs_for(
        self, params: CustomCompositeParams
    ) -> tuple[IndicatorOutputSpec, ...]:
        del params
        return (IndicatorOutputSpec(name="value", dtype="float", pane="sub"),)

    def warmup_bars(self, params: CustomCompositeParams) -> int:
        del params
        return 1

    def create_state(
        self, params: CustomCompositeParams, market_tz: ZoneInfo
    ) -> IndicatorState:
        del market_tz
        return _CustomCompositeState(params.scale)
'''

IndicatorGroupKey = Literal["builtins", "fields", "composites"]


@dataclass(frozen=True)
class IndicatorWorkbenchCallbacks:
    """Typed callback hooks invoked by ``IndicatorWorkbench``."""

    on_saved: Callable[[tuple[str, ...]], None] | None = None
    on_add_to_preset: Callable[[IndicatorBinding], None] | None = None


@dataclass(frozen=True)
class IndicatorWorkbenchContext:
    """Read-only active preset context passed when opening the drawer inline."""

    active_bindings: tuple[IndicatorBinding, ...] = ()
    default_symbol: str = "AAPL.SIM"


def list_indicator_plugin_sources(
    plugins_dir: Path | None = None,
) -> list[dict[str, str]]:
    """Return selectable indicator ``.py`` plugin files (skipping ``_``-prefixed)."""
    root = plugins_dir or DEFAULT_INDICATOR_PLUGINS_DIR
    if not root.is_dir():
        return []
    return [
        {"name": path.stem, "path": str(path)}
        for path in sorted(root.glob("*.py"))
        if not path.name.startswith("_") and path.stem != "registry"
    ]


def group_indicator_summaries(
    summaries: Sequence[IndicatorPluginSummary],
    query: str = "",
) -> dict[IndicatorGroupKey, tuple[IndicatorPluginSummary, ...]]:
    """Filter and group indicator plugin descriptors into built-ins, fields, and composites."""
    needle = query.strip().lower()
    builtins: list[IndicatorPluginSummary] = []
    fields: list[IndicatorPluginSummary] = []
    composites: list[IndicatorPluginSummary] = []
    for item in summaries:
        if needle and needle not in item.name.lower() and needle not in item.description.lower():
            continue
        if item.is_builtin:
            builtins.append(item)
        elif item.kind == "composite":
            composites.append(item)
        else:
            fields.append(item)
    return {
        "builtins": tuple(builtins),
        "fields": tuple(fields),
        "composites": tuple(composites),
    }


def available_upstream_output_refs(
    bindings: Sequence[IndicatorBinding],
) -> list[str]:
    """Collect ``alias.output`` references from active preset indicator bindings."""
    refs: list[str] = []
    for binding in bindings:
        try:
            plugin = get_indicator_plugin(binding.plugin_name)
            params = plugin.params_model.model_validate(binding.params)
            outputs = plugin.outputs_for(params)
            for out in outputs:
                refs.append(f"{binding.id}.{out.name}")
        except (KeyError, TypeError, ValueError):
            refs.append(f"{binding.id}.value")
    return sorted(dict.fromkeys(refs))


def build_binding_from_workbench(
    plugin_name: str,
    params_json: str,
    input_bindings: Mapping[str, str] | None = None,
    *,
    alias: str | None = None,
) -> IndicatorBinding:
    """Parse workbench inputs into a validated ``IndicatorBinding``."""
    raw_name = plugin_name.strip()
    if not raw_name:
        raise ValueError("Select a plugin name before binding to a preset.")
    raw_alias = (alias if alias is not None else raw_name).strip() or raw_name
    parsed = json.loads(params_json or "{}")
    if not isinstance(parsed, dict):
        raise ValueError("Params JSON must decode to an object/dict.")
    cleaned_inputs = {
        slot.strip(): ref.strip()
        for slot, ref in (input_bindings or {}).items()
        if slot.strip() and ref.strip()
    }
    return IndicatorBinding(
        id=raw_alias,
        plugin_name=raw_name,
        params=parsed,
        input_bindings=cleaned_inputs,
    )


def _format_diagnostics(diagnostics: Sequence[PluginDiagnostic]) -> str:
    return "; ".join(f"L{d.line or '?'}: {d.message}" for d in diagnostics)


class IndicatorWorkbench:
    """Reusable dark-themed workbench for Indicator Fields and Composite Indicators."""

    def __init__(
        self,
        *,
        settings: GuiSettings | None = None,
        plugins_dir: Path | None = None,
        bars_provider: Callable[[str], pd.DataFrame] | None = None,
        callbacks: IndicatorWorkbenchCallbacks | None = None,
        context: IndicatorWorkbenchContext | None = None,
    ) -> None:
        self._settings = settings
        self._plugins_dir = plugins_dir or DEFAULT_INDICATOR_PLUGINS_DIR
        self._bars_provider = bars_provider
        self._callbacks = callbacks or IndicatorWorkbenchCallbacks()
        self._context = context or IndicatorWorkbenchContext()

    def open_drawer(self) -> ui.dialog:
        """Return a slide-over dialog drawer mounting this workbench."""
        dialog = ui.dialog().props("maximized")
        with dialog, ui.card().classes("viewer-card w-full h-full p-3 gap-2"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Indicator Field & Composite Workbench").classes(
                    "text-subtitle1 font-semibold"
                )
                ui.button(icon="close", on_click=dialog.close).props(
                    "flat dense round"
                )
            self.render()
        return dialog

    def render(self) -> None:
        """Render the two-column dark-themed authoring and catalog preview workbench."""
        bar_types_cache: list[BarTypeRef] = []
        selected_plugin_state: dict[str, str] = {"name": "custom_indicator"}
        slot_inputs: dict[str, ui.select] = {}
        upstream_slots_meta: dict[str, tuple[str, ...]] = {}
        summaries_cache: list[IndicatorPluginSummary] = []

        with ui.row().classes("w-full no-wrap gap-3"):
            with ui.card().classes("viewer-card w-72 p-3 gap-2"):
                search = ui.input("Search indicators").classes("w-full").props("dense outlined")
                catalog_rail = ui.column().classes("w-full gap-2")

            with ui.card().classes("viewer-card flex-1 p-3 gap-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 flex-wrap"):
                    filename_input = ui.input(
                        "Filename", value="custom_indicator.py"
                    ).classes("w-48").props("dense outlined")
                    plugin_select = ui.select(
                        options=["custom_indicator"],
                        value="custom_indicator",
                        label="Plugin",
                    ).classes("w-44").props("dense outlined")
                    alias_input = ui.input(
                        "Preset Alias", value="custom_indicator"
                    ).classes("w-40").props("dense outlined")
                    busy_spinner = ui.spinner(size="sm")
                    busy_spinner.set_visibility(False)

                with ui.row().classes("top-toolbar w-full items-center gap-2 flex-wrap"):
                    new_field_btn = ui.button("New Indicator Field").props(
                        "dense outline no-caps"
                    )
                    new_comp_btn = ui.button("New Composite Indicator").props(
                        "dense outline no-caps"
                    )
                    validate_btn = ui.button("Validate Contract").props(
                        "dense outline no-caps"
                    )
                    save_btn = ui.button("Save & Reload").props(
                        "dense no-caps color=primary"
                    )
                    preview_btn = ui.button("Dry-Run Test").props(
                        "dense no-caps color=secondary"
                    )
                    bind_btn: ui.button | None = None
                    if self._callbacks.on_add_to_preset is not None:
                        bind_btn = ui.button("Bind to Preset").props(
                            "dense outline no-caps color=accent"
                        )

                editor = ui.textarea(
                    "Plugin Source (.py)",
                    value=INDICATOR_FIELD_TEMPLATE_SOURCE,
                ).classes("w-full font-mono").props("rows=16 outlined")
                status_banner = ui.label("Ready").classes("text-caption")

                with ui.row().classes("top-toolbar w-full items-center gap-2 flex-wrap"):
                    symbol_input = ui.input(
                        "Symbol", value=self._context.default_symbol
                    ).classes("w-32").props("dense outlined")
                    bar_type_select = ui.select(
                        options=[], label="Catalog Bar Type"
                    ).classes("w-64").props("dense outlined")
                    start_input = ui.input("Start (YYYY-MM-DD)").classes("w-36").props(
                        "dense outlined"
                    )
                    end_input = ui.input("End (YYYY-MM-DD)").classes("w-36").props(
                        "dense outlined"
                    )
                    session_select = ui.select(
                        options=["rth", "eth"], value="rth", label="Session"
                    ).classes("w-24").props("dense outlined")
                    params_input = ui.input("Params JSON", value="{}").classes(
                        "w-48"
                    ).props("dense outlined")
                    parquet_input = ui.input(
                        "Manual Parquet Path (optional)"
                    ).classes("w-64").props("dense outlined")

                upstream_row = ui.row().classes("w-full items-center gap-2 flex-wrap")
                stats_label = ui.label("").classes("text-caption font-mono")
                chart = ui.plotly({}).classes("w-full h-96")

        def _set_busy(busy: bool) -> None:
            busy_spinner.set_visibility(busy)
            for btn in (validate_btn, save_btn, preview_btn):
                if busy:
                    btn.disable()
                else:
                    btn.enable()

        def _current_input_bindings() -> dict[str, str]:
            return {
                slot: str(sel.value)
                for slot, sel in slot_inputs.items()
                if sel.value
            }

        def _rebuild_upstream_slots(plugin_name: str) -> None:
            slot_inputs.clear()
            upstream_row.clear()
            slots = upstream_slots_meta.get(plugin_name, ())
            if not slots:
                return
            refs = available_upstream_output_refs(self._context.active_bindings)
            with upstream_row:
                ui.label("Upstream slots:").classes("text-caption font-medium")
                for slot in slots:
                    sel = ui.select(
                        options=refs,
                        label=slot,
                        with_input=True,
                    ).classes("w-48").props("dense outlined clearable")
                    slot_inputs[slot] = sel

        def _apply_template(kind: Literal["field", "composite"]) -> None:
            if kind == "field":
                editor.value = INDICATOR_FIELD_TEMPLATE_SOURCE
                filename_input.value = "custom_indicator.py"
                plugin_select.options = ["custom_indicator"]
                plugin_select.value = "custom_indicator"
                alias_input.value = "custom_indicator"
                selected_plugin_state["name"] = "custom_indicator"
                upstream_slots_meta["custom_indicator"] = ()
            else:
                editor.value = COMPOSITE_INDICATOR_TEMPLATE_SOURCE
                filename_input.value = "custom_composite.py"
                plugin_select.options = ["custom_composite"]
                plugin_select.value = "custom_composite"
                alias_input.value = "custom_composite"
                selected_plugin_state["name"] = "custom_composite"
                upstream_slots_meta["custom_composite"] = ("base",)
            plugin_select.update()
            _rebuild_upstream_slots(selected_plugin_state["name"])
            status_banner.text = f"Loaded {kind} starter template."

        def _select_plugin_item(item: IndicatorPluginSummary) -> None:
            selected_plugin_state["name"] = item.name
            alias_input.value = item.name
            upstream_slots_meta[item.name] = item.upstream_slots
            if item.is_builtin or not item.source_path:
                plugin_select.options = [item.name]
                plugin_select.value = item.name
                plugin_select.update()
                status_banner.text = (
                    f"Built-in {item.name!r} (read-only): {item.description}"
                )
            else:
                src_path = Path(item.source_path)
                if src_path.is_file():
                    editor.value = src_path.read_text(encoding="utf-8")
                    filename_input.value = src_path.name
                    sibling_names = [
                        s.name
                        for s in summaries_cache
                        if s.source_path == item.source_path
                    ] or [item.name]
                    plugin_select.options = sibling_names
                    plugin_select.value = item.name
                    plugin_select.update()
                    status_banner.text = f"Loaded {item.name} from {src_path.name}"
            _rebuild_upstream_slots(item.name)

        def _render_catalog_rail() -> None:
            catalog_rail.clear()
            grouped = group_indicator_summaries(
                summaries_cache, str(search.value or "")
            )
            labels: tuple[tuple[IndicatorGroupKey, str], ...] = (
                ("builtins", "Built-in Indicators"),
                ("fields", "Indicator Fields"),
                ("composites", "Composite Indicators"),
            )
            with catalog_rail:
                for key, heading in labels:
                    items = grouped[key]
                    ui.label(f"{heading} ({len(items)})").classes(
                        "text-caption font-semibold mt-1"
                    )
                    if not items:
                        ui.label("None").classes("text-xs text-grey-6")
                        continue
                    for item in items:
                        with ui.row().classes("w-full items-center justify-between no-wrap"):
                            ui.button(
                                item.name,
                                on_click=lambda _, s=item: _select_plugin_item(s),
                            ).props("flat dense no-caps align=left").classes("flex-1")
                            if key == "builtins" and self._callbacks.on_add_to_preset is not None:
                                def _quick_bind(s: IndicatorPluginSummary = item) -> None:
                                    cb = self._callbacks.on_add_to_preset
                                    if cb is None:
                                        return
                                    cb(IndicatorBinding(id=s.name, plugin_name=s.name))
                                ui.button(icon="add", on_click=_quick_bind).props(
                                    "flat dense round size=sm"
                                )

        async def _refresh_metadata() -> None:
            loaded = await run.io_bound(list_indicator_plugin_metadata)
            summaries_cache.clear()
            summaries_cache.extend(loaded)
            for item in loaded:
                upstream_slots_meta[item.name] = item.upstream_slots
            _render_catalog_rail()
            _rebuild_upstream_slots(selected_plugin_state["name"])

        async def _load_catalog_bar_types() -> None:
            if self._settings is None:
                return
            try:
                refs = await run.io_bound(list_bar_types, self._settings.catalog_path)
            except OSError as exc:
                logger.warning("Failed to scan catalog bar types: {}", exc)
                return
            bar_types_cache.clear()
            bar_types_cache.extend(refs)
            opts = [ref.bar_type_str for ref in refs]
            bar_type_select.options = opts
            if opts and not bar_type_select.value:
                bar_type_select.value = opts[0]
            bar_type_select.update()

        async def _on_validate() -> None:
            _set_busy(True)
            try:
                report = await run.cpu_bound(
                    validate_indicator_source,
                    str(editor.value or ""),
                )
                if report.ok:
                    names = list(report.plugin_names)
                    plugin_select.options = names
                    if selected_plugin_state["name"] not in names:
                        selected_plugin_state["name"] = names[0]
                    plugin_select.value = selected_plugin_state["name"]
                    plugin_select.update()
                    _rebuild_upstream_slots(selected_plugin_state["name"])
                    status_banner.text = f"Valid: {names}"
                else:
                    status_banner.text = f"Errors: {_format_diagnostics(report.diagnostics)}"
            finally:
                _set_busy(False)

        async def _on_save() -> None:
            _set_busy(True)
            try:
                fname = str(filename_input.value or "custom_indicator.py").strip()
                if not fname.endswith(".py"):
                    fname = f"{fname}.py"
                report = await run.io_bound(
                    save_and_reload_indicator_module,
                    str(editor.value or ""),
                    self._plugins_dir / fname,
                )
                if report.ok:
                    status_banner.text = f"Saved & reloaded {fname}"
                    await _refresh_metadata()
                    if self._callbacks.on_saved is not None:
                        self._callbacks.on_saved(report.plugin_names)
                else:
                    status_banner.text = (
                        f"Save blocked: {_format_diagnostics(report.diagnostics)}"
                    )
            finally:
                _set_busy(False)

        async def _on_preview() -> None:
            _set_busy(True)
            try:
                try:
                    params = json.loads(str(params_input.value or "{}"))
                except json.JSONDecodeError as exc:
                    status_banner.text = f"Invalid params JSON: {exc}"
                    return
                if not isinstance(params, dict):
                    status_banner.text = "Params JSON must be an object."
                    return
                sym = str(symbol_input.value or self._context.default_symbol).strip()
                manual_pq = str(parquet_input.value or "").strip()
                if self._bars_provider is not None:
                    df = await run.io_bound(self._bars_provider, sym)
                elif manual_pq:
                    df = await run.io_bound(load_bars_from_parquet, Path(manual_pq))
                elif self._settings is not None and bar_type_select.value:
                    req = CatalogPreviewRequest(
                        catalog_path=self._settings.catalog_path,
                        bar_type_str=str(bar_type_select.value),
                        start_date=str(start_input.value or "").strip() or None,
                        end_date=str(end_input.value or "").strip() or None,
                        session="eth" if session_select.value == "eth" else "rth",
                    )
                    try:
                        df = await run.io_bound(load_catalog_preview_bars, req)
                    except (OSError, ValueError) as exc:
                        status_banner.text = f"Catalog load failed: {exc}"
                        return
                else:
                    status_banner.text = (
                        "Select a catalog bar type or provide a local Parquet path."
                    )
                    return

                chosen = str(plugin_select.value or "").strip() or None
                slot_map = _current_input_bindings()
                upstream_bindings = tuple(
                    b
                    for b in self._context.active_bindings
                    if b.id != chosen
                )
                result = await run.cpu_bound(
                    run_indicator_preview,
                    str(editor.value or ""),
                    df,
                    symbol=sym,
                    plugin_name=chosen,
                    params_override=params,
                    upstream_bindings=upstream_bindings if slot_map else (),
                    input_bindings=slot_map or None,
                )
                if not result.ok:
                    status_banner.text = (
                        f"Preview failed: {_format_diagnostics(result.diagnostics)}"
                    )
                    return
                chart.update_figure(result.figure_dict)
                stats_label.text = (
                    f"plugin={result.selected_plugin} | bars={result.bar_count} | "
                    f"non_null={result.non_null_counts} | latest={result.latest_values}"
                )
                status_banner.text = (
                    f"Preview OK: {result.bar_count} bars, "
                    f"traces={list(result.trace_names)}"
                )
            finally:
                _set_busy(False)

        def _on_bind_to_preset() -> None:
            cb = self._callbacks.on_add_to_preset
            if cb is None:
                return
            try:
                binding = build_binding_from_workbench(
                    str(plugin_select.value or selected_plugin_state["name"]),
                    str(params_input.value or "{}"),
                    _current_input_bindings(),
                    alias=str(alias_input.value or "").strip() or None,
                )
            except (json.JSONDecodeError, ValueError) as exc:
                status_banner.text = f"Cannot bind: {exc}"
                return
            cb(binding)
            status_banner.text = f"Bound {binding.id} -> {binding.plugin_name}"

        def _on_plugin_select_change() -> None:
            val = str(plugin_select.value or "").strip()
            if val:
                selected_plugin_state["name"] = val
                _rebuild_upstream_slots(val)

        new_field_btn.on_click(lambda: _apply_template("field"))
        new_comp_btn.on_click(lambda: _apply_template("composite"))
        validate_btn.on_click(_on_validate)
        save_btn.on_click(_on_save)
        preview_btn.on_click(_on_preview)
        if bind_btn is not None:
            bind_btn.on_click(_on_bind_to_preset)
        plugin_select.on_value_change(lambda _: _on_plugin_select_change())
        search.on_value_change(lambda _: _render_catalog_rail())

        ui.timer(0.05, _refresh_metadata, once=True)
        ui.timer(0.05, _load_catalog_bar_types, once=True)


__all__ = [
    "COMPOSITE_INDICATOR_TEMPLATE_SOURCE",
    "DEFAULT_INDICATOR_PLUGINS_DIR",
    "INDICATOR_FIELD_TEMPLATE_SOURCE",
    "IndicatorGroupKey",
    "IndicatorWorkbench",
    "IndicatorWorkbenchCallbacks",
    "IndicatorWorkbenchContext",
    "available_upstream_output_refs",
    "build_binding_from_workbench",
    "group_indicator_summaries",
    "list_indicator_plugin_sources",
]
