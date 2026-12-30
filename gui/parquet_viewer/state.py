"""Dedicated state object for the reusable Parquet viewer panel."""

from __future__ import annotations

from gui.parquet_viewer.loader import build_allowed_roots
from gui.parquet_viewer.models import (
    DEFAULT_PAGE_SIZE,
    ParquetFileMetadata,
    ParquetPageResult,
    ParquetPair,
    ParquetPairSide,
    ParquetRoot,
    ParquetViewMode,
)
from gui.settings import GuiSettings


class ParquetViewerState:
    """Centralized state for a ParquetViewerPanel instance."""

    def __init__(self, settings: GuiSettings) -> None:
        self.settings = settings
        self.allowed_roots: list[ParquetRoot] = build_allowed_roots(settings)
        self.current_path: str | None = None
        self.pair: ParquetPair | None = None
        self.active_side: ParquetPairSide = "raw"
        self.mode: ParquetViewMode = "decoded"
        self.page_size: int = DEFAULT_PAGE_SIZE
        self.page_index: int = 0
        self.filter_column: str | None = None
        self.filter_text: str = ""
        self.metadata: ParquetFileMetadata | None = None
        self.page_result: ParquetPageResult | None = None
        self.error_message: str | None = None
        self.is_loading: bool = False
        self.load_generation: int = 0

    def refresh_roots(self) -> list[ParquetRoot]:
        self.allowed_roots = build_allowed_roots(self.settings)
        return self.allowed_roots

    def paths_for_side(self, side: ParquetPairSide) -> list[str]:
        if self.pair is None:
            return []
        return list(self.pair.raw_paths if side == "raw" else self.pair.catalog_paths)
