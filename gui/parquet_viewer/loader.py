"""Pure-Python allow-listed Parquet browser, metadata reader, and paginated loader."""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from gui.parquet_viewer.models import (
    DEFAULT_PAGE_SIZE,
    ParquetBrowseResult,
    ParquetColumnSchema,
    ParquetFileEntry,
    ParquetFileMetadata,
    ParquetKind,
    ParquetPageResult,
    ParquetRoot,
    ParquetRootCategory,
    ParquetViewMode,
    ROOT_CATEGORY_LABELS,
)
from gui.settings import GuiSettings
from market_data.catalog_codec import decode_fixed128_column

ET_ZONE = ZoneInfo("America/New_York")

DEFAULT_MAX_BROWSE_ENTRIES = 200
DEFAULT_MAX_FILTER_SCAN_ROWS = 200_000

_UNSIGNED_FIXED128_NAMES = frozenset({"volume", "vol", "size", "quantity", "qty", "count"})
_TIMESTAMP_NAME_HINTS = frozenset(
    {"ts_event", "ts_init", "timestamp", "ts", "time", "datetime", "event_ts", "init_ts"}
)
_OHLCV_NAMES = frozenset({"open", "high", "low", "close"})
_SUMMARY_NAMES = frozenset({"symbol", "close", "avg_dollar_volume", "dollar_volume", "atr"})
_EVENTS_NAMES = frozenset({"event_type", "mission_id", "run_id", "strategy_id", "order_id"})


def split_parquet_paths(raw: str | None) -> list[str]:
    """Split semicolon-delimited file paths (e.g. spanning catalog months)."""
    if not raw:
        return []
    return [part.strip() for part in raw.split(";") if part.strip()]


def format_file_size(size_bytes: int | None) -> str:
    """Format byte size into a compact human-readable string."""
    if size_bytes is None or size_bytes < 0:
        return "—"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def build_allowed_roots(
    settings: GuiSettings,
    *,
    repo_root: Path | None = None,
) -> list[ParquetRoot]:
    """Build the strict allow-list of readable Parquet roots from GuiSettings."""
    candidates: list[tuple[ParquetRootCategory, Path | None, bool]] = [
        ("raw_data", settings.raw_data_dir, False),
        ("catalog", settings.catalog_path, False),
        ("summary", settings.summary_dir, False),
        ("events", settings.events_dir, False),
    ]

    effective_repo = repo_root if repo_root is not None else _default_repo_root()
    index_candidates: list[Path] = []
    if settings.env_path is not None:
        index_candidates.append(settings.env_path.parent / "index.parquet")
    repo_index = effective_repo / "env" / "index.parquet"
    if repo_index not in index_candidates:
        index_candidates.append(repo_index)

    for idx_path in index_candidates:
        if idx_path.is_file():
            candidates.append(("repo_index", idx_path, True))
            break

    roots: list[ParquetRoot] = []
    seen_resolved: set[Path] = set()
    for category, raw_path, is_file in candidates:
        if raw_path is None:
            continue
        p = Path(raw_path).expanduser()
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if resolved in seen_resolved:
            continue
        seen_resolved.add(resolved)
        exists = resolved.is_file() if is_file else resolved.is_dir()
        roots.append(
            ParquetRoot(
                category=category,
                label=ROOT_CATEGORY_LABELS[category],
                path=p,
                resolved_path=resolved,
                is_file=is_file,
                exists=exists,
            )
        )
    return roots


def _is_within_root(resolved_target: Path, root: ParquetRoot) -> bool:
    if root.is_file:
        return resolved_target == root.resolved_path
    return resolved_target.is_relative_to(root.resolved_path)


def resolve_allowed_path(
    raw_path: str | Path,
    roots: Sequence[ParquetRoot],
    *,
    expect_file: bool = True,
) -> tuple[Path, ParquetRoot]:
    """Validate and resolve a user-supplied path against the allow-listed roots.

    Raises:
        ValueError: if the path is empty, contains null bytes, or has the wrong kind.
        PermissionError: if the resolved path is outside every allow-listed root.
        FileNotFoundError: if the resolved path does not exist.
    """
    text = str(raw_path).strip()
    if not text:
        raise ValueError("Path is empty.")
    if "\x00" in text:
        raise ValueError("Path contains null byte.")

    try:
        resolved = Path(text).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"Invalid path: {exc}") from exc

    matched_root: ParquetRoot | None = None
    for root in roots:
        if _is_within_root(resolved, root):
            matched_root = root
            break

    if matched_root is None:
        raise PermissionError(
            "Access denied: path is outside allow-listed Parquet roots."
        )

    if not resolved.exists():
        raise FileNotFoundError(f"Path does not exist: {resolved}")

    if expect_file:
        if not resolved.is_file():
            raise ValueError(f"Path is not a file: {resolved}")
        if resolved.suffix.lower() != ".parquet":
            raise ValueError(f"Only .parquet files are allowed: {resolved.name}")
    else:
        if not resolved.is_dir():
            raise ValueError(f"Path is not a directory: {resolved}")

    return resolved, matched_root


def _relative_display(resolved_target: Path, root: ParquetRoot) -> str:
    if root.is_file:
        return root.resolved_path.name
    try:
        rel = resolved_target.relative_to(root.resolved_path)
    except ValueError:
        return str(resolved_target)
    rel_s = rel.as_posix()
    return rel_s if rel_s != "." else ""


def browse_directory(
    root: ParquetRoot,
    *,
    target_dir: str | Path | None = None,
    query: str = "",
    max_entries: int = DEFAULT_MAX_BROWSE_ENTRIES,
) -> ParquetBrowseResult:
    """List subdirectories and .parquet files under a single allow-listed root.

    Uses ``os.scandir`` with prefix/substring filtering and a hard cap so roots
    with 9,000+ symbol directories stay responsive.
    """
    if root.is_file:
        if not root.resolved_path.is_file():
            return ParquetBrowseResult(
                root=root,
                current_dir=str(root.resolved_path),
                relative_dir="",
                error=f"File not found: {root.resolved_path}",
            )
        try:
            st = root.resolved_path.stat()
            size_bytes: int | None = st.st_size
            mtime: float | None = st.st_mtime
        except OSError:
            size_bytes = None
            mtime = None
        entry = ParquetFileEntry(
            name=root.resolved_path.name,
            path=str(root.resolved_path),
            relative_path=root.resolved_path.name,
            is_dir=False,
            size_bytes=size_bytes,
            modified_ts=mtime,
        )
        return ParquetBrowseResult(
            root=root,
            current_dir=str(root.resolved_path.parent),
            relative_dir="",
            entries=[entry],
            total_matched=1,
            truncated=False,
        )

    if not root.resolved_path.is_dir():
        return ParquetBrowseResult(
            root=root,
            current_dir=str(root.resolved_path),
            relative_dir="",
            error=f"Directory not available: {root.resolved_path}",
        )

    if target_dir is None or not str(target_dir).strip():
        resolved_dir = root.resolved_path
    else:
        try:
            resolved_dir = Path(str(target_dir)).expanduser().resolve()
        except OSError as exc:
            return ParquetBrowseResult(
                root=root,
                current_dir=str(root.resolved_path),
                relative_dir="",
                error=f"Invalid directory: {exc}",
            )
        if not resolved_dir.is_relative_to(root.resolved_path):
            return ParquetBrowseResult(
                root=root,
                current_dir=str(root.resolved_path),
                relative_dir="",
                error="Access denied: directory is outside selected root.",
            )
        if not resolved_dir.is_dir():
            return ParquetBrowseResult(
                root=root,
                current_dir=str(root.resolved_path),
                relative_dir="",
                error=f"Directory does not exist: {resolved_dir}",
            )

    parent_dir: str | None = None
    if resolved_dir != root.resolved_path:
        parent_dir = str(resolved_dir.parent)

    needle = query.strip().lower()
    dirs: list[ParquetFileEntry] = []
    files: list[ParquetFileEntry] = []
    total_matched = 0
    cap = max(1, max_entries)

    try:
        with os.scandir(resolved_dir) as it:
            matched_raw: list[tuple[bool, str, os.DirEntry[str]]] = []
            for de in it:
                name = de.name
                if name.startswith("."):
                    continue
                if needle and needle not in name.lower():
                    continue
                try:
                    is_dir = de.is_dir(follow_symlinks=False)
                    if is_dir:
                        matched_raw.append((True, name.lower(), de))
                    elif name.lower().endswith(".parquet") and de.is_file(
                        follow_symlinks=False
                    ):
                        matched_raw.append((False, name.lower(), de))
                except OSError:
                    continue

            total_matched = len(matched_raw)
            # Sort: directories first, prefix matches first when searching, then alphabetical
            if needle:
                matched_raw.sort(
                    key=lambda item: (
                        not item[0],
                        not item[1].startswith(needle),
                        item[1],
                    )
                )
            else:
                matched_raw.sort(key=lambda item: (not item[0], item[1]))

            for is_dir, _key, de in matched_raw[:cap]:
                full_p = Path(de.path)
                size_bytes = None
                mtime = None
                if not is_dir:
                    try:
                        st = de.stat(follow_symlinks=False)
                        size_bytes = st.st_size
                        mtime = st.st_mtime
                    except OSError:
                        pass
                item = ParquetFileEntry(
                    name=de.name,
                    path=str(full_p),
                    relative_path=_relative_display(full_p, root),
                    is_dir=is_dir,
                    size_bytes=size_bytes,
                    modified_ts=mtime,
                )
                if is_dir:
                    dirs.append(item)
                else:
                    files.append(item)
    except OSError as exc:
        logger.warning("Failed scanning directory {}: {}", resolved_dir, exc)
        return ParquetBrowseResult(
            root=root,
            current_dir=str(resolved_dir),
            relative_dir=_relative_display(resolved_dir, root),
            parent_dir=parent_dir,
            error=f"Unable to read directory: {exc}",
        )

    entries = dirs + files
    return ParquetBrowseResult(
        root=root,
        current_dir=str(resolved_dir),
        relative_dir=_relative_display(resolved_dir, root),
        parent_dir=parent_dir,
        entries=entries,
        total_matched=total_matched,
        truncated=total_matched > len(entries),
    )


def _is_fixed128_type(dtype: pa.DataType) -> bool:
    return bool(pa.types.is_fixed_size_binary(dtype) and dtype.byte_width == 16)


def _is_ns_timestamp_column(name: str, dtype: pa.DataType) -> bool:
    low = name.lower()
    if pa.types.is_uint64(dtype) or pa.types.is_int64(dtype):
        return (
            low in _TIMESTAMP_NAME_HINTS
            or low.startswith("ts_")
            or low.endswith("_ns")
            or low.endswith("_ts")
        )
    if pa.types.is_timestamp(dtype):
        return True
    return False


def _is_signed_fixed128(name: str) -> bool:
    return name.lower() not in _UNSIGNED_FIXED128_NAMES


def detect_parquet_kind(
    schema: pa.Schema,
    *,
    root_category: ParquetRootCategory | None = None,
) -> ParquetKind:
    """Detect whether a Parquet schema represents Nautilus bars, raw OHLCV, etc."""
    names_low = {f.name.lower() for f in schema}
    has_fixed128 = any(_is_fixed128_type(f.type) for f in schema)
    has_ts_hint = any(_is_ns_timestamp_column(f.name, f.type) for f in schema)

    if has_fixed128 and has_ts_hint and bool(names_low & _OHLCV_NAMES):
        return "nautilus_bars"
    if len(names_low & _OHLCV_NAMES) >= 4 and has_ts_hint:
        return "ohlcv_raw"
    if root_category == "summary" or len(names_low & _SUMMARY_NAMES) >= 3:
        return "summary"
    if root_category == "events" or len(names_low & _EVENTS_NAMES) >= 2:
        return "events"
    return "generic"


def read_parquet_metadata(
    path: Path,
    *,
    root: ParquetRoot | None = None,
) -> ParquetFileMetadata:
    """Read Parquet file size, row count, row groups, and Arrow schema."""
    stat = path.stat()
    with pq.ParquetFile(path) as pf:
        arrow_schema = pf.schema_arrow
        columns: list[ParquetColumnSchema] = []
        has_fixed128 = False
        has_ns_timestamps = False
        for field in arrow_schema:
            is_f128 = _is_fixed128_type(field.type)
            is_ns = _is_ns_timestamp_column(field.name, field.type)
            has_fixed128 = has_fixed128 or is_f128
            has_ns_timestamps = has_ns_timestamps or is_ns
            columns.append(
                ParquetColumnSchema(
                    name=field.name,
                    type_str=str(field.type),
                    nullable=bool(field.nullable),
                    is_fixed128=is_f128,
                    is_ns_timestamp=is_ns,
                    signed_fixed128=_is_signed_fixed128(field.name),
                )
            )
        num_rows = int(pf.metadata.num_rows) if pf.metadata is not None else 0
        num_row_groups = int(pf.num_row_groups)

    root_cat = root.category if root is not None else None
    kind = detect_parquet_kind(arrow_schema, root_category=root_cat)
    return ParquetFileMetadata(
        path=str(path),
        filename=path.name,
        root_category=root_cat,
        root_label=root.label if root is not None else None,
        size_bytes=int(stat.st_size),
        num_rows=num_rows,
        num_row_groups=num_row_groups,
        kind=kind,
        columns=columns,
        has_fixed128=has_fixed128,
        has_ns_timestamps=has_ns_timestamps,
    )


def _format_decoded_float(value: float) -> str:
    if not np.isfinite(value):
        return "null"
    formatted = f"{value:.8f}".rstrip("0").rstrip(".")
    return formatted if formatted != "-0" else "0"


def _format_ns_timestamp(ns_value: int, *, tz: timezone | ZoneInfo) -> str:
    sec, rem_ns = divmod(ns_value, 1_000_000_000)
    try:
        dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        if tz is not timezone.utc:
            dt = dt.astimezone(tz)
    except (OverflowError, OSError, ValueError):
        return str(ns_value)
    ms = rem_ns // 1_000_000
    return f"{dt.strftime('%Y-%m-%d %H:%M:%S')}.{ms:03d}"


def _format_arrow_timestamp(value: object, *, tz: timezone | ZoneInfo) -> str:
    if value is None:
        return "null"
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        if tz is not timezone.utc:
            dt = dt.astimezone(tz)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return str(value)


def _format_raw_cell(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, (bytes, bytearray, memoryview)):
        b = bytes(value)
        return f"0x{b.hex()}"
    return str(value)


def _format_table_slice(
    table: pa.Table,
    *,
    mode: ParquetViewMode,
) -> tuple[list[str], list[dict[str, str]]]:
    """Convert an Arrow Table slice to display column names and string row dicts."""
    n = table.num_rows
    if table.num_columns == 0:
        return [], []

    col_names: list[str] = []
    col_values: list[list[str]] = []

    for idx in range(table.num_columns):
        field = table.schema.field(idx)
        col = table.column(idx)
        name = field.name
        dtype = field.type

        if mode == "decoded" and _is_fixed128_type(dtype):
            decoded = decode_fixed128_column(
                col, signed=_is_signed_fixed128(name)
            )
            col_names.append(name)
            col_values.append([_format_decoded_float(float(v)) for v in decoded])
            continue

        if mode == "decoded" and _is_ns_timestamp_column(name, dtype):
            if pa.types.is_timestamp(dtype):
                py_vals = col.to_pylist()
                col_names.append(f"{name}_utc")
                col_values.append(
                    [_format_arrow_timestamp(v, tz=timezone.utc) for v in py_vals]
                )
                col_names.append(f"{name}_et")
                col_values.append(
                    [_format_arrow_timestamp(v, tz=ET_ZONE) for v in py_vals]
                )
                continue

            py_vals = col.to_pylist()
            utc_list: list[str] = []
            et_list: list[str] = []
            for v in py_vals:
                if v is None:
                    utc_list.append("null")
                    et_list.append("null")
                elif isinstance(v, int) and v >= 0:
                    utc_list.append(_format_ns_timestamp(v, tz=timezone.utc))
                    et_list.append(_format_ns_timestamp(v, tz=ET_ZONE))
                else:
                    s = str(v)
                    utc_list.append(s)
                    et_list.append(s)
            col_names.append(f"{name}_utc")
            col_values.append(utc_list)
            col_names.append(f"{name}_et")
            col_values.append(et_list)
            continue

        py_vals = col.to_pylist()
        col_names.append(name)
        col_values.append([_format_raw_cell(v) for v in py_vals])

    rows: list[dict[str, str]] = []
    for row_i in range(n):
        row_dict: dict[str, str] = {"_row_idx": str(row_i)}
        for col_i, c_name in enumerate(col_names):
            row_dict[c_name] = col_values[col_i][row_i]
        rows.append(row_dict)

    return col_names, rows


def _read_row_range_table(
    pf: pq.ParquetFile,
    start_row: int,
    end_row: int,
) -> pa.Table:
    """Read rows ``[start_row, end_row)`` touching only overlapping row groups."""
    if end_row <= start_row or pf.num_row_groups == 0:
        return pf.schema_arrow.empty_table()

    tables: list[pa.Table] = []
    cursor = 0
    for rg_idx in range(pf.num_row_groups):
        rg_rows = int(pf.metadata.row_group(rg_idx).num_rows)
        rg_start = cursor
        rg_end = cursor + rg_rows
        cursor = rg_end

        if rg_end <= start_row:
            continue
        if rg_start >= end_row:
            break

        rg_table = pf.read_row_group(rg_idx)
        slice_start = max(0, start_row - rg_start)
        slice_len = min(rg_rows, end_row - rg_start) - slice_start
        if slice_len > 0:
            tables.append(rg_table.slice(slice_start, slice_len))

    if not tables:
        return pf.schema_arrow.empty_table()
    if len(tables) == 1:
        return tables[0]
    return pa.concat_tables(tables)


def _row_matches_filter(
    row: dict[str, str],
    col_names: Sequence[str],
    *,
    needle_lower: str,
    filter_column: str | None,
) -> bool:
    if filter_column and filter_column in row:
        return needle_lower in row[filter_column].lower()
    if filter_column and filter_column not in col_names:
        return False
    for name in col_names:
        if needle_lower in row.get(name, "").lower():
            return True
    return False


def read_parquet_page(
    path: Path,
    *,
    mode: ParquetViewMode = "decoded",
    page_index: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
    filter_text: str = "",
    filter_column: str | None = None,
    max_filter_scan_rows: int = DEFAULT_MAX_FILTER_SCAN_ROWS,
) -> ParquetPageResult:
    """Read a paginated slice of a Parquet file with optional text/column filtering."""
    safe_page_size = max(1, min(int(page_size), 500))
    safe_page_idx = max(0, int(page_index))
    needle = filter_text.strip()
    needle_lower = needle.lower()
    filter_active = bool(needle)

    try:
        with pq.ParquetFile(path) as pf:
            total_rows = int(pf.metadata.num_rows) if pf.metadata is not None else 0
            if total_rows == 0 or pf.schema_arrow.names == []:
                col_names = list(pf.schema_arrow.names)
                return ParquetPageResult(
                    path=str(path),
                    mode=mode,
                    column_names=col_names,
                    rows=[],
                    page_index=0,
                    page_size=safe_page_size,
                    total_rows=total_rows,
                    filtered_total=0,
                    total_pages=1,
                    start_row=0,
                    end_row=0,
                    filter_active=filter_active,
                    filter_column=filter_column,
                    filter_text=needle,
                )

            if not filter_active:
                total_pages = max(1, (total_rows + safe_page_size - 1) // safe_page_size)
                clamped_page = min(safe_page_idx, total_pages - 1)
                start_row = clamped_page * safe_page_size
                end_row = min(total_rows, start_row + safe_page_size)
                sliced = _read_row_range_table(pf, start_row, end_row)
                col_names, rows = _format_table_slice(sliced, mode=mode)
                for offset_i, r in enumerate(rows):
                    r["_row_idx"] = str(start_row + offset_i)
                return ParquetPageResult(
                    path=str(path),
                    mode=mode,
                    column_names=col_names,
                    rows=rows,
                    page_index=clamped_page,
                    page_size=safe_page_size,
                    total_rows=total_rows,
                    filtered_total=total_rows,
                    total_pages=total_pages,
                    start_row=start_row,
                    end_row=end_row,
                    filter_active=False,
                    filter_column=filter_column,
                    filter_text="",
                )

            # Filtered scan across row groups (bounded by max_filter_scan_rows)
            scanned = 0
            matched_rows: list[dict[str, str]] = []
            col_names: list[str] = []
            filter_truncated = False
            abs_row_cursor = 0

            for rg_idx in range(pf.num_row_groups):
                if scanned >= max_filter_scan_rows:
                    filter_truncated = True
                    break
                rg_table = pf.read_row_group(rg_idx)
                remaining = max_filter_scan_rows - scanned
                if rg_table.num_rows > remaining:
                    rg_table = rg_table.slice(0, remaining)
                    filter_truncated = True
                scanned += rg_table.num_rows

                rg_cols, rg_formatted = _format_table_slice(rg_table, mode=mode)
                if not col_names:
                    col_names = rg_cols
                for local_i, r in enumerate(rg_formatted):
                    r["_row_idx"] = str(abs_row_cursor + local_i)
                    if _row_matches_filter(
                        r,
                        col_names,
                        needle_lower=needle_lower,
                        filter_column=filter_column,
                    ):
                        matched_rows.append(r)
                abs_row_cursor += len(rg_formatted)

            filtered_total = len(matched_rows)
            total_pages = max(1, (filtered_total + safe_page_size - 1) // safe_page_size)
            clamped_page = min(safe_page_idx, total_pages - 1)
            start_idx = clamped_page * safe_page_size
            end_idx = min(filtered_total, start_idx + safe_page_size)
            page_rows = matched_rows[start_idx:end_idx]

            return ParquetPageResult(
                path=str(path),
                mode=mode,
                column_names=col_names,
                rows=page_rows,
                page_index=clamped_page,
                page_size=safe_page_size,
                total_rows=total_rows,
                filtered_total=filtered_total,
                total_pages=total_pages,
                start_row=start_idx,
                end_row=end_idx,
                filter_active=True,
                filter_truncated=filter_truncated,
                filter_column=filter_column,
                filter_text=needle,
            )
    except (OSError, pa.ArrowException, ValueError, TypeError) as exc:
        logger.warning("Failed reading Parquet file {}: {}", path, exc)
        return ParquetPageResult(
            path=str(path),
            mode=mode,
            page_index=0,
            page_size=safe_page_size,
            filter_active=filter_active,
            filter_column=filter_column,
            filter_text=needle,
            error=f"Unable to read Parquet file: {exc}",
        )
