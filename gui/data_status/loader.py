"""Read-only Postgres loader, status derivation, offline fallback, and disk checks for /data."""

from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psycopg
from loguru import logger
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
    """Build a complete DataStatusSnapshot from raw Postgres row dictionaries."""
    raw_disk = disk_raw_map or {}
    cat_disk = disk_catalog_map or {}

    # Index audit states by symbol
    state_by_sym: dict[str, Mapping[str, object]] = {
        str(r["symbol"]): r for r in audit_state_rows if r.get("symbol") is not None
    }

    # Index raw bar rows by (symbol, year, month)
    raw_by_sym_ym: dict[tuple[str, int, int], Mapping[str, object]] = {}
    for r in bar_index_rows:
        sym = str(r.get("symbol") or "")
        yr = _as_int(r.get("year"))
        mo = _as_int(r.get("month"))
        if sym and 1900 <= yr <= 2200 and 1 <= mo <= 12:
            raw_by_sym_ym[(sym, yr, mo)] = r

    # Index nautilus catalog rows by (symbol, year, month)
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

    # Per-symbol counters for Assets Overview rollup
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
        is_checked = bool(br.get("is_checked"))
        is_audited = bool(br.get("is_audited"))
        raw_audited_dt = _as_dt(br.get("audited_at"))
        audit_st = derive_raw_audit_status(is_checked, is_audited)

        nr = cat_by_sym_ym.get((sym, yr, mo))
        cat_status = _as_catalog_status(nr.get("status")) if nr is not None else None
        src_audited_dt = _as_dt(nr.get("source_audited_at")) if nr is not None else None
        tx_status = derive_transform_sync_status(
            is_audited=is_audited,
            raw_audited_at=raw_audited_dt,
            catalog_status=cat_status,
            source_audited_at=src_audited_dt,
        )
        file_path = str(br.get("file_path") or "")
        raw_file_dtos.append(
            RawFileStatusRow(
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
                transformed_at=_fmt_dt(nr.get("transformed_at")) if nr is not None else None,
                disk_status=raw_disk.get(file_path, "unchecked"),
            )
        )

        raw_total_by_sym[sym] = raw_total_by_sym.get(sym, 0) + 1
        yms_by_sym.setdefault(sym, []).append(ym)
        if audit_st == "audited":
            raw_audited_by_sym[sym] = raw_audited_by_sym.get(sym, 0) + 1
        elif audit_st == "checked_only":
            raw_checked_only_by_sym[sym] = raw_checked_only_by_sym.get(sym, 0) + 1

        if tx_status == "up_to_date":
            cat_ok_by_sym[sym] = cat_ok_by_sym.get(sym, 0) + 1
        elif tx_status == "stale":
            cat_stale_by_sym[sym] = cat_stale_by_sym.get(sym, 0) + 1
        elif tx_status == "not_transformed":
            cat_not_tx_by_sym[sym] = cat_not_tx_by_sym.get(sym, 0) + 1
        elif tx_status == "failed":
            cat_failed_by_sym[sym] = cat_failed_by_sym.get(sym, 0) + 1
        elif tx_status == "missing_raw":
            cat_missing_by_sym[sym] = cat_missing_by_sym.get(sym, 0) + 1

    for (sym, yr, mo), nr in sorted(cat_by_sym_ym.items()):
        years_seen.add(yr)
        ym = _ym_label(yr, mo)
        cat_status = _as_catalog_status(nr.get("status"))
        if cat_status is None:
            continue
        br = raw_by_sym_ym.get((sym, yr, mo))
        is_audited = bool(br.get("is_audited")) if br is not None else False
        raw_audited_dt = _as_dt(br.get("audited_at")) if br is not None else None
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
        if raw_first is not None and raw_last is not None and cat_first is not None and cat_last is not None:
            ts_match = (raw_first == cat_first) and (raw_last == cat_last)

        cat_path = str(nr["catalog_file_path"]) if nr.get("catalog_file_path") is not None else None
        catalog_file_dtos.append(
            CatalogFileStatusRow(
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
                mismatch_reason=str(nr["mismatch_reason"]) if nr.get("mismatch_reason") is not None else None,
                error_message=str(nr["error_message"]) if nr.get("error_message") is not None else None,
                audited_at=_fmt_dt(nr.get("audited_at")),
                transformed_at=_fmt_dt(nr.get("transformed_at")),
                updated_at=_fmt_dt(nr.get("updated_at")),
                disk_status=cat_disk.get(cat_path, "unchecked") if cat_path else "unchecked",
            )
        )

        # Count orphan catalog rows (present in nautilus_bar_index without a bar_index row)
        if br is None:
            yms_by_sym.setdefault(sym, []).append(ym)
            if sync_status == "up_to_date":
                cat_ok_by_sym[sym] = cat_ok_by_sym.get(sym, 0) + 1
            elif sync_status == "failed":
                cat_failed_by_sym[sym] = cat_failed_by_sym.get(sym, 0) + 1
            elif sync_status == "missing_raw":
                cat_missing_by_sym[sym] = cat_missing_by_sym.get(sym, 0) + 1

    # Deduplicate assets by symbol (preferring 'active' row if multiple UUIDs share a symbol)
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
    verified_cat_total = sum(
        1 for r in catalog_file_dtos if r.sync_status == "up_to_date"
    )
    error_cat_total = sum(
        1 for r in catalog_file_dtos if r.status in ("failed", "missing_raw")
    )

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
    raw_by_ym = {
        (r.year, r.month): r for r in raw_files if r.symbol == symbol
    }
    cat_by_ym = {
        (c.year, c.month): c for c in catalog_files if c.symbol == symbol
    }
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
                raw_file_path=r.file_path if r is not None else (c.source_file_path if c is not None else None),
                catalog_file_path=c.catalog_file_path if c is not None else None,
                raw_disk_status=r.disk_status if r is not None else "unchecked",
                catalog_disk_status=c.disk_status if c is not None else "unchecked",
                error_message=c.error_message if c is not None else None,
                mismatch_reason=c.mismatch_reason if c is not None else None,
            )
        )
    return cells


def verify_paths_on_disk(paths: Sequence[str]) -> dict[str, DiskCheckStatus]:
    """Check physical file existence on disk (used strictly on-demand)."""
    result: dict[str, DiskCheckStatus] = {}
    for p in paths:
        if not p:
            continue
        if p in result:
            continue
        try:
            # Handle semicolon-joined multi-file catalog paths recorded by transformer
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
        (r.year, r.month): checked.get(r.file_path, "missing")
        for r in raw_files
    }
    cat_map: dict[tuple[int, int], DiskCheckStatus] = {
        (c.year, c.month): checked.get(c.catalog_file_path, "missing")
        if c.catalog_file_path
        else "missing"
        for c in catalog_files
    }
    return raw_map, cat_map


def build_offline_disk_snapshot(
    raw_data_dir: Path | None,
    catalog_path: Path,
    *,
    timeframe: str = "1Min",
    reason: str = "Postgres unavailable",
) -> DataStatusSnapshot:
    """Graceful offline fallback summarizing only what is observable on disk."""
    raw_symbol_dirs = 0
    if raw_data_dir is not None and raw_data_dir.is_dir():
        try:
            raw_symbol_dirs = sum(
                1 for entry in raw_data_dir.iterdir() if entry.is_dir() and not entry.name.startswith(".")
            )
        except OSError as exc:
            logger.warning("Offline raw dir scan failed for {}: {}", raw_data_dir, exc)

    cat_bar_types = 0
    cat_parquet_files = 0
    bar_root = catalog_path / "data" / "bar"
    if bar_root.is_dir():
        try:
            for bt_dir in bar_root.iterdir():
                if not bt_dir.is_dir():
                    continue
                cat_bar_types += 1
                cat_parquet_files += sum(
                    1 for f in bt_dir.iterdir() if f.is_file() and f.suffix == ".parquet"
                )
        except OSError as exc:
            logger.warning("Offline catalog scan failed for {}: {}", bar_root, exc)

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
            f"({cat_parquet_files:,} parquet files)"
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
        options="-c default_transaction_read_only=on",
        row_factory=dict_row,  # pyright: ignore[reportArgumentType]
    )


def load_data_status_snapshot(
    settings: GuiSettings,
    *,
    timeframe: str = "1Min",
    connect_fn: ConnectFn | None = None,
) -> DataStatusSnapshot:
    """Load /data snapshot via read-only Postgres with graceful offline disk fallback."""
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

            asset_rows = conn.execute(
                """
                SELECT id, symbol, name, exchange, asset_class, status
                FROM market_data.assets
                ORDER BY symbol
                """
            ).fetchall()
            audit_state_rows = conn.execute(
                """
                SELECT symbol, timeframe, last_checked_at, last_audited_at,
                       has_no_data, is_inactive_complete
                FROM market_data.symbol_audit_state
                WHERE timeframe = %s
                """,
                (target_tf,),
            ).fetchall()
            bar_index_rows = conn.execute(
                """
                SELECT symbol, timeframe, year, month, file_path,
                       is_checked, checked_at, is_audited, audited_at
                FROM market_data.bar_index
                WHERE timeframe = %s
                ORDER BY symbol, year, month
                """,
                (target_tf,),
            ).fetchall()
            nautilus_rows = conn.execute(
                """
                SELECT symbol, timeframe, venue, bar_type, year, month, status,
                       source_file_path, source_audited_at, catalog_file_path,
                       raw_bar_count, raw_first_bar_at, raw_last_bar_at,
                       catalog_bar_count, catalog_first_bar_at, catalog_last_bar_at,
                       mismatch_reason, error_message, audited_at, transformed_at, updated_at
                FROM market_data.nautilus_bar_index
                WHERE timeframe = %s
                ORDER BY symbol, year, month
                """,
                (target_tf,),
            ).fetchall()
    except (psycopg.Error, OSError, TimeoutError, ValueError) as exc:
        logger.warning("Data status Postgres load failed; using offline fallback: {}", exc)
        return build_offline_disk_snapshot(
            settings.raw_data_dir,
            settings.catalog_path,
            timeframe=timeframe,
            reason=f"{type(exc).__name__}: {exc}",
        )

    return build_snapshot_from_records(
        timeframe=target_tf,
        asset_rows=asset_rows,
        audit_state_rows=audit_state_rows,
        bar_index_rows=bar_index_rows,
        nautilus_rows=nautilus_rows,
        available_timeframes=available_tfs,
    )
