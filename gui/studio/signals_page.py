"""NiceGUI ``/studio/signals`` authoring and dry-run preview page."""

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
from gui.studio.signal_drawer import (
    DEFAULT_SIGNAL_PLUGINS_DIR,
    SIGNAL_TEMPLATE_SOURCE,
    SignalWorkbench,
    list_signal_plugin_sources,
)


def register_signal_studio_page(
    *,
    plugins_dir: Path | None = None,
    bars_provider: Callable[[str], pd.DataFrame] | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/signals`` NiceGUI route."""
    target_dir = plugins_dir or DEFAULT_SIGNAL_PLUGINS_DIR

    @ui.page("/studio/signals")
    def _signal_studio_page() -> None:
        apply_viewer_theme()
        render_top_nav("/studio/signals", "Signal Studio")
        render_studio_subnav("/studio/signals")

        with ui.column().classes("w-full gap-3 p-3"):
            SignalWorkbench(
                settings=settings,
                plugins_dir=target_dir,
                bars_provider=bars_provider,
            ).render()


__all__ = [
    "SIGNAL_TEMPLATE_SOURCE",
    "list_signal_plugin_sources",
    "register_signal_studio_page",
]
