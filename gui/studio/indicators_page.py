"""NiceGUI ``/studio/indicators`` authoring and dry-run preview page."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pandas as pd
from nicegui import ui

from gui.components.nav import (
    apply_viewer_theme,
    render_studio_subnav,
    render_top_nav,
)
from gui.settings import GuiSettings
from gui.studio.indicator_drawer import (
    DEFAULT_INDICATOR_PLUGINS_DIR,
    INDICATOR_FIELD_TEMPLATE_SOURCE as INDICATOR_TEMPLATE_SOURCE,
    IndicatorWorkbench,
    list_indicator_plugin_sources,
)


def register_indicator_studio_page(
    *,
    plugins_dir: Path | None = None,
    bars_provider: Callable[[str], pd.DataFrame] | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/indicators`` NiceGUI route."""
    target_dir = plugins_dir or DEFAULT_INDICATOR_PLUGINS_DIR

    @ui.page("/studio/indicators")
    def _indicator_studio_page() -> None:
        apply_viewer_theme()
        render_top_nav("/studio/indicators", "Indicator Studio")
        render_studio_subnav("/studio/indicators")

        with ui.column().classes("w-full gap-3 p-3"):
            IndicatorWorkbench(
                settings=settings,
                plugins_dir=target_dir,
                bars_provider=bars_provider,
            ).render()


__all__ = [
    "INDICATOR_TEMPLATE_SOURCE",
    "list_indicator_plugin_sources",
    "register_indicator_studio_page",
]
