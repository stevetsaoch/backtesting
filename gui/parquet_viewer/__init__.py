"""Reusable read-only Parquet content viewer package.

Keep this module free of NiceGUI imports so ``gui.parquet_viewer.loader`` and
``gui.parquet_viewer.models`` stay unit-testable without NiceGUI.
"""

from gui.parquet_viewer.loader import (
    DEFAULT_MAX_BROWSE_ENTRIES,
    browse_directory,
    build_allowed_roots,
    detect_parquet_kind,
    format_file_size,
    read_parquet_metadata,
    read_parquet_page,
    resolve_allowed_path,
    split_parquet_paths,
)
from gui.parquet_viewer.models import (
    DEFAULT_PAGE_SIZE,
    PAGE_SIZE_OPTIONS,
    PARQUET_KIND_LABELS,
    ROOT_CATEGORY_LABELS,
    ParquetBrowseResult,
    ParquetColumnSchema,
    ParquetFileEntry,
    ParquetFileMetadata,
    ParquetKind,
    ParquetPageResult,
    ParquetPair,
    ParquetPairSide,
    ParquetRoot,
    ParquetRootCategory,
    ParquetViewMode,
)
from gui.parquet_viewer.state import ParquetViewerState

__all__ = [
    "DEFAULT_MAX_BROWSE_ENTRIES",
    "DEFAULT_PAGE_SIZE",
    "PAGE_SIZE_OPTIONS",
    "PARQUET_KIND_LABELS",
    "ROOT_CATEGORY_LABELS",
    "ParquetBrowseResult",
    "ParquetColumnSchema",
    "ParquetFileEntry",
    "ParquetFileMetadata",
    "ParquetKind",
    "ParquetPageResult",
    "ParquetPair",
    "ParquetPairSide",
    "ParquetRoot",
    "ParquetRootCategory",
    "ParquetViewMode",
    "ParquetViewerState",
    "browse_directory",
    "build_allowed_roots",
    "detect_parquet_kind",
    "format_file_size",
    "read_parquet_metadata",
    "read_parquet_page",
    "resolve_allowed_path",
    "split_parquet_paths",
]
