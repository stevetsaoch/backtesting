"""Centralized state, column schemas, and pure in-memory filters for /data."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from gui.data_status.loader import DEFAULT_PAGE_LIMIT
from gui.models import (
    AssetStatusRow,
    CatalogFileStatusRow,
    DataStatusSnapshot,
    DiskCheckStatus,
    RawFileStatusRow,
)
from gui.settings import GuiSettings

ROWS_PER_PAGE_OPTIONS: list[int] = [25, 50, 100, 200]

ASSET_TABLE_COLUMNS: list[dict[str, Any]] = [
    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left", "sortable": True},
    {"name": "name", "label": "Name", "field": "name", "align": "left", "sortable": True},
    {"name": "exchange", "label": "Exchange", "field": "exchange", "align": "left", "sortable": True},
    {"name": "asset_status", "label": "Status", "field": "asset_status", "align": "left", "sortable": True},
    {"name": "audit_flag", "label": "Audit State", "field": "audit_flag", "align": "left", "sortable": True},
    {"name": "last_audited_at", "label": "Last Audited", "field": "last_audited_at", "align": "left", "sortable": True},
    {"name": "raw_progress", "label": "Raw (Audited/Total)", "field": "raw_audited_months", "align": "right", "sortable": True},
    {"name": "catalog_progress", "label": "Catalog (OK/Stale/Err)", "field": "catalog_up_to_date_months", "align": "right", "sortable": True},
    {"name": "span", "label": "Span", "field": "span", "align": "left", "sortable": False},
]

RAW_FILE_COLUMNS: list[dict[str, Any]] = [
    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left", "sortable": True},
    {"name": "ym_label", "label": "Month", "field": "ym_label", "align": "left", "sortable": True},
    {"name": "audit_status", "label": "Audited?", "field": "audit_status", "align": "left", "sortable": True},
    {"name": "audited_at", "label": "Audited At", "field": "audited_at", "align": "left", "sortable": True},
    {"name": "checked_at", "label": "Checked At", "field": "checked_at", "align": "left", "sortable": True},
    {"name": "transform_status", "label": "Transformed?", "field": "transform_status", "align": "left", "sortable": True},
    {"name": "transformed_at", "label": "Transformed At", "field": "transformed_at", "align": "left", "sortable": True},
    {"name": "disk_status", "label": "Disk", "field": "disk_status", "align": "left", "sortable": True},
    {"name": "file_path", "label": "File Path", "field": "file_path", "align": "left", "sortable": False},
    {"name": "inspect", "label": "Inspect", "field": "file_path", "align": "center", "sortable": False},
]

CATALOG_FILE_COLUMNS: list[dict[str, Any]] = [
    {"name": "symbol", "label": "Symbol", "field": "symbol", "align": "left", "sortable": True},
    {"name": "ym_label", "label": "Month", "field": "ym_label", "align": "left", "sortable": True},
    {"name": "status", "label": "Status", "field": "status", "align": "left", "sortable": True},
    {"name": "sync_status", "label": "Sync", "field": "sync_status", "align": "left", "sortable": True},
    {"name": "raw_bar_count", "label": "Raw Bars", "field": "raw_bar_count", "align": "right", "sortable": True},
    {"name": "catalog_bar_count", "label": "Catalog Bars", "field": "catalog_bar_count", "align": "right", "sortable": True},
    {"name": "bar_count_delta", "label": "Δ Bars", "field": "bar_count_delta", "align": "right", "sortable": True},
    {"name": "timestamps_label", "label": "First/Last", "field": "timestamps_label", "align": "left", "sortable": True},
    {"name": "transformed_at", "label": "Transformed At", "field": "transformed_at", "align": "left", "sortable": True},
    {"name": "disk_status", "label": "Disk", "field": "disk_status", "align": "left", "sortable": True},
    {"name": "issue_summary", "label": "Issue", "field": "issue_summary", "align": "left", "sortable": False},
]


class DataStatusState:
    """Centralized reactive state for the /data page."""

    def __init__(self, settings: GuiSettings) -> None:
        self.settings = settings
        self.timeframe: str = "1Min"
        self.snapshot: DataStatusSnapshot | None = None
        self.active_tab: Literal["assets", "raw", "catalog"] = "assets"
        self.is_loading: bool = False
        self.is_verifying_disk: bool = False
        self.load_generation: int = 0
        self.assets_generation: int = 0
        self.raw_generation: int = 0
        self.catalog_generation: int = 0

        # Server-side pagination state
        self.page_limit: int = DEFAULT_PAGE_LIMIT
        self.assets_page_rows: list[AssetStatusRow] = []
        self.assets_total: int = 0
        self.assets_offset: int = 0

        self.raw_page_rows: list[RawFileStatusRow] = []
        self.raw_total: int = 0
        self.raw_offset: int = 0
        self.raw_loaded: bool = False

        self.catalog_page_rows: list[CatalogFileStatusRow] = []
        self.catalog_total: int = 0
        self.catalog_offset: int = 0

        # Shared top-level filters
        self.selected_exchanges: list[str] = []
        self.selected_asset_status: str | None = None
        self.symbol_query: str = ""

        # Raw tab filters
        self.raw_audit_filter: str | None = None
        self.raw_transform_filter: str | None = None
        self.raw_year_filter: int | None = None
        self.raw_month_filter: int | None = None

        # Catalog tab filters
        self.catalog_status_filter: list[str] = []
        self.catalog_mismatch_only: bool = False
        self.catalog_year_filter: int | None = None
        self.catalog_month_filter: int | None = None

        # On-demand disk verification cache keyed by path
        self.raw_disk_status: dict[str, DiskCheckStatus] = {}
        self.catalog_disk_status: dict[str, DiskCheckStatus] = {}

    def _allowed_symbols(self) -> set[str] | None:
        """Return symbol allow-set constrained by shared exchange/status/search filters."""
        if self.snapshot is None:
            return None
        need_filter = bool(
            self.selected_exchanges
            or self.selected_asset_status
            or self.symbol_query.strip()
        )
        if not need_filter:
            return None
        return {r.symbol for r in self.filtered_assets()}

    def filtered_assets(self) -> list[AssetStatusRow]:
        if self.snapshot is None:
            return []
        ex_set = {e.upper() for e in self.selected_exchanges}
        status_target = (
            self.selected_asset_status.lower() if self.selected_asset_status else None
        )
        needle = self.symbol_query.strip().upper()
        out: list[AssetStatusRow] = []
        for row in self.snapshot.assets:
            if ex_set and row.exchange.upper() not in ex_set:
                continue
            if status_target and row.asset_status.lower() != status_target:
                continue
            if needle:
                name_up = (row.name or "").upper()
                if needle not in row.symbol.upper() and needle not in name_up:
                    continue
            out.append(row)
        return out

    def filtered_raw_files(self) -> list[RawFileStatusRow]:
        if self.snapshot is None:
            return []
        allowed = self._allowed_symbols()
        out: list[RawFileStatusRow] = []
        for row in self.snapshot.raw_files:
            if allowed is not None and row.symbol not in allowed:
                continue
            if self.raw_audit_filter and row.audit_status != self.raw_audit_filter:
                continue
            if self.raw_transform_filter and row.transform_status != self.raw_transform_filter:
                continue
            if self.raw_year_filter is not None and row.year != self.raw_year_filter:
                continue
            if self.raw_month_filter is not None and row.month != self.raw_month_filter:
                continue
            out.append(row)
        return out

    def filtered_catalog_files(self) -> list[CatalogFileStatusRow]:
        if self.snapshot is None:
            return []
        allowed = self._allowed_symbols()
        status_set = set(self.catalog_status_filter)
        out: list[CatalogFileStatusRow] = []
        for row in self.snapshot.catalog_files:
            if allowed is not None and row.symbol not in allowed:
                continue
            if status_set and row.status not in status_set:
                continue
            if self.catalog_mismatch_only:
                active_mismatch = bool(
                    row.mismatch_reason and row.status != "replaced"
                )
                has_issue = bool(
                    active_mismatch
                    or row.error_message
                    or row.status in ("failed", "missing_raw")
                    or (row.bar_count_delta is not None and row.bar_count_delta != 0)
                    or row.timestamps_match is False
                )
                if not has_issue:
                    continue
            if self.catalog_year_filter is not None and row.year != self.catalog_year_filter:
                continue
            if self.catalog_month_filter is not None and row.month != self.catalog_month_filter:
                continue
            out.append(row)
        return out

    def disk_status_for_raw(self, file_path: str) -> DiskCheckStatus:
        return self.raw_disk_status.get(file_path, "unchecked")

    def disk_status_for_catalog(self, file_path: str | None) -> DiskCheckStatus:
        if not file_path:
            return "unchecked"
        return self.catalog_disk_status.get(file_path, "unchecked")


def extract_table_row_payload(args: object) -> dict[str, Any] | None:
    """Unwrap a NiceGUI ui.table custom event payload (dict or single-item list)."""
    if isinstance(args, dict):
        return args
    if isinstance(args, (list, tuple)) and args and isinstance(args[0], dict):
        return args[0]
    return None


def format_page_range(offset: int, count: int, total: int, noun: str) -> str:
    """Format a compact pagination summary string."""
    if total <= 0:
        return f"0 {noun}"
    if count <= 0:
        return f"0 of {total:,} {noun}"
    start = offset + 1
    end = offset + count
    return f"Showing {start:,}–{end:,} of {total:,} {noun}"


def assets_to_table_dicts(rows: Sequence[AssetStatusRow]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.has_no_data:
            audit_flag = "no_data"
        elif r.is_inactive_complete:
            audit_flag = "inactive_complete"
        elif r.last_audited_at:
            audit_flag = "audited"
        else:
            audit_flag = "pending"
        span = f"{r.first_ym} → {r.last_ym}" if r.first_ym and r.last_ym else "—"
        out.append(
            {
                "symbol": r.symbol,
                "name": r.name or "—",
                "exchange": r.exchange,
                "asset_status": r.asset_status,
                "audit_flag": audit_flag,
                "last_audited_at": r.last_audited_at or "—",
                "raw_audited_months": r.raw_audited_months,
                "raw_total_months": r.raw_total_months,
                "raw_progress": f"{r.raw_audited_months:,} / {r.raw_total_months:,}",
                "catalog_up_to_date_months": r.catalog_up_to_date_months,
                "catalog_stale_months": r.catalog_stale_months,
                "catalog_failed_months": r.catalog_failed_months + r.catalog_missing_raw_months,
                "catalog_progress": (
                    f"{r.catalog_up_to_date_months:,} / "
                    f"{r.catalog_stale_months:,} / "
                    f"{r.catalog_failed_months + r.catalog_missing_raw_months:,}"
                ),
                "span": span,
            }
        )
    return out


def raw_files_to_table_dicts(
    rows: Sequence[RawFileStatusRow],
    disk_map: dict[str, DiskCheckStatus] | None = None,
) -> list[dict[str, Any]]:
    dm = disk_map or {}
    return [
        {
            "row_key": f"{r.symbol}:{r.year:04d}-{r.month:02d}",
            "symbol": r.symbol,
            "ym_label": r.ym_label,
            "audit_status": r.audit_status,
            "audited_at": r.audited_at or "—",
            "checked_at": r.checked_at or "—",
            "transform_status": r.transform_status,
            "transformed_at": r.transformed_at or "—",
            "disk_status": dm.get(r.file_path, r.disk_status),
            "file_path": r.file_path,
        }
        for r in rows
    ]


def catalog_files_to_table_dicts(
    rows: Sequence[CatalogFileStatusRow],
    disk_map: dict[str, DiskCheckStatus] | None = None,
) -> list[dict[str, Any]]:
    dm = disk_map or {}
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.timestamps_match is True:
            ts_label = "match"
        elif r.timestamps_match is False:
            ts_label = "mismatch"
        else:
            ts_label = "—"
        if r.status == "replaced" and not r.error_message:
            raw_issue = ""
            historical_mismatch = r.mismatch_reason or ""
        else:
            raw_issue = r.error_message or r.mismatch_reason or ""
            historical_mismatch = (
                r.mismatch_reason or "" if r.status == "replaced" else ""
            )
        issue_summary = (raw_issue[:64] + "…") if len(raw_issue) > 64 else (raw_issue or "—")
        d_status = (
            dm.get(r.catalog_file_path, r.disk_status)
            if r.catalog_file_path
            else r.disk_status
        )
        out.append(
            {
                "row_key": f"{r.symbol}:{r.bar_type}:{r.year:04d}-{r.month:02d}",
                "symbol": r.symbol,
                "bar_type": r.bar_type,
                "ym_label": r.ym_label,
                "status": r.status,
                "sync_status": r.sync_status,
                "raw_bar_count": r.raw_bar_count if r.raw_bar_count is not None else "—",
                "catalog_bar_count": r.catalog_bar_count if r.catalog_bar_count is not None else "—",
                "bar_count_delta": r.bar_count_delta if r.bar_count_delta is not None else "—",
                "timestamps_label": ts_label,
                "transformed_at": r.transformed_at or "—",
                "disk_status": d_status,
                "issue_summary": issue_summary,
                "full_issue": raw_issue,
                "historical_mismatch": historical_mismatch,
                "source_file_path": r.source_file_path,
                "catalog_file_path": r.catalog_file_path or "",
            }
        )
    return out
