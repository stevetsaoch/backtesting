"""NiceGUI Strategy Studio pages and Postgres-free preview sandbox."""

from gui.studio.indicator_drawer import (
    COMPOSITE_INDICATOR_TEMPLATE_SOURCE,
    INDICATOR_FIELD_TEMPLATE_SOURCE,
    IndicatorWorkbench,
    IndicatorWorkbenchCallbacks,
    IndicatorWorkbenchContext,
)
from gui.studio.indicators_page import (
    INDICATOR_TEMPLATE_SOURCE,
    register_indicator_studio_page,
)
from gui.studio.preset_state import (
    PresetStudioState,
    PresetValidationSummary,
    SCREENER_DRAFT_STORE,
    SHARED_SCREENER_DRAFT,
    ScreenerDraftEntry,
    ScreenerDraftStore,
    SharedScreenerDraft,
)
from gui.studio.presets_page import register_preset_studio_page
from gui.studio.sandbox import (
    CatalogPreviewRequest,
    IndicatorPreviewResult,
    SignalPreviewResult,
    load_bars_from_parquet,
    load_catalog_preview_bars,
    run_indicator_preview,
    run_signal_preview,
)
from gui.studio.signal_drawer import (
    SignalWorkbench,
    SignalWorkbenchCallbacks,
    SignalWorkbenchContext,
)
from gui.studio.signals_page import (
    SIGNAL_TEMPLATE_SOURCE,
    register_signal_studio_page,
)

__all__ = [
    "COMPOSITE_INDICATOR_TEMPLATE_SOURCE",
    "CatalogPreviewRequest",
    "INDICATOR_FIELD_TEMPLATE_SOURCE",
    "INDICATOR_TEMPLATE_SOURCE",
    "IndicatorPreviewResult",
    "IndicatorWorkbench",
    "IndicatorWorkbenchCallbacks",
    "IndicatorWorkbenchContext",
    "PresetStudioState",
    "PresetValidationSummary",
    "SCREENER_DRAFT_STORE",
    "SHARED_SCREENER_DRAFT",
    "SIGNAL_TEMPLATE_SOURCE",
    "ScreenerDraftEntry",
    "ScreenerDraftStore",
    "SharedScreenerDraft",
    "SignalPreviewResult",
    "SignalWorkbench",
    "SignalWorkbenchCallbacks",
    "SignalWorkbenchContext",
    "load_bars_from_parquet",
    "load_catalog_preview_bars",
    "register_indicator_studio_page",
    "register_preset_studio_page",
    "register_signal_studio_page",
    "run_indicator_preview",
    "run_signal_preview",
]
