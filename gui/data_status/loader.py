"""Read-only Postgres loader, status derivation, offline fallback, and disk checks for /data."""

from __future__ import annotations

import datetime
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psycopg
from loguru import logger
from psycopg import sql as psql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from gui.models import (
    AssetStatusRow,
    CatalogFileStatusRow,
    CatalogIndexStatus,
    DataStatusSnapshot,
    DataStatusSummary,
    DiskCheckStatus,
    RawAuditStatus,
    RawFileStatusRow,
    SymbolMonthMatrixCell,
    TransformSyncStatus,
)
from gui.settings import GuiPostgresSettings, GuiSettings

DEFAULT_PAGE_LIMIT = 200
DEFAULT_STATEMENT_TIMEOUT_MS = 10_000
OFFLINE_SCAN_BUDGET_S = 1.5

_VALID_CATALOG_STATUSES: frozenset[str] = frozenset(
    {
        "transformed",
        "audited_match",
        "replaced",
        "failed",
        "skipped_empty",
        "missing_raw",
    }
)
_VERIFIED_CATALOG_STATUSES: frozenset[str] = frozenset(
    {"transformed", "audited_match", "replaced"}
)


def _fmt_dt(val: object) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        return val.strftime("%Y-%m-%d %H:%M")
    if isinstance(val, datetime.date):
        return val.isoformat()
    text = str(val).strip()
    return text or None


def _as_dt(val: object) -> datetime.datetime | None:
    if isinstance(val, datetime.datetime):
        if val.tzinfo is not None and val.tzinfo.utcoffset(val) is not None:
            return val.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return val
    return None


def _as_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    try:
        return int(str(val))
    except ValueError:
        return default


def _as_optional_int(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    try:
        return int(str(val))
    except ValueError:
        return None


def _as_catalog_status(val: object) -> CatalogIndexStatus | None:
    if not isinstance(val, str):
        return None
    if val in _VALID_CATALOG_STATUSES:
        return val  # type: ignore[return-value]
    return None


def _ym_label(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _ym_int_to_label(ym_int: object) -> str | None:
    if ym_int is None:
        return None
    val = _as_int(ym_int, 0)
    if val <= 0:
        return None
    yr, mo = divmod(val, 100)
    if 1900 <= yr <= 2200 and 1 <= mo <= 12:
        return _ym_label(yr, mo)
    return None


def derive_raw_audit_status(is_checked: bool, is_audited: bool) -> RawAuditStatus:
    """Classify a raw bar_index record into an audit badge status."""
    if is_audited:
        return "audited"
    if is_checked:
        return "checked_only"
    return "unknown"


def derive_transform_sync_status(
    *,
    is_audited: bool,
    raw_audited_at: datetime.datetime | None,
    catalog_status: CatalogIndexStatus | None,
    source_audited_at: datetime.datetime | None,
) -> TransformSyncStatus:
    """Derive raw-to-catalog synchronization status for a single symbol-month."""
    if catalog_status is None:
        return "not_transformed" if is_audited else "pending_audit"
    if catalog_status == "failed":
        return "failed"
    if catalog_status == "missing_raw":
        return "missing_raw"
    if catalog_status == "skipped_empty":
        return "skipped_empty"
    if catalog_status in _VERIFIED_CATALOG_STATUSES:
        if (
            is_audited
            and raw_audited_at is not None
            and (source_audited_at is None or source_audited_at < raw_audited_at)
        ):
            return "stale"
        return "up_to_date"
    return "pending_audit"


def _row_to_raw_file_dto(
    br: Mapping[str, object],
    *,
    timeframe: str,
    disk_map: Mapping[str, DiskCheckStatus] | None = None,
) -> RawFileStatusRow:
    sym = str(br.get("symbol") or "")
    yr = _as_int(br.get("year"))
    mo = _as_int(br.get("month"))
    ym = _ym_label(yr, mo)
    is_checked = bool(br.get("is_checked"))
    is_audited = bool(br.get("is_audited"))
    raw_audited_dt = _as_dt(br.get("audited_at"))
    audit_st = derive_raw_audit_status(is_checked, is_audited)
    cat_status = _as_catalog_status(br.get("catalog_status"))
    src_audited_dt = _as_dt(br.get("source_audited_at"))
    tx_status = derive_transform_sync_status(
        is_audited=is_audited,
        raw_audited_at=raw_audited_dt,
        catalog_status=cat_status,
        source_audited_at=src_audited_dt,
    )
    file_path = str(br.get("file_path") or "")
    return RawFileStatusRow(
        symbol=sym,
        timeframe=str(br.get("timeframe") or timeframe),
        year=yr,
        month=mo,
        ym_label=ym,
        file_path=file_path,
        is_checked=is_checked,
        checked_at=_fmt_dt(br.get("checked_at")),
        is_audited=is_audited,
        audited_at=_fmt_dt(raw_audited_dt),
        audit_status=audit_st,
        transform_status=tx_status,
        catalog_status=cat_status,
        source_audited_at=_fmt_dt(src_audited_dt),
        transformed_at=_fmt_dt(br.get("transformed_at")),
        disk_status=(disk_map or {}).get(file_path, "unchecked"),
    )


def _row_to_catalog_file_dto(
    nr: Mapping[str, object],
    *,
    timeframe: str,
    disk_map: Mapping[str, DiskCheckStatus] | None = None,
) -> CatalogFileStatusRow | None:
    cat_status = _as_catalog_status(nr.get("status"))
    if cat_status is None:
        return None
    sym = str(nr.get("symbol") or "")
    yr = _as_int(nr.get("year"))
    mo = _as_int(nr.get("month"))
    ym = _ym_label(yr, mo)
    is_audited = bool(nr.get("raw_is_audited"))
    raw_audited_dt = _as_dt(nr.get("raw_audited_at"))
    src_audited_dt = _as_dt(nr.get("source_audited_at"))
    sync_status = derive_transform_sync_status(
        is_audited=is_audited,
        raw_audited_at=raw_audited_dt,
        catalog_status=cat_status,
        source_audited_at=src_audited_dt,
    )
    raw_cnt = _as_optional_int(nr.get("raw_bar_count"))
    cat_cnt = _as_optional_int(nr.get("catalog_bar_count"))
    cnt_delta = (
        (cat_cnt - raw_cnt) if (raw_cnt is not None and cat_cnt is not None) else None
    )
    raw_first = _fmt_dt(nr.get("raw_first_bar_at"))
    raw_last = _fmt_dt(nr.get("raw_last_bar_at"))
    cat_first = _fmt_dt(nr.get("catalog_first_bar_at"))
    cat_last = _fmt_dt(nr.get("catalog_last_bar_at"))
    ts_match: bool | None = None
    if (
        raw_first is not None
        and raw_last is not None
        and cat_first is not None
        and cat_last is not None
    ):
        ts_match = (raw_first == cat_first) and (raw_last == cat_last)
    cat_path = (
        str(nr["catalog_file_path"])
        if nr.get("catalog_file_path") is not None
        else None
    )
    return CatalogFileStatusRow(
        symbol=sym,
        timeframe=str(nr.get("timeframe") or timeframe),
        venue=str(nr.get("venue") or ""),
        bar_type=str(nr.get("bar_type") or ""),
        year=yr,
        month=mo,
        ym_label=ym,
        status=cat_status,
        sync_status=sync_status,
        source_file_path=str(nr.get("source_file_path") or ""),
        source_audited_at=_fmt_dt(src_audited_dt),
        raw_audited_at=_fmt_dt(raw_audited_dt),
        catalog_file_path=cat_path,
        raw_bar_count=raw_cnt,
        catalog_bar_count=cat_cnt,
        bar_count_delta=cnt_delta,
        raw_first_bar_at=raw_first,
        raw_last_bar_at=raw_last,
        catalog_first_bar_at=cat_first,
        catalog_last_bar_at=cat_last,
        timestamps_match=ts_match,
        mismatch_reason=(
            str(nr["mismatch_reason"])
            if nr.get("mismatch_reason") is not None
            else None
        ),
        error_message=(
            str(nr["error_message"]) if nr.get("error_message") is not None else None
        ),
        audited_at=_fmt_dt(nr.get("audited_at")),
        transformed_at=_fmt_dt(nr.get("transformed_at")),
        updated_at=_fmt_dt(nr.get("updated_at")),
        disk_status=(
            (disk_map or {}).get(cat_path, "unchecked") if cat_path else "unchecked"
        ),
    )


def build_snapshot_from_records(
    *,
    timeframe: str,
    asset_rows: Sequence[Mapping[str, object]],
    audit_state_rows: Sequence[Mapping[str, object]],
    bar_index_rows: Sequence[Mapping[str, object]],
    nautilus_rows: Sequence[Mapping[str, object]],
    available_timeframes: Sequence[str] = (),
    disk_raw_map: Mapping[str, DiskCheckStatus] | None = None,
    disk_catalog_map: Mapping[str, DiskCheckStatus] | None = None,
) -> DataStatusSnapshot:
    """Build a DataStatusSnapshot from in-memory record sequences (used by unit tests)."""
    raw_disk = disk_raw_map or {}
    cat_disk = disk_catalog_map or {}

    state_by_sym: dict[str, Mapping[str, object]] = {
        str(r["symbol"]): r for r in audit_state_rows if r.get("symbol") is not None
    }

    raw_by_sym_ym: dict[tuple[str, int, int], Mapping[str, object]] = {}
    for r in bar_index_rows:
        sym = str(r.get("symbol") or "")
        yr = _as_int(r.get("year"))
        mo = _as_int(r.get("month"))
        if sym and 1900 <= yr <= 2200 and 1 <= mo <= 12:
            raw_by_sym_ym[(sym, yr, mo)] = r

    cat_by_sym_ym: dict[tuple[str, int, int], Mapping[str, object]] = {}
    for r in nautilus_rows:
        sym = str(r.get("symbol") or "")
        yr = _as_int(r.get("year"))
        mo = _as_int(r.get("month"))
        if sym and 1900 <= yr <= 2200 and 1 <= mo <= 12:
            cat_by_sym_ym[(sym, yr, mo)] = r

    years_seen: set[int] = set()
    raw_file_dtos: list[RawFileStatusRow] = []
    catalog_file_dtos: list[CatalogFileStatusRow] = []

    raw_total_by_sym: dict[str, int] = {}
    raw_audited_by_sym: dict[str, int] = {}
    raw_checked_only_by_sym: dict[str, int] = {}
    cat_ok_by_sym: dict[str, int] = {}
    cat_stale_by_sym: dict[str, int] = {}
    cat_not_tx_by_sym: dict[str, int] = {}
    cat_failed_by_sym: dict[str, int] = {}
    cat_missing_by_sym: dict[str, int] = {}
    yms_by_sym: dict[str, list[str]] = {}

    for (sym, yr, mo), br in sorted(raw_by_sym_ym.items()):
        years_seen.add(yr)
        ym = _ym_label(yr, mo)
        nr = cat_by_sym_ym.get((sym, yr, mo))
        merged = dict(br)
        if nr is not None:
            merged["catalog_status"] = nr.get("status")
            merged["source_audited_at"] = nr.get("source_audited_at")
            merged["transformed_at"] = nr.get("transformed_at")
        dto = _row_to_raw_file_dto(merged, timeframe=timeframe, disk_map=raw_disk)
        raw_file_dtos.append(dto)

        raw_total_by_sym[sym] = raw_total_by_sym.get(sym, 0) + 1
        yms_by_sym.setdefault(sym, []).append(ym)
        if dto.audit_status == "audited":
            raw_audited_by_sym[sym] = raw_audited_by_sym.get(sym, 0) + 1
        elif dto.audit_status == "checked_only":
            raw_checked_only_by_sym[sym] = raw_checked_only_by_sym.get(sym, 0) + 1

        if dto.transform_status == "up_to_date":
            cat_ok_by_sym[sym] = cat_ok_by_sym.get(sym, 0) + 1
        elif dto.transform_status == "stale":
            cat_stale_by_sym[sym] = cat_stale_by_sym.get(sym, 0) + 1
        elif dto.transform_status == "not_transformed":
            cat_not_tx_by_sym[sym] = cat_not_tx_by_sym.get(sym, 0) + 1
        elif dto.transform_status == "failed":
            cat_failed_by_sym[sym] = cat_failed_by_sym.get(sym, 0) + 1
        elif dto.transform_status == "missing_raw":
            cat_missing_by_sym[sym] = cat_missing_by_sym.get(sym, 0) + 1

    for (sym, yr, mo), nr in sorted(cat_by_sym_ym.items()):
        years_seen.add(yr)
        ym = _ym_label(yr, mo)
        br = raw_by_sym_ym.get((sym, yr, mo))
        merged = dict(nr)
        if br is not None:
            merged["raw_is_audited"] = br.get("is_audited")
            merged["raw_audited_at"] = br.get("audited_at")
        c_dto = _row_to_catalog_file_dto(merged, timeframe=timeframe, disk_map=cat_disk)
        if c_dto is None:
            continue
        catalog_file_dtos.append(c_dto)

        if br is None:
            yms_by_sym.setdefault(sym, []).append(ym)
            if c_dto.sync_status == "up_to_date":
                cat_ok_by_sym[sym] = cat_ok_by_sym.get(sym, 0) + 1
            elif c_dto.sync_status == "failed":
                cat_failed_by_sym[sym] = cat_failed_by_sym.get(sym, 0) + 1
            elif c_dto.sync_status == "missing_raw":
                cat_missing_by_sym[sym] = cat_missing_by_sym.get(sym, 0) + 1

    asset_by_sym: dict[str, Mapping[str, object]] = {}
    for ar in asset_rows:
        sym = str(ar.get("symbol") or "")
        if not sym:
            continue
        existing = asset_by_sym.get(sym)
        if existing is None or (
            str(existing.get("status") or "").lower() != "active"
            and str(ar.get("status") or "").lower() == "active"
        ):
            asset_by_sym[sym] = ar

    all_symbols = sorted(
        set(asset_by_sym.keys())
        | set(state_by_sym.keys())
        | set(raw_total_by_sym.keys())
        | {r.symbol for r in catalog_file_dtos}
    )

    exchanges_seen: set[str] = set()
    asset_dtos: list[AssetStatusRow] = []
    active_count = 0
    inactive_count = 0

    for sym in all_symbols:
        ar = asset_by_sym.get(sym)
        st = state_by_sym.get(sym)
        ex = str(ar.get("exchange") or "—") if ar is not None else "—"
        if ex != "—":
            exchanges_seen.add(ex)
        a_status = str(ar.get("status") or "unknown").lower() if ar is not None else "unknown"
        if a_status == "active":
            active_count += 1
        elif a_status == "inactive":
            inactive_count += 1
        sym_yms = sorted(set(yms_by_sym.get(sym, [])))
        asset_dtos.append(
            AssetStatusRow(
                asset_id=str(ar["id"]) if ar is not None and ar.get("id") is not None else None,
                symbol=sym,
                name=str(ar["name"]) if ar is not None and ar.get("name") is not None else None,
                exchange=ex,
                asset_class=str(ar.get("asset_class") or "—") if ar is not None else "—",
                asset_status=a_status,
                timeframe=timeframe,
                last_checked_at=_fmt_dt(st.get("last_checked_at")) if st is not None else None,
                last_audited_at=_fmt_dt(st.get("last_audited_at")) if st is not None else None,
                has_no_data=bool(st.get("has_no_data")) if st is not None else False,
                is_inactive_complete=bool(st.get("is_inactive_complete")) if st is not None else False,
                raw_total_months=raw_total_by_sym.get(sym, 0),
                raw_audited_months=raw_audited_by_sym.get(sym, 0),
                raw_checked_only_months=raw_checked_only_by_sym.get(sym, 0),
                catalog_up_to_date_months=cat_ok_by_sym.get(sym, 0),
                catalog_stale_months=cat_stale_by_sym.get(sym, 0),
                catalog_not_transformed_months=cat_not_tx_by_sym.get(sym, 0),
                catalog_failed_months=cat_failed_by_sym.get(sym, 0),
                catalog_missing_raw_months=cat_missing_by_sym.get(sym, 0),
                first_ym=sym_yms[0] if sym_yms else None,
                last_ym=sym_yms[-1] if sym_yms else None,
            )
        )

    raw_audited_total = sum(1 for r in raw_file_dtos if r.audit_status == "audited")
    raw_checked_only_total = sum(1 for r in raw_file_dtos if r.audit_status == "checked_only")
    pending_tx_total = sum(1 for r in raw_file_dtos if r.transform_status == "not_transformed")
    stale_tx_total = sum(1 for r in raw_file_dtos if r.transform_status == "stale")
    verified_cat_total = sum(1 for r in catalog_file_dtos if r.sync_status == "up_to_date")
    error_cat_total = sum(1 for r in catalog_file_dtos if r.status in ("failed", "missing_raw"))

    tfs = sorted({timeframe, *available_timeframes})
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return DataStatusSnapshot(
        source="postgres_live",
        timeframe=timeframe,
        available_timeframes=tfs,
        available_exchanges=sorted(exchanges_seen),
        available_years=sorted(years_seen, reverse=True),
        summary=DataStatusSummary(
            total_assets=len(asset_dtos),
            active_assets=active_count,
            inactive_assets=inactive_count,
            raw_total_files=len(raw_file_dtos),
            raw_audited_files=raw_audited_total,
            raw_checked_only_files=raw_checked_only_total,
            catalog_total_files=len(catalog_file_dtos),
            catalog_verified_files=verified_cat_total,
            pending_transform_files=pending_tx_total,
            stale_transform_files=stale_tx_total,
            error_files=error_cat_total,
        ),
        assets=asset_dtos,
        raw_files=raw_file_dtos,
        catalog_files=catalog_file_dtos,
        status_message=(
            f"Loaded {len(asset_dtos):,} assets, {len(raw_file_dtos):,} raw files, "
            f"{len(catalog_file_dtos):,} catalog records ({timeframe})"
        ),
        loaded_at=now_str,
    )


def build_symbol_month_matrix(
    symbol: str,
    timeframe: str,
    raw_files: Sequence[RawFileStatusRow],
    catalog_files: Sequence[CatalogFileStatusRow],
) -> list[SymbolMonthMatrixCell]:
    """Build per-month combined Raw vs. Catalog status cells for one symbol."""
    raw_by_ym = {(r.year, r.month): r for r in raw_files if r.symbol == symbol}
    cat_by_ym = {(c.year, c.month): c for c in catalog_files if c.symbol == symbol}
    all_yms = sorted(set(raw_by_ym.keys()) | set(cat_by_ym.keys()), reverse=True)
    cells: list[SymbolMonthMatrixCell] = []
    for yr, mo in all_yms:
        r = raw_by_ym.get((yr, mo))
        c = cat_by_ym.get((yr, mo))
        raw_audit: RawAuditStatus = r.audit_status if r is not None else "unknown"
        tx_status: TransformSyncStatus = (
            r.transform_status
            if r is not None
            else (c.sync_status if c is not None else "pending_audit")
        )
        cells.append(
            SymbolMonthMatrixCell(
                symbol=symbol,
                timeframe=timeframe,
                year=yr,
                month=mo,
                ym_label=_ym_label(yr, mo),
                raw_audit_status=raw_audit,
                transform_status=tx_status,
                raw_file_path=(
                    r.file_path
                    if r is not None
                    else (c.source_file_path if c is not None else None)
                ),
                catalog_file_path=c.catalog_file_path if c is not None else None,
                raw_disk_status=r.disk_status if r is not None else "unchecked",
                catalog_disk_status=c.disk_status if c is not None else "unchecked",
                error_message=c.error_message if c is not None else None,
                mismatch_reason=(
                    c.mismatch_reason
                    if c is not None and c.status != "replaced"
                    else None
                ),
            )
        )
    return cells


def verify_paths_on_disk(paths: Sequence[str]) -> dict[str, DiskCheckStatus]:
    """Check physical file existence on disk (used strictly on-demand)."""
    result: dict[str, DiskCheckStatus] = {}
    for p in paths:
        if not p or p in result:
            continue
        try:
            parts = [part.strip() for part in p.split(";") if part.strip()]
            exists = bool(parts) and all(Path(part).is_file() for part in parts)
            result[p] = "present" if exists else "missing"
        except OSError:
            result[p] = "missing"
    return result


def verify_symbol_disk_status(
    raw_files: Sequence[RawFileStatusRow],
    catalog_files: Sequence[CatalogFileStatusRow],
) -> tuple[dict[tuple[int, int], DiskCheckStatus], dict[tuple[int, int], DiskCheckStatus]]:
    """Verify disk existence for a single symbol's raw and catalog monthly files."""
    raw_paths = [r.file_path for r in raw_files if r.file_path]
    cat_paths = [c.catalog_file_path for c in catalog_files if c.catalog_file_path]
    checked = verify_paths_on_disk([*raw_paths, *cat_paths])
    raw_map: dict[tuple[int, int], DiskCheckStatus] = {
        (r.year, r.month): checked.get(r.file_path, "missing") for r in raw_files
    }
    cat_map: dict[tuple[int, int], DiskCheckStatus] = {
        (c.year, c.month): (
            checked.get(c.catalog_file_path, "missing")
            if c.catalog_file_path
            else "missing"
        )
        for c in catalog_files
    }
    return raw_map, cat_map


def build_offline_disk_snapshot(
    raw_data_dir: Path | None,
    catalog_path: Path,
    *,
    timeframe: str = "1Min",
    reason: str = "Postgres unavailable",
    scan_budget_s: float = OFFLINE_SCAN_BUDGET_S,
) -> DataStatusSnapshot:
    """Fast, time-bounded offline fallback summarizing what is observable on disk."""
    deadline = time.monotonic() + max(0.05, scan_budget_s)
    truncated = False

    raw_symbol_dirs = 0
    if raw_data_dir is not None and raw_data_dir.is_dir():
        try:
            with os.scandir(raw_data_dir) as it:
                for entry in it:
                    if time.monotonic() > deadline:
                        truncated = True
                        break
                    if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False):
                        raw_symbol_dirs += 1
        except OSError as exc:
            logger.warning("Offline raw dir scan failed for {}: {}", raw_data_dir, exc)

    cat_bar_types = 0
    cat_parquet_files = 0
    bar_root = catalog_path / "data" / "bar"
    if bar_root.is_dir():
        try:
            with os.scandir(bar_root) as it:
                bt_dirs: list[os.DirEntry[str]] = []
                for entry in it:
                    if time.monotonic() > deadline:
                        truncated = True
                        break
                    if entry.is_dir(follow_symlinks=False):
                        cat_bar_types += 1
                        bt_dirs.append(entry)
                for bt_entry in bt_dirs:
                    if time.monotonic() > deadline:
                        truncated = True
                        break
                    try:
                        with os.scandir(bt_entry.path) as sub_it:
                            for f in sub_it:
                                if f.name.endswith(".parquet") and f.is_file(follow_symlinks=False):
                                    cat_parquet_files += 1
                    except OSError:
                        continue
        except OSError as exc:
            logger.warning("Offline catalog scan failed for {}: {}", bar_root, exc)

    suffix = " (partial scan — time budget reached)" if truncated else ""
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return DataStatusSnapshot(
        source="offline_disk",
        timeframe=timeframe,
        available_timeframes=[timeframe],
        summary=DataStatusSummary(
            disk_raw_symbol_dirs=raw_symbol_dirs,
            disk_catalog_bar_types=cat_bar_types,
            disk_catalog_parquet_files=cat_parquet_files,
        ),
        status_message=(
            f"DB offline ({reason}) — disk inventory: "
            f"{raw_symbol_dirs:,} raw symbol dirs, {cat_bar_types:,} catalog bar types "
            f"({cat_parquet_files:,} parquet files){suffix}"
        ),
        loaded_at=now_str,
        offline_reason=reason,
    )


ConnectFn = Callable[..., Any]


def _default_connect(pg: GuiPostgresSettings) -> Any:
    conninfo = make_conninfo(
        host=pg.host,
        port=pg.port,
        dbname=pg.database,
        user=pg.username,
        password=pg.password,
        connect_timeout=pg.connect_timeout_s,
    )
    return psycopg.connect(
        conninfo,
        options=(
            "-c default_transaction_read_only=on "
            f"-c statement_timeout={DEFAULT_STATEMENT_TIMEOUT_MS}"
        ),
        row_factory=dict_row,  # pyright: ignore[reportArgumentType]
    )


def _asset_filter_clauses(
    *,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
) -> tuple[list[psql.Composable], list[object]]:
    clauses: list[psql.Composable] = []
    params: list[object] = []
    if exchanges:
        clauses.append(psql.SQL("UPPER(a.exchange) = ANY(%s)"))
        params.append([e.upper() for e in exchanges])
    if asset_status:
        clauses.append(psql.SQL("LOWER(a.status) = %s"))
        params.append(asset_status.lower())
    needle = symbol_query.strip()
    if needle:
        pattern = f"%{needle}%"
        clauses.append(psql.SQL("(a.symbol ILIKE %s OR COALESCE(a.name, '') ILIKE %s)"))
        params.extend([pattern, pattern])
    return clauses, params


def _fetch_assets_page_conn(
    conn: Any,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
) -> tuple[list[AssetStatusRow], int]:
    """Two-stage SQL rollup: filters/paginates assets first, then joins catalog only for the page."""
    clauses, filter_params = _asset_filter_clauses(
        exchanges=exchanges, asset_status=asset_status, symbol_query=symbol_query
    )
    where_sql = (
        psql.SQL("WHERE ") + psql.SQL(" AND ").join(clauses)
        if clauses
        else psql.SQL("")
    )

    count_query = psql.SQL(
        """
        WITH dedup_assets AS (
            SELECT DISTINCT ON (symbol) symbol, name, exchange, status
            FROM market_data.assets
            ORDER BY symbol, (LOWER(status) = 'active') DESC
        )
        SELECT COUNT(*)::int AS cnt
        FROM dedup_assets a
        {where_clause}
        """
    ).format(where_clause=where_sql)
    cnt_row = conn.execute(count_query, filter_params).fetchone()
    total = _as_int(cnt_row["cnt"]) if cnt_row else 0

    data_query = psql.SQL(
        """
        WITH dedup_assets AS (
            SELECT DISTINCT ON (symbol) id, symbol, name, exchange, asset_class, status
            FROM market_data.assets
            ORDER BY symbol, (LOWER(status) = 'active') DESC
        ),
        raw_agg AS (
            SELECT
                symbol,
                COUNT(*)::int AS raw_total,
                COUNT(*) FILTER (WHERE is_audited)::int AS raw_audited,
                COUNT(*) FILTER (WHERE is_checked AND NOT is_audited)::int AS raw_checked_only,
                MIN(year * 100 + month)::int AS min_ym,
                MAX(year * 100 + month)::int AS max_ym
            FROM market_data.bar_index
            WHERE timeframe = %s
            GROUP BY symbol
        ),
        page_syms AS (
            SELECT
                a.id, a.symbol, a.name, a.exchange, a.asset_class, a.status,
                st.last_checked_at, st.last_audited_at,
                COALESCE(st.has_no_data, FALSE) AS has_no_data,
                COALESCE(st.is_inactive_complete, FALSE) AS is_inactive_complete,
                COALESCE(r.raw_total, 0) AS raw_total,
                COALESCE(r.raw_audited, 0) AS raw_audited,
                COALESCE(r.raw_checked_only, 0) AS raw_checked_only,
                r.min_ym, r.max_ym
            FROM dedup_assets a
            LEFT JOIN market_data.symbol_audit_state st
              ON st.symbol = a.symbol AND st.timeframe = %s
            LEFT JOIN raw_agg r ON r.symbol = a.symbol
            {where_clause}
            ORDER BY COALESCE(r.raw_audited, 0) DESC, a.symbol ASC
            LIMIT %s OFFSET %s
        ),
        cat_agg AS (
            SELECT
                n.symbol,
                COUNT(*) FILTER (
                    WHERE n.status IN ('transformed', 'audited_match', 'replaced')
                      AND NOT (
                          COALESCE(b.is_audited, FALSE)
                          AND b.audited_at IS NOT NULL
                          AND (n.source_audited_at IS NULL OR n.source_audited_at < b.audited_at)
                      )
                )::int AS cat_ok,
                COUNT(*) FILTER (
                    WHERE n.status IN ('transformed', 'audited_match', 'replaced')
                      AND COALESCE(b.is_audited, FALSE)
                      AND b.audited_at IS NOT NULL
                      AND (n.source_audited_at IS NULL OR n.source_audited_at < b.audited_at)
                )::int AS cat_stale,
                COUNT(*) FILTER (WHERE n.status = 'failed')::int AS cat_failed,
                COUNT(*) FILTER (WHERE n.status = 'missing_raw')::int AS cat_missing
            FROM market_data.nautilus_bar_index n
            LEFT JOIN market_data.bar_index b
              ON b.symbol = n.symbol AND b.timeframe = n.timeframe
             AND b.year = n.year AND b.month = n.month
            WHERE n.timeframe = %s
              AND n.symbol IN (SELECT symbol FROM page_syms)
            GROUP BY n.symbol
        )
        SELECT
            p.*,
            COALESCE(c.cat_ok, 0) AS cat_ok,
            COALESCE(c.cat_stale, 0) AS cat_stale,
            COALESCE(c.cat_failed, 0) AS cat_failed,
            COALESCE(c.cat_missing, 0) AS cat_missing,
            GREATEST(
                0,
                p.raw_audited
                - COALESCE(c.cat_ok, 0)
                - COALESCE(c.cat_stale, 0)
                - COALESCE(c.cat_failed, 0)
                - COALESCE(c.cat_missing, 0)
            )::int AS cat_not_tx
        FROM page_syms p
        LEFT JOIN cat_agg c ON c.symbol = p.symbol
        ORDER BY p.raw_audited DESC, p.symbol ASC
        """
    ).format(where_clause=where_sql)

    params: list[object] = [
        timeframe,
        timeframe,
        *filter_params,
        max(1, limit),
        max(0, offset),
        timeframe,
    ]
    rows = conn.execute(data_query, params).fetchall()
    dtos = [
        AssetStatusRow(
            asset_id=str(r["id"]) if r.get("id") is not None else None,
            symbol=str(r["symbol"]),
            name=str(r["name"]) if r.get("name") is not None else None,
            exchange=str(r.get("exchange") or "—"),
            asset_class=str(r.get("asset_class") or "—"),
            asset_status=str(r.get("status") or "unknown").lower(),
            timeframe=timeframe,
            last_checked_at=_fmt_dt(r.get("last_checked_at")),
            last_audited_at=_fmt_dt(r.get("last_audited_at")),
            has_no_data=bool(r.get("has_no_data")),
            is_inactive_complete=bool(r.get("is_inactive_complete")),
            raw_total_months=_as_int(r.get("raw_total")),
            raw_audited_months=_as_int(r.get("raw_audited")),
            raw_checked_only_months=_as_int(r.get("raw_checked_only")),
            catalog_up_to_date_months=_as_int(r.get("cat_ok")),
            catalog_stale_months=_as_int(r.get("cat_stale")),
            catalog_not_transformed_months=_as_int(r.get("cat_not_tx")),
            catalog_failed_months=_as_int(r.get("cat_failed")),
            catalog_missing_raw_months=_as_int(r.get("cat_missing")),
            first_ym=_ym_int_to_label(r.get("min_ym")),
            last_ym=_ym_int_to_label(r.get("max_ym")),
        )
        for r in rows
    ]
    return dtos, total


def _fetch_raw_files_page_conn(
    conn: Any,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    audit_status: str | None = None,
    transform_status: str | None = None,
    year: int | None = None,
    month: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
) -> tuple[list[RawFileStatusRow], int]:
    clauses: list[psql.Composable] = [psql.SQL("b.timeframe = %s")]
    params: list[object] = [timeframe]

    need_asset_join = bool(exchanges or asset_status)
    if exchanges:
        clauses.append(psql.SQL("UPPER(a.exchange) = ANY(%s)"))
        params.append([e.upper() for e in exchanges])
    if asset_status:
        clauses.append(psql.SQL("LOWER(a.status) = %s"))
        params.append(asset_status.lower())
    if symbol_query.strip():
        clauses.append(psql.SQL("b.symbol ILIKE %s"))
        params.append(f"%{symbol_query.strip()}%")
    if audit_status == "audited":
        clauses.append(psql.SQL("b.is_audited = TRUE"))
    elif audit_status == "checked_only":
        clauses.append(psql.SQL("b.is_checked = TRUE AND b.is_audited = FALSE"))
    elif audit_status == "unknown":
        clauses.append(psql.SQL("b.is_checked = FALSE AND b.is_audited = FALSE"))

    if transform_status == "up_to_date":
        clauses.append(
            psql.SQL(
                "n.status IN ('transformed', 'audited_match', 'replaced') "
                "AND (NOT b.is_audited OR b.audited_at IS NULL "
                "OR (n.source_audited_at IS NOT NULL AND n.source_audited_at >= b.audited_at))"
            )
        )
    elif transform_status == "stale":
        clauses.append(
            psql.SQL(
                "b.is_audited = TRUE AND n.status IN ('transformed', 'audited_match', 'replaced') "
                "AND (n.source_audited_at IS NULL OR n.source_audited_at < b.audited_at)"
            )
        )
    elif transform_status == "not_transformed":
        clauses.append(psql.SQL("b.is_audited = TRUE AND n.symbol IS NULL"))
    elif transform_status == "pending_audit":
        clauses.append(psql.SQL("b.is_audited = FALSE AND n.symbol IS NULL"))
    elif transform_status in ("failed", "missing_raw", "skipped_empty"):
        clauses.append(psql.SQL("n.status = %s"))
        params.append(transform_status)

    if year is not None:
        clauses.append(psql.SQL("b.year = %s"))
        params.append(year)
    if month is not None:
        clauses.append(psql.SQL("b.month = %s"))
        params.append(month)

    asset_join_sql = (
        psql.SQL(
            """
            JOIN (
                SELECT DISTINCT ON (symbol) symbol, exchange, status
                FROM market_data.assets
                ORDER BY symbol, (LOWER(status) = 'active') DESC
            ) a ON a.symbol = b.symbol
            """
        )
        if need_asset_join
        else psql.SQL("")
    )
    where_sql = psql.SQL("WHERE ") + psql.SQL(" AND ").join(clauses)

    count_query = psql.SQL(
        """
        SELECT COUNT(*)::int AS cnt
        FROM market_data.bar_index b
        LEFT JOIN market_data.nautilus_bar_index n
          ON n.symbol = b.symbol AND n.timeframe = b.timeframe
         AND n.year = b.year AND n.month = b.month
        {asset_join}
        {where_clause}
        """
    ).format(asset_join=asset_join_sql, where_clause=where_sql)
    cnt_row = conn.execute(count_query, params).fetchone()
    total = _as_int(cnt_row["cnt"]) if cnt_row else 0

    data_query = psql.SQL(
        """
        SELECT b.symbol, b.timeframe, b.year, b.month, b.file_path,
               b.is_checked, b.checked_at, b.is_audited, b.audited_at,
               n.status AS catalog_status, n.source_audited_at, n.transformed_at
        FROM market_data.bar_index b
        LEFT JOIN market_data.nautilus_bar_index n
          ON n.symbol = b.symbol AND n.timeframe = b.timeframe
         AND n.year = b.year AND n.month = b.month
        {asset_join}
        {where_clause}
        ORDER BY b.year DESC, b.month DESC, b.symbol ASC
        LIMIT %s OFFSET %s
        """
    ).format(asset_join=asset_join_sql, where_clause=where_sql)
    rows = conn.execute(
        data_query, [*params, max(1, limit), max(0, offset)]
    ).fetchall()
    return [_row_to_raw_file_dto(r, timeframe=timeframe) for r in rows], total


def _fetch_catalog_files_page_conn(
    conn: Any,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    statuses: Sequence[str] = (),
    mismatch_only: bool = False,
    year: int | None = None,
    month: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
) -> tuple[list[CatalogFileStatusRow], int]:
    clauses: list[psql.Composable] = [psql.SQL("n.timeframe = %s")]
    params: list[object] = [timeframe]

    need_asset_join = bool(exchanges or asset_status)
    if exchanges:
        clauses.append(psql.SQL("UPPER(a.exchange) = ANY(%s)"))
        params.append([e.upper() for e in exchanges])
    if asset_status:
        clauses.append(psql.SQL("LOWER(a.status) = %s"))
        params.append(asset_status.lower())
    if symbol_query.strip():
        clauses.append(psql.SQL("n.symbol ILIKE %s"))
        params.append(f"%{symbol_query.strip()}%")
    if statuses:
        clauses.append(psql.SQL("n.status = ANY(%s)"))
        params.append(list(statuses))
    if mismatch_only:
        clauses.append(
            psql.SQL(
                "((n.mismatch_reason IS NOT NULL AND n.status <> 'replaced') "
                "OR n.error_message IS NOT NULL "
                "OR n.status IN ('failed', 'missing_raw') "
                "OR (n.raw_bar_count IS NOT NULL AND n.catalog_bar_count IS NOT NULL "
                "AND n.raw_bar_count <> n.catalog_bar_count) "
                "OR n.raw_first_bar_at IS DISTINCT FROM n.catalog_first_bar_at "
                "OR n.raw_last_bar_at IS DISTINCT FROM n.catalog_last_bar_at)"
            )
        )
    if year is not None:
        clauses.append(psql.SQL("n.year = %s"))
        params.append(year)
    if month is not None:
        clauses.append(psql.SQL("n.month = %s"))
        params.append(month)

    asset_join_sql = (
        psql.SQL(
            """
            JOIN (
                SELECT DISTINCT ON (symbol) symbol, exchange, status
                FROM market_data.assets
                ORDER BY symbol, (LOWER(status) = 'active') DESC
            ) a ON a.symbol = n.symbol
            """
        )
        if need_asset_join
        else psql.SQL("")
    )
    where_sql = psql.SQL("WHERE ") + psql.SQL(" AND ").join(clauses)

    count_query = psql.SQL(
        """
        SELECT COUNT(*)::int AS cnt
        FROM market_data.nautilus_bar_index n
        LEFT JOIN market_data.bar_index b
          ON b.symbol = n.symbol AND b.timeframe = n.timeframe
         AND b.year = n.year AND b.month = n.month
        {asset_join}
        {where_clause}
        """
    ).format(asset_join=asset_join_sql, where_clause=where_sql)
    cnt_row = conn.execute(count_query, params).fetchone()
    total = _as_int(cnt_row["cnt"]) if cnt_row else 0

    data_query = psql.SQL(
        """
        SELECT n.symbol, n.timeframe, n.venue, n.bar_type, n.year, n.month, n.status,
               n.source_file_path, n.source_audited_at, n.catalog_file_path,
               n.raw_bar_count, n.raw_first_bar_at, n.raw_last_bar_at,
               n.catalog_bar_count, n.catalog_first_bar_at, n.catalog_last_bar_at,
               n.mismatch_reason, n.error_message, n.audited_at, n.transformed_at, n.updated_at,
               COALESCE(b.is_audited, FALSE) AS raw_is_audited,
               b.audited_at AS raw_audited_at
        FROM market_data.nautilus_bar_index n
        LEFT JOIN market_data.bar_index b
          ON b.symbol = n.symbol AND b.timeframe = n.timeframe
         AND b.year = n.year AND b.month = n.month
        {asset_join}
        {where_clause}
        ORDER BY n.year DESC, n.month DESC, n.symbol ASC
        LIMIT %s OFFSET %s
        """
    ).format(asset_join=asset_join_sql, where_clause=where_sql)
    rows = conn.execute(
        data_query, [*params, max(1, limit), max(0, offset)]
    ).fetchall()
    dtos: list[CatalogFileStatusRow] = []
    for r in rows:
        dto = _row_to_catalog_file_dto(r, timeframe=timeframe)
        if dto is not None:
            dtos.append(dto)
    return dtos, total


def load_data_status_snapshot(
    settings: GuiSettings,
    *,
    timeframe: str = "1Min",
    page_limit: int = DEFAULT_PAGE_LIMIT,
    connect_fn: ConnectFn | None = None,
) -> DataStatusSnapshot:
    """Load /data KPIs, filter metadata, and first page of assets/catalog via fast SQL."""
    pg = settings.postgres
    if pg is None:
        return build_offline_disk_snapshot(
            settings.raw_data_dir,
            settings.catalog_path,
            timeframe=timeframe,
            reason="Postgres config not found in env/config.toml",
        )

    connector = connect_fn or _default_connect
    try:
        with connector(pg) as conn:
            tf_rows = conn.execute(
                """
                SELECT DISTINCT timeframe FROM market_data.bar_index
                UNION
                SELECT DISTINCT timeframe FROM market_data.nautilus_bar_index
                ORDER BY timeframe
                """
            ).fetchall()
            available_tfs = [str(r["timeframe"]) for r in tf_rows if r.get("timeframe")]
            target_tf = timeframe
            if available_tfs and target_tf not in available_tfs:
                target_tf = available_tfs[0]

            summary_row = conn.execute(
                """
                WITH raw_stats AS (
                    SELECT
                        COUNT(*)::bigint AS raw_total,
                        COUNT(*) FILTER (WHERE b.is_audited)::bigint AS raw_audited,
                        COUNT(*) FILTER (WHERE b.is_checked AND NOT b.is_audited)::bigint AS raw_checked_only,
                        COUNT(*) FILTER (WHERE b.is_audited AND n.symbol IS NULL)::bigint AS pending_tx,
                        COUNT(*) FILTER (
                            WHERE b.is_audited
                              AND n.status IN ('transformed', 'audited_match', 'replaced')
                              AND (n.source_audited_at IS NULL OR n.source_audited_at < b.audited_at)
                        )::bigint AS stale_tx
                    FROM market_data.bar_index b
                    LEFT JOIN market_data.nautilus_bar_index n
                      ON n.symbol = b.symbol
                     AND n.timeframe = b.timeframe
                     AND n.year = b.year
                     AND n.month = b.month
                    WHERE b.timeframe = %s
                ),
                cat_stats AS (
                    SELECT
                        COUNT(*)::bigint AS cat_total,
                        COUNT(*) FILTER (
                            WHERE n.status IN ('transformed', 'audited_match', 'replaced')
                              AND NOT (
                                  COALESCE(b.is_audited, FALSE)
                                  AND b.audited_at IS NOT NULL
                                  AND (n.source_audited_at IS NULL OR n.source_audited_at < b.audited_at)
                              )
                        )::bigint AS cat_verified,
                        COUNT(*) FILTER (WHERE n.status IN ('failed', 'missing_raw'))::bigint AS error_files
                    FROM market_data.nautilus_bar_index n
                    LEFT JOIN market_data.bar_index b
                      ON b.symbol = n.symbol
                     AND b.timeframe = n.timeframe
                     AND b.year = n.year
                     AND b.month = n.month
                    WHERE n.timeframe = %s
                ),
                asset_stats AS (
                    SELECT
                        COUNT(*)::bigint AS total_assets,
                        COUNT(*) FILTER (WHERE LOWER(status) = 'active')::bigint AS active_assets,
                        COUNT(*) FILTER (WHERE LOWER(status) = 'inactive')::bigint AS inactive_assets
                    FROM (
                        SELECT DISTINCT ON (symbol) symbol, status
                        FROM market_data.assets
                        ORDER BY symbol, (LOWER(status) = 'active') DESC
                    ) a
                )
                SELECT * FROM raw_stats, cat_stats, asset_stats
                """,
                (target_tf, target_tf),
            ).fetchone()

            ex_rows = conn.execute(
                "SELECT DISTINCT exchange FROM market_data.assets WHERE exchange IS NOT NULL ORDER BY exchange"
            ).fetchall()
            yr_rows = conn.execute(
                "SELECT DISTINCT year FROM market_data.bar_index WHERE timeframe = %s ORDER BY year DESC",
                (target_tf,),
            ).fetchall()

            assets_page, _ = _fetch_assets_page_conn(
                conn, timeframe=target_tf, limit=page_limit, offset=0
            )
            catalog_page, _ = _fetch_catalog_files_page_conn(
                conn, timeframe=target_tf, limit=page_limit, offset=0
            )
    except (psycopg.Error, OSError, TimeoutError, ValueError) as exc:
        logger.warning("Data status Postgres load failed; using offline fallback: {}", exc)
        return build_offline_disk_snapshot(
            settings.raw_data_dir,
            settings.catalog_path,
            timeframe=timeframe,
            reason=f"{type(exc).__name__}: {exc}",
        )

    sr = summary_row or {}
    summary = DataStatusSummary(
        total_assets=_as_int(sr.get("total_assets")),
        active_assets=_as_int(sr.get("active_assets")),
        inactive_assets=_as_int(sr.get("inactive_assets")),
        raw_total_files=_as_int(sr.get("raw_total")),
        raw_audited_files=_as_int(sr.get("raw_audited")),
        raw_checked_only_files=_as_int(sr.get("raw_checked_only")),
        catalog_total_files=_as_int(sr.get("cat_total")),
        catalog_verified_files=_as_int(sr.get("cat_verified")),
        pending_transform_files=_as_int(sr.get("pending_tx")),
        stale_transform_files=_as_int(sr.get("stale_tx")),
        error_files=_as_int(sr.get("error_files")),
    )
    tfs = sorted({target_tf, *available_tfs})
    exchanges = sorted(str(r["exchange"]) for r in ex_rows if r.get("exchange"))
    years = sorted((_as_int(r["year"]) for r in yr_rows if r.get("year") is not None), reverse=True)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return DataStatusSnapshot(
        source="postgres_live",
        timeframe=target_tf,
        available_timeframes=tfs,
        available_exchanges=exchanges,
        available_years=years,
        summary=summary,
        assets=assets_page,
        raw_files=[],
        catalog_files=catalog_page,
        status_message=(
            f"Summary loaded: {summary.total_assets:,} assets, "
            f"{summary.raw_total_files:,} raw files, "
            f"{summary.catalog_total_files:,} catalog records ({target_tf})"
        ),
        loaded_at=now_str,
    )


def query_assets_page(
    settings: GuiSettings,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    connect_fn: ConnectFn | None = None,
) -> tuple[list[AssetStatusRow], int]:
    """Fetch one filtered page of Assets Overview rows directly via SQL."""
    pg = settings.postgres
    if pg is None:
        return [], 0
    connector = connect_fn or _default_connect
    with connector(pg) as conn:
        return _fetch_assets_page_conn(
            conn,
            timeframe=timeframe,
            exchanges=exchanges,
            asset_status=asset_status,
            symbol_query=symbol_query,
            limit=limit,
            offset=offset,
        )


def query_raw_files_page(
    settings: GuiSettings,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    audit_status: str | None = None,
    transform_status: str | None = None,
    year: int | None = None,
    month: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    connect_fn: ConnectFn | None = None,
) -> tuple[list[RawFileStatusRow], int]:
    """Fetch one filtered page of Raw Data Files directly via SQL."""
    pg = settings.postgres
    if pg is None:
        return [], 0
    connector = connect_fn or _default_connect
    with connector(pg) as conn:
        return _fetch_raw_files_page_conn(
            conn,
            timeframe=timeframe,
            exchanges=exchanges,
            asset_status=asset_status,
            symbol_query=symbol_query,
            audit_status=audit_status,
            transform_status=transform_status,
            year=year,
            month=month,
            limit=limit,
            offset=offset,
        )


def query_catalog_files_page(
    settings: GuiSettings,
    *,
    timeframe: str,
    exchanges: Sequence[str] = (),
    asset_status: str | None = None,
    symbol_query: str = "",
    statuses: Sequence[str] = (),
    mismatch_only: bool = False,
    year: int | None = None,
    month: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    connect_fn: ConnectFn | None = None,
) -> tuple[list[CatalogFileStatusRow], int]:
    """Fetch one filtered page of Transformed Catalog Files directly via SQL."""
    pg = settings.postgres
    if pg is None:
        return [], 0
    connector = connect_fn or _default_connect
    with connector(pg) as conn:
        return _fetch_catalog_files_page_conn(
            conn,
            timeframe=timeframe,
            exchanges=exchanges,
            asset_status=asset_status,
            symbol_query=symbol_query,
            statuses=statuses,
            mismatch_only=mismatch_only,
            year=year,
            month=month,
            limit=limit,
            offset=offset,
        )


def load_symbol_status_files(
    settings: GuiSettings,
    *,
    symbol: str,
    timeframe: str,
    connect_fn: ConnectFn | None = None,
) -> tuple[list[RawFileStatusRow], list[CatalogFileStatusRow]]:
    """Fetch all raw and catalog monthly status rows for a single symbol."""
    pg = settings.postgres
    if pg is None:
        return [], []
    connector = connect_fn or _default_connect
    with connector(pg) as conn:
        raw_rows = conn.execute(
            """
            SELECT b.symbol, b.timeframe, b.year, b.month, b.file_path,
                   b.is_checked, b.checked_at, b.is_audited, b.audited_at,
                   n.status AS catalog_status, n.source_audited_at, n.transformed_at
            FROM market_data.bar_index b
            LEFT JOIN market_data.nautilus_bar_index n
              ON n.symbol = b.symbol AND n.timeframe = b.timeframe
             AND n.year = b.year AND n.month = b.month
            WHERE b.symbol = %s AND b.timeframe = %s
            ORDER BY b.year DESC, b.month DESC
            """,
            (symbol, timeframe),
        ).fetchall()
        cat_rows = conn.execute(
            """
            SELECT n.symbol, n.timeframe, n.venue, n.bar_type, n.year, n.month, n.status,
                   n.source_file_path, n.source_audited_at, n.catalog_file_path,
                   n.raw_bar_count, n.raw_first_bar_at, n.raw_last_bar_at,
                   n.catalog_bar_count, n.catalog_first_bar_at, n.catalog_last_bar_at,
                   n.mismatch_reason, n.error_message, n.audited_at, n.transformed_at, n.updated_at,
                   COALESCE(b.is_audited, FALSE) AS raw_is_audited,
                   b.audited_at AS raw_audited_at
            FROM market_data.nautilus_bar_index n
            LEFT JOIN market_data.bar_index b
              ON b.symbol = n.symbol AND b.timeframe = n.timeframe
             AND b.year = n.year AND b.month = n.month
            WHERE n.symbol = %s AND n.timeframe = %s
            ORDER BY n.year DESC, n.month DESC
            """,
            (symbol, timeframe),
        ).fetchall()
    raw_dtos = [_row_to_raw_file_dto(r, timeframe=timeframe) for r in raw_rows]
    cat_dtos = [
        d
        for r in cat_rows
        if (d := _row_to_catalog_file_dto(r, timeframe=timeframe)) is not None
    ]
    return raw_dtos, cat_dtos
