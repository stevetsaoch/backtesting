"""NiceGUI Strategy Studio pages and Postgres-free preview sandbox."""

from gui.studio.indicators_page import (
    INDICATOR_TEMPLATE_SOURCE,
    register_indicator_studio_page,
)
from gui.studio.preset_state import (
    PresetStudioState,
    SHARED_SCREENER_DRAFT,
    SharedScreenerDraft,
)
from gui.studio.presets_page import register_preset_studio_page
from gui.studio.sandbox import (
    IndicatorPreviewResult,
    SignalPreviewResult,
    load_bars_from_parquet,
    run_indicator_preview,
    run_signal_preview,
)
from gui.studio.signals_page import (
    SIGNAL_TEMPLATE_SOURCE,
    register_signal_studio_page,
)

__all__ = [
    "INDICATOR_TEMPLATE_SOURCE",
    "IndicatorPreviewResult",
    "PresetStudioState",
    "SHARED_SCREENER_DRAFT",
    "SIGNAL_TEMPLATE_SOURCE",
    "SharedScreenerDraft",
    "SignalPreviewResult",
    "load_bars_from_parquet",
    "register_indicator_studio_page",
    "register_preset_studio_page",
    "register_signal_studio_page",
    "run_indicator_preview",
    "run_signal_preview",
]
