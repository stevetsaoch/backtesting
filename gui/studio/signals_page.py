"""NiceGUI ``/studio/signals`` authoring and dry-run preview page."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pandas as pd
from nicegui import run, ui

from gui.components.nav import (
    apply_viewer_theme,
    render_studio_subnav,
    render_top_nav,
)
from gui.settings import GuiSettings
from gui.studio.sandbox import load_bars_from_parquet, run_signal_preview
from trading_signal.contract import save_and_reload_signal_module, validate_signal_source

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


def register_signal_studio_page(
    *,
    plugins_dir: Path | None = None,
    bars_provider: Callable[[str], pd.DataFrame] | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/signals`` NiceGUI route."""
    del settings
    target_dir = plugins_dir or DEFAULT_SIGNAL_PLUGINS_DIR

    @ui.page("/studio/signals")
    def _signal_studio_page() -> None:
        apply_viewer_theme()
        render_top_nav("/studio/signals", "Signal Studio")
        render_studio_subnav("/studio/signals")

        with ui.column().classes("w-full gap-3 p-3"):
            with ui.row().classes("w-full no-wrap gap-3"):
                with ui.card().classes("viewer-card w-64 p-3 gap-2"):
                    search = ui.input("Search signals").classes("w-full")
                    plugin_list = ui.column().classes("w-full gap-1")
                    filename_input = ui.input(
                        "Filename", value="custom_signal.py"
                    ).classes("w-full")
                    symbol_input = ui.input("Symbol", value="AAPL.SIM").classes("w-full")
                    parquet_input = ui.input(
                        "Local Parquet Path", value=""
                    ).classes("w-full")
                    params_input = ui.input("Params JSON", value="{}").classes("w-full")

                with ui.card().classes("viewer-card flex-1 p-3 gap-2"):
                    editor = ui.textarea(
                        "Signal Source (.py)",
                        value=SIGNAL_TEMPLATE_SOURCE,
                    ).classes("w-full font-mono").props("rows=18 outlined")
                    status_banner = ui.label("Ready").classes("text-caption")
                    with ui.row().classes("top-toolbar items-center gap-2"):
                        async def _on_validate() -> None:
                            report = await run.cpu_bound(
                                validate_signal_source,
                                str(editor.value or ""),
                            )
                            if report.ok:
                                status_banner.text = f"Valid: {list(report.plugin_names)}"
                            else:
                                msgs = "; ".join(
                                    f"L{d.line or '?'}: {d.message}" for d in report.diagnostics
                                )
                                status_banner.text = f"Errors: {msgs}"

                        async def _on_save() -> None:
                            fname = str(filename_input.value or "custom_signal.py").strip()
                            if not fname.endswith(".py"):
                                fname = f"{fname}.py"
                            report = await run.io_bound(
                                save_and_reload_signal_module,
                                str(editor.value or ""),
                                target_dir / fname,
                            )
                            if report.ok:
                                status_banner.text = f"Saved & reloaded {fname}"
                                _refresh_list()
                            else:
                                msgs = "; ".join(
                                    f"L{d.line or '?'}: {d.message}" for d in report.diagnostics
                                )
                                status_banner.text = f"Save blocked: {msgs}"

                        async def _on_preview() -> None:
                            try:
                                params = json.loads(str(params_input.value or "{}"))
                            except json.JSONDecodeError as exc:
                                status_banner.text = f"Invalid params JSON: {exc}"
                                return
                            sym = str(symbol_input.value or "AAPL.SIM").strip()
                            if bars_provider is not None:
                                df = await run.io_bound(bars_provider, sym)
                            elif str(parquet_input.value or "").strip():
                                df = await run.io_bound(
                                    load_bars_from_parquet,
                                    Path(str(parquet_input.value).strip()),
                                )
                            else:
                                status_banner.text = "Provide a local Parquet path for preview."
                                return
                            result = await run.cpu_bound(
                                run_signal_preview,
                                str(editor.value or ""),
                                df,
                                symbol=sym,
                                params_override=params,
                            )
                            if not result.ok:
                                msgs = "; ".join(
                                    f"L{d.line or '?'}: {d.message}" for d in result.diagnostics
                                )
                                status_banner.text = f"Preview failed: {msgs}"
                                return
                            chart.update_figure(result.figure_dict)
                            status_banner.text = (
                                f"Preview OK: {result.bar_count} bars, "
                                f"entries={result.entry_count}, exits={result.exit_count}"
                            )

                        ui.button("New from Template", on_click=lambda: setattr(editor, "value", SIGNAL_TEMPLATE_SOURCE)).props("dense outline no-caps")
                        ui.button("Validate Contract", on_click=_on_validate).props("dense outline no-caps")
                        ui.button("Save & Reload", on_click=_on_save).props("dense no-caps color=primary")
                        ui.button("Dry-Run Preview", on_click=_on_preview).props("dense no-caps color=secondary")

                    chart = ui.plotly({}).classes("w-full h-96")

        def _refresh_list() -> None:
            plugin_list.clear()
            query = str(search.value or "").strip().lower()
            with plugin_list:
                for item in list_signal_plugin_sources(target_dir):
                    if query and query not in item["name"].lower():
                        continue
                    def _load(p: str = item["path"], n: str = item["name"]) -> None:
                        editor.value = Path(p).read_text(encoding="utf-8")
                        filename_input.value = f"{n}.py"
                    ui.button(item["name"], on_click=_load).props("flat dense align=left").classes("w-full")

        search.on_value_change(lambda _: _refresh_list())
        _refresh_list()


__all__ = [
    "SIGNAL_TEMPLATE_SOURCE",
    "list_signal_plugin_sources",
    "register_signal_studio_page",
]
