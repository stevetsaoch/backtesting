"""Reusable dark-themed Signal authoring & DAG-aware dry-run test workbench/drawer."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from loguru import logger
from nicegui import run, ui

from gui.discovery import list_bar_types
from gui.settings import GuiSettings
from gui.studio.sandbox import (
    CatalogPreviewRequest,
    load_bars_from_parquet,
    load_catalog_preview_bars,
    run_signal_preview,
)
from indicator.runtime import IndicatorBinding
from indicator.validator import PluginDiagnostic
from trading_signal.contract import (
    SignalBindingSpec,
    SignalPluginSummary,
    list_signal_plugin_metadata,
    save_and_reload_signal_module,
    validate_signal_source,
)
from trading_signal.plugins.registry import discover_signal_plugins
from watchlist.schemas import WatchlistSpec

DEFAULT_SIGNAL_PLUGINS_DIR = Path("trading_signal/plugins")

SIGNAL_TEMPLATE_SOURCE = '''"""Custom signal plugin authored in Signal Studio."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from trading_signal.contract import (
    SignalContext,
    SignalEvaluationResult,
    SignalRole,
    SignalState,
    register_signal,
)


class CustomSignalParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_close: float = Field(default=0.0)


class _CustomSignalState:
    def __init__(self, params: CustomSignalParams) -> None:
        self._params = params

    def evaluate(self, ctx: SignalContext) -> SignalEvaluationResult:
        del ctx
        return SignalEvaluationResult(
            entry_triggered=False,
            factor_scores={"score": 0.0},
        )

    def reset_session(self) -> None:
        return

    def reset(self) -> None:
        return


@register_signal
class CustomSignalPlugin:
    name: str = "custom_signal"
    description: str = "Custom signal plugin."
    role: SignalRole = "entry"
    params_model: type[CustomSignalParams] = CustomSignalParams
    required_indicators: tuple[str, ...] = ()
    factor_names: tuple[str, ...] = ("score",)

    def create_state(self, params: CustomSignalParams) -> SignalState:
        return _CustomSignalState(params)
'''

_ROLE_BADGE_COLORS: dict[str, str] = {
    "entry": "teal-7",
    "exit": "negative",
    "both": "info",
}


@dataclass(frozen=True)
class SignalWorkbenchCallbacks:
    """Typed callback hooks invoked by ``SignalWorkbench``."""

    on_saved: Callable[[tuple[str, ...]], None] | None = None
    on_add_to_preset: Callable[[SignalBindingSpec], None] | None = None


@dataclass(frozen=True)
class SignalWorkbenchContext:
    """Read-only active preset context passed when opening the Signal drawer inline."""

    indicator_bindings: tuple[IndicatorBinding, ...] = ()
    watchlist_spec: WatchlistSpec | None = None
    default_symbol: str = "AAPL.SIM"


def list_signal_plugin_sources(
    plugins_dir: Path | None = None,
) -> list[dict[str, str]]:
    """Return selectable signal ``.py`` plugin files (skipping ``_``-prefixed)."""
    root = plugins_dir or DEFAULT_SIGNAL_PLUGINS_DIR
    if not root.is_dir():
        return []
    return [
        {"name": path.stem, "path": str(path)}
        for path in sorted(root.glob("*.py"))
        if not path.name.startswith("_") and path.stem != "registry"
    ]


def filter_signal_summaries(
    summaries: Sequence[SignalPluginSummary],
    query: str = "",
) -> tuple[SignalPluginSummary, ...]:
    """Filter signal plugin metadata descriptors by name, role, or description."""
    needle = query.strip().lower()
    if not needle:
        return tuple(summaries)
    return tuple(
        item
        for item in summaries
        if needle in item.name.lower()
        or needle in item.role.lower()
        or needle in item.description.lower()
    )


def build_signal_binding_from_workbench(
    plugin_name: str,
    params_json: str,
    *,
    alias: str | None = None,
    indicator_bindings: Mapping[str, str] | None = None,
) -> SignalBindingSpec:
    """Parse workbench inputs into a validated ``SignalBindingSpec``."""
    raw_name = plugin_name.strip()
    if not raw_name:
        raise ValueError("Select a signal plugin name before binding to a preset.")
    raw_alias = (alias if alias is not None else raw_name).strip() or raw_name
    parsed = json.loads(params_json or "{}")
    if not isinstance(parsed, dict):
        raise ValueError("Params JSON must decode to an object/dict.")
    cleaned_inputs = {
        slot.strip(): ref.strip()
        for slot, ref in (indicator_bindings or {}).items()
        if slot.strip() and ref.strip()
    }
    return SignalBindingSpec(
        id=raw_alias,
        plugin_name=raw_name,
        params=parsed,
        indicator_bindings=cleaned_inputs,
    )


def _load_discovered_signal_metadata() -> tuple[SignalPluginSummary, ...]:
    discover_signal_plugins()
    return list_signal_plugin_metadata()


def _format_diagnostics(diagnostics: Sequence[PluginDiagnostic]) -> str:
    return "; ".join(f"L{d.line or '?'}: {d.message}" for d in diagnostics)


class SignalWorkbench:
    """Reusable dark-themed workbench for Signal authoring and DAG-aware previews."""

    def __init__(
        self,
        *,
        settings: GuiSettings | None = None,
        plugins_dir: Path | None = None,
        bars_provider: Callable[[str], pd.DataFrame] | None = None,
        callbacks: SignalWorkbenchCallbacks | None = None,
        context: SignalWorkbenchContext | None = None,
    ) -> None:
        self._settings = settings
        self._plugins_dir = plugins_dir or DEFAULT_SIGNAL_PLUGINS_DIR
        self._bars_provider = bars_provider
        self._callbacks = callbacks or SignalWorkbenchCallbacks()
        self._context = context or SignalWorkbenchContext()

    def open_drawer(self) -> ui.dialog:
        """Return a slide-over dialog drawer mounting this signal workbench."""
        dialog = ui.dialog().props("maximized")
        with dialog, ui.card().classes("viewer-card w-full h-full p-3 gap-2"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Signal Authoring & DAG Test Workbench").classes(
                    "text-subtitle1 font-semibold"
                )
                ui.button(icon="close", on_click=dialog.close).props(
                    "flat dense round"
                )
            self.render()
        return dialog

    def render(self) -> None:
        """Render the two-column dark-themed signal authoring and preview workbench."""
        selected_signal_state: dict[str, str] = {"name": "custom_signal"}
        summaries_cache: list[SignalPluginSummary] = []

        with ui.row().classes("w-full no-wrap gap-3"):
            with ui.card().classes("viewer-card w-72 p-3 gap-2"):
                search = ui.input("Search signals").classes("w-full").props(
                    "dense outlined"
                )
                plugin_rail = ui.column().classes("w-full gap-1")

            with ui.card().classes("viewer-card flex-1 p-3 gap-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 flex-wrap"):
                    filename_input = ui.input(
                        "Filename", value="custom_signal.py"
                    ).classes("w-48").props("dense outlined")
                    plugin_select = ui.select(
                        options=["custom_signal"],
                        value="custom_signal",
                        label="Signal",
                    ).classes("w-48").props("dense outlined")
                    alias_input = ui.input(
                        "Preset Alias", value="custom_signal"
                    ).classes("w-44").props("dense outlined")
                    busy_spinner = ui.spinner(size="sm")
                    busy_spinner.set_visibility(False)

                with ui.row().classes("top-toolbar w-full items-center gap-2 flex-wrap"):
                    new_btn = ui.button("New from Template").props(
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
                    "Signal Source (.py)",
                    value=SIGNAL_TEMPLATE_SOURCE,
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

                with ui.row().classes("w-full items-center gap-2"):
                    kpi_bars = ui.label("Bars: -").classes("kpi-card text-caption font-mono")
                    kpi_entries = ui.label("Entries: -").classes("kpi-card text-caption font-mono")
                    kpi_exits = ui.label("Exits: -").classes("kpi-card text-caption font-mono")
                    kpi_factors = ui.label("Factors: -").classes("kpi-card text-caption font-mono")

                chart = ui.plotly({}).classes("w-full h-96")

        def _set_busy(busy: bool) -> None:
            busy_spinner.set_visibility(busy)
            for btn in (validate_btn, save_btn, preview_btn):
                if busy:
                    btn.disable()
                else:
                    btn.enable()

        def _reset_template() -> None:
            editor.value = SIGNAL_TEMPLATE_SOURCE
            filename_input.value = "custom_signal.py"
            plugin_select.options = ["custom_signal"]
            plugin_select.value = "custom_signal"
            alias_input.value = "custom_signal"
            selected_signal_state["name"] = "custom_signal"
            plugin_select.update()
            status_banner.text = "Loaded starter signal template."

        def _select_signal_item(item: SignalPluginSummary) -> None:
            selected_signal_state["name"] = item.name
            alias_input.value = item.name
            if item.source_path:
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
                    return
            plugin_select.options = [item.name]
            plugin_select.value = item.name
            plugin_select.update()
            status_banner.text = f"Selected {item.name} ({item.role})"

        def _render_plugin_rail() -> None:
            plugin_rail.clear()
            items = filter_signal_summaries(
                summaries_cache, str(search.value or "")
            )
            with plugin_rail:
                if not items:
                    ui.label("No signals found").classes("text-xs text-grey-6")
                    return
                for item in items:
                    badge_color = _ROLE_BADGE_COLORS.get(item.role, "grey-7")
                    with ui.row().classes("w-full items-center justify-between no-wrap gap-1"):
                        ui.button(
                            item.name,
                            on_click=lambda _, s=item: _select_signal_item(s),
                        ).props("flat dense no-caps align=left").classes("flex-1")
                        ui.badge(item.role, color=badge_color).props("outline")

        async def _refresh_metadata() -> None:
            loaded = await run.io_bound(_load_discovered_signal_metadata)
            summaries_cache.clear()
            summaries_cache.extend(loaded)
            _render_plugin_rail()

        async def _load_catalog_bar_types() -> None:
            if self._settings is None:
                return
            try:
                refs = await run.io_bound(list_bar_types, self._settings.catalog_path)
            except OSError as exc:
                logger.warning("Failed to scan catalog bar types: {}", exc)
                return
            opts = [ref.bar_type_str for ref in refs]
            bar_type_select.options = opts
            if opts and not bar_type_select.value:
                bar_type_select.value = opts[0]
            bar_type_select.update()

        async def _on_validate() -> None:
            _set_busy(True)
            try:
                report = await run.cpu_bound(
                    validate_signal_source,
                    str(editor.value or ""),
                )
                if report.ok:
                    names = list(report.plugin_names)
                    plugin_select.options = names
                    if selected_signal_state["name"] not in names:
                        selected_signal_state["name"] = names[0]
                    plugin_select.value = selected_signal_state["name"]
                    plugin_select.update()
                    status_banner.text = f"Valid: {names}"
                else:
                    status_banner.text = f"Errors: {_format_diagnostics(report.diagnostics)}"
            finally:
                _set_busy(False)

        async def _on_save() -> None:
            _set_busy(True)
            try:
                fname = str(filename_input.value or "custom_signal.py").strip()
                if not fname.endswith(".py"):
                    fname = f"{fname}.py"
                report = await run.io_bound(
                    save_and_reload_signal_module,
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
                result = await run.cpu_bound(
                    run_signal_preview,
                    str(editor.value or ""),
                    df,
                    symbol=sym,
                    plugin_name=chosen,
                    params_override=params,
                    indicator_bindings=self._context.indicator_bindings,
                    watchlist_spec=self._context.watchlist_spec,
                )
                if not result.ok:
                    status_banner.text = (
                        f"Preview failed: {_format_diagnostics(result.diagnostics)}"
                    )
                    return
                chart.update_figure(result.figure_dict)
                factor_count = sum(
                    1 for name in result.trace_names if name.startswith("factor.")
                )
                kpi_bars.text = f"Bars: {result.bar_count}"
                kpi_entries.text = f"Entries: {result.entry_count}"
                kpi_exits.text = f"Exits: {result.exit_count}"
                kpi_factors.text = f"Factors: {factor_count}"
                status_banner.text = (
                    f"Preview OK ({result.selected_plugin}): "
                    f"{result.bar_count} bars, entries={result.entry_count}, exits={result.exit_count}"
                )
            finally:
                _set_busy(False)

        def _on_bind_to_preset() -> None:
            cb = self._callbacks.on_add_to_preset
            if cb is None:
                return
            try:
                binding = build_signal_binding_from_workbench(
                    str(plugin_select.value or selected_signal_state["name"]),
                    str(params_input.value or "{}"),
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
                selected_signal_state["name"] = val

        new_btn.on_click(_reset_template)
        validate_btn.on_click(_on_validate)
        save_btn.on_click(_on_save)
        preview_btn.on_click(_on_preview)
        if bind_btn is not None:
            bind_btn.on_click(_on_bind_to_preset)
        plugin_select.on_value_change(lambda _: _on_plugin_select_change())
        search.on_value_change(lambda _: _render_plugin_rail())

        ui.timer(0.05, _refresh_metadata, once=True)
        ui.timer(0.05, _load_catalog_bar_types, once=True)


__all__ = [
    "DEFAULT_SIGNAL_PLUGINS_DIR",
    "SIGNAL_TEMPLATE_SOURCE",
    "SignalWorkbench",
    "SignalWorkbenchCallbacks",
    "SignalWorkbenchContext",
    "build_signal_binding_from_workbench",
    "filter_signal_summaries",
    "list_signal_plugin_sources",
]
