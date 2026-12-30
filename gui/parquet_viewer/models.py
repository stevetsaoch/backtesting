"""Pydantic V2 DTOs for the read-only Parquet content viewer."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ParquetRootCategory = Literal[
    "raw_data",
    "catalog",
    "summary",
    "events",
    "repo_index",
]

ParquetKind = Literal[
    "nautilus_bars",
    "ohlcv_raw",
    "summary",
    "events",
    "generic",
]

ParquetViewMode = Literal["decoded", "raw"]

ParquetPairSide = Literal["raw", "catalog"]

PAGE_SIZE_OPTIONS: tuple[int, ...] = (50, 100, 250, 500)
DEFAULT_PAGE_SIZE: int = 100

ROOT_CATEGORY_LABELS: dict[ParquetRootCategory, str] = {
    "raw_data": "Raw Data",
    "catalog": "Catalog",
    "summary": "Summary",
    "events": "Run Events",
    "repo_index": "Repo Index",
}

PARQUET_KIND_LABELS: dict[ParquetKind, str] = {
    "nautilus_bars": "Nautilus Bars",
    "ohlcv_raw": "Raw OHLCV",
    "summary": "Summary",
    "events": "Run Events",
    "generic": "Generic Parquet",
}


class ParquetRoot(BaseModel):
    """Allow-listed filesystem root (directory or single file)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: ParquetRootCategory
    label: str
    path: Path
    resolved_path: Path
    is_file: bool = False
    exists: bool = False


class ParquetFileEntry(BaseModel):
    """Single directory or Parquet file item returned by the browser."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    path: str
    relative_path: str
    is_dir: bool
    size_bytes: int | None = None
    modified_ts: float | None = None


class ParquetBrowseResult(BaseModel):
    """Capped directory listing under an allow-listed root."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: ParquetRoot
    current_dir: str
    relative_dir: str
    parent_dir: str | None = None
    entries: list[ParquetFileEntry] = Field(default_factory=list)
    total_matched: int = 0
    truncated: bool = False
    error: str | None = None


class ParquetColumnSchema(BaseModel):
    """Schema metadata for a single Parquet/Arrow column."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    type_str: str
    nullable: bool = True
    is_fixed128: bool = False
    is_ns_timestamp: bool = False
    signed_fixed128: bool = True


class ParquetFileMetadata(BaseModel):
    """File-level Parquet metadata inspected via ParquetFile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    filename: str
    root_category: ParquetRootCategory | None = None
    root_label: str | None = None
    size_bytes: int = 0
    num_rows: int = 0
    num_row_groups: int = 0
    kind: ParquetKind = "generic"
    columns: list[ParquetColumnSchema] = Field(default_factory=list)
    has_fixed128: bool = False
    has_ns_timestamps: bool = False


class ParquetPageResult(BaseModel):
    """Paginated slice of Parquet rows ready for tabular display."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    mode: ParquetViewMode = "decoded"
    column_names: list[str] = Field(default_factory=list)
    rows: list[dict[str, str]] = Field(default_factory=list)
    page_index: int = Field(default=0, ge=0)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1)
    total_rows: int = Field(default=0, ge=0)
    filtered_total: int = Field(default=0, ge=0)
    total_pages: int = Field(default=1, ge=1)
    start_row: int = Field(default=0, ge=0)
    end_row: int = Field(default=0, ge=0)
    filter_active: bool = False
    filter_truncated: bool = False
    filter_column: str | None = None
    filter_text: str = ""
    error: str | None = None


class ParquetPair(BaseModel):
    """Optional paired raw and catalog file paths for quick switching."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = ""
    raw_paths: list[str] = Field(default_factory=list)
    catalog_paths: list[str] = Field(default_factory=list)
    initial_side: ParquetPairSide = "raw"

    @property
    def has_both(self) -> bool:
        return bool(self.raw_paths) and bool(self.catalog_paths)
