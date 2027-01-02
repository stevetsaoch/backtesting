"""NiceGUI ``/studio/indicators`` authoring and dry-run preview page."""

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
from gui.studio.sandbox import load_bars_from_parquet, run_indicator_preview
from indicator.validator import save_and_reload_indicator_module, validate_indicator_source

DEFAULT_INDICATOR_PLUGINS_DIR = Path("indicator/plugins")

INDICATOR_TEMPLATE_SOURCE = '''"""Custom indicator plugin authored in Indicator Studio."""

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
    description: str = "Custom indicator plugin."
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


def register_indicator_studio_page(
    *,
    plugins_dir: Path | None = None,
    bars_provider: Callable[[str], pd.DataFrame] | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/indicators`` NiceGUI route."""
    del settings
    target_dir = plugins_dir or DEFAULT_INDICATOR_PLUGINS_DIR

    @ui.page("/studio/indicators")
    def _indicator_studio_page() -> None:
        apply_viewer_theme()
        render_top_nav("/studio/indicators", "Indicator Studio")
        render_studio_subnav("/studio/indicators")

        with ui.column().classes("w-full gap-3 p-3"):
            with ui.row().classes("w-full no-wrap gap-3"):
                with ui.card().classes("viewer-card w-64 p-3 gap-2"):
                    search = ui.input("Search plugins").classes("w-full")
                    plugin_list = ui.column().classes("w-full gap-1")
                    filename_input = ui.input(
                        "Filename", value="custom_indicator.py"
                    ).classes("w-full")
                    symbol_input = ui.input("Symbol", value="AAPL.SIM").classes("w-full")
                    parquet_input = ui.input(
                        "Local Parquet Path", value=""
                    ).classes("w-full")
                    params_input = ui.input(
                        "Params JSON", value="{}"
                    ).classes("w-full")

                with ui.card().classes("viewer-card flex-1 p-3 gap-2"):
                    editor = ui.textarea(
                        "Plugin Source (.py)",
                        value=INDICATOR_TEMPLATE_SOURCE,
                    ).classes("w-full font-mono").props("rows=18 outlined")
                    status_banner = ui.label("Ready").classes("text-caption")
                    with ui.row().classes("top-toolbar items-center gap-2"):
                        async def _on_validate() -> None:
                            report = await run.cpu_bound(
                                validate_indicator_source,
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
                            fname = str(filename_input.value or "custom_indicator.py").strip()
                            if not fname.endswith(".py"):
                                fname = f"{fname}.py"
                            report = await run.io_bound(
                                save_and_reload_indicator_module,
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
                                run_indicator_preview,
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
                                f"traces={list(result.trace_names)}"
                            )

                        ui.button("New from Template", on_click=lambda: setattr(editor, "value", INDICATOR_TEMPLATE_SOURCE)).props("dense outline no-caps")
                        ui.button("Validate Contract", on_click=_on_validate).props("dense outline no-caps")
                        ui.button("Save & Reload", on_click=_on_save).props("dense no-caps color=primary")
                        ui.button("Dry-Run Preview", on_click=_on_preview).props("dense no-caps color=secondary")

                    chart = ui.plotly({}).classes("w-full h-96")

        def _refresh_list() -> None:
            plugin_list.clear()
            query = str(search.value or "").strip().lower()
            with plugin_list:
                for item in list_indicator_plugin_sources(target_dir):
                    if query and query not in item["name"].lower():
                        continue
                    def _load(p: str = item["path"], n: str = item["name"]) -> None:
                        editor.value = Path(p).read_text(encoding="utf-8")
                        filename_input.value = f"{n}.py"
                    ui.button(item["name"], on_click=_load).props("flat dense align=left").classes("w-full")

        search.on_value_change(lambda _: _refresh_list())
        _refresh_list()


__all__ = [
    "INDICATOR_TEMPLATE_SOURCE",
    "list_indicator_plugin_sources",
    "register_indicator_studio_page",
]
