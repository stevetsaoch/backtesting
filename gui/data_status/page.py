"""NiceGUI /data page registration and orchestration."""

from __future__ import annotations

import time
from typing import Any

from loguru import logger
from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.ui_helpers import (
    render_empty_state,
    render_kpi_card,
    render_status_badge,
)
from gui.data_status.assets_tab import build_assets_tab
from gui.data_status.audit_trigger import ACTIVE_AUDIT_JOB, DEFAULT_AUDIT_LOG_PATH
from gui.data_status.catalog_files_tab import build_catalog_files_tab
from gui.data_status.loader import (
    load_data_status_snapshot,
    query_assets_page,
    query_catalog_files_page,
    query_raw_files_page,
    verify_paths_on_disk,
)
from gui.data_status.raw_files_tab import build_raw_files_tab
from gui.data_status.repair_trigger import ACTIVE_REPAIR_JOB, DEFAULT_REPAIR_LOG_PATH
from gui.data_status.state import DataStatusState
from gui.data_status.symbol_detail_dialog import SymbolDetailDialog
from gui.parquet_viewer.panel import ParquetViewerDialog
from gui.settings import GuiSettings


def register_data_status_page(settings: GuiSettings) -> None:
    """Register the read-only Data (Assets & Data File Status) route at ``/`` and ``/data``."""

    @ui.page("/")
    @ui.page("/data")
    def data_status_page() -> None:
        state = DataStatusState(settings)
        apply_viewer_theme()
        render_top_nav("/", "Assets & Data File Status")

        def _refresh_all_tabs() -> None:
            assets_ctrl.refresh()
            raw_ctrl.refresh()
            cat_ctrl.refresh()

        parquet_dialog = ParquetViewerDialog(settings)

        def _inspect_raw_file(file_path: str, title: str) -> None:
            parquet_dialog.open_file(file_path, title=title)

        def _inspect_pair(
            title: str,
            raw_path: str | None,
            catalog_path: str | None,
            initial_side: str,
        ) -> None:
            parquet_dialog.open_pair(
                title=title,
                raw_path=raw_path,
                catalog_path=catalog_path,
                initial_side="catalog" if initial_side == "catalog" else "raw",
            )

        symbol_dialog = SymbolDetailDialog(
            state,
            on_disk_updated=_refresh_all_tabs,
            on_inspect_pair=_inspect_pair,
        )

        def _set_loading(loading: bool) -> None:
            state.is_loading = loading
            if loading:
                refresh_btn.disable()
                loading_spinner.set_visibility(True)
            else:
                refresh_btn.enable()
                loading_spinner.set_visibility(False)
            _sync_repair_button()
            _sync_audit_button()

        def _sync_audit_button() -> None:
            snap = state.snapshot
            db_live = snap is not None and snap.source == "postgres_live"
            if ACTIVE_AUDIT_JOB.can_launch(db_live=db_live):
                audit_btn.enable()
            else:
                audit_btn.disable()

            if ACTIVE_AUDIT_JOB.is_running():
                audit_btn.props('label="Auditing…"')
            else:
                audit_btn.props('label="Audit Data"')

        def _poll_audit_status() -> None:
            if ACTIVE_AUDIT_JOB.is_running():
                _sync_audit_button()
                return
            audit_poll_timer.deactivate()
            _sync_audit_button()
            msg = ACTIVE_AUDIT_JOB.status_message()
            if msg:
                status_label.set_text(msg)
                ui.notify(msg, type="info")

        def trigger_data_audit() -> None:
            snap = state.snapshot
            db_live = snap is not None and snap.source == "postgres_live"
            try:
                launched, msg = ACTIVE_AUDIT_JOB.launch(
                    db_live=db_live,
                    timeframe=state.timeframe,
                    log_path=DEFAULT_AUDIT_LOG_PATH,
                )
            except Exception as exc:
                logger.exception("Failed launching background data audit")
                status_label.set_text(f"Audit launch failed: {exc}")
                ui.notify(f"Failed to launch audit: {exc}", type="negative")
                _sync_audit_button()
                return

            status_label.set_text(msg)
            ui.notify(msg, type="positive" if launched else "warning")
            _sync_audit_button()
            if launched:
                audit_poll_timer.activate()

        def _sync_repair_button() -> None:
            snap = state.snapshot
            db_live = snap is not None and snap.source == "postgres_live"
            err_count = snap.summary.error_files if snap is not None else 0
            if ACTIVE_REPAIR_JOB.can_launch(error_count=err_count, db_live=db_live):
                repair_btn.enable()
            else:
                repair_btn.disable()

            if ACTIVE_REPAIR_JOB.is_running():
                repair_btn.props('label="Repairing…"')
            else:
                repair_btn.props('label="Repair Errors"')

        def _poll_repair_status() -> None:
            if ACTIVE_REPAIR_JOB.is_running():
                _sync_repair_button()
                return
            repair_poll_timer.deactivate()
            _sync_repair_button()
            msg = ACTIVE_REPAIR_JOB.status_message()
            if msg:
                status_label.set_text(msg)
                ui.notify(msg, type="info")

        def trigger_error_repair() -> None:
            snap = state.snapshot
            db_live = snap is not None and snap.source == "postgres_live"
            err_count = snap.summary.error_files if snap is not None else 0
            try:
                launched, msg = ACTIVE_REPAIR_JOB.launch(
                    error_count=err_count,
                    db_live=db_live,
                    timeframe=state.timeframe,
                    log_path=DEFAULT_REPAIR_LOG_PATH,
                )
            except Exception as exc:
                logger.exception("Failed launching background error repair")
                status_label.set_text(f"Repair launch failed: {exc}")
                ui.notify(f"Failed to launch repair: {exc}", type="negative")
                _sync_repair_button()
                return

            status_label.set_text(msg)
            ui.notify(msg, type="positive" if launched else "warning")
            _sync_repair_button()
            if launched:
                repair_poll_timer.activate()

        def _render_source_pill() -> None:
            source_pill_box.clear()
            with source_pill_box:
                snap = state.snapshot
                if snap is None:
                    render_status_badge("Connecting…", tone="slate", dot=True)
                elif snap.source == "postgres_live":
                    render_status_badge("Postgres Live (RO)", tone="teal", dot=True)
                else:
                    render_status_badge("DB Offline (Disk Only)", tone="amber", dot=True)

        def _render_offline_banner() -> None:
            offline_banner.clear()
            snap = state.snapshot
            if snap is None or snap.source == "postgres_live":
                offline_banner.set_visibility(False)
                return
            offline_banner.set_visibility(True)
            with offline_banner:
                render_empty_state(
                    "cloud_off",
                    "Postgres Offline — Disk-Only Inventory",
                    (
                        f"Reason: {snap.offline_reason or 'database unreachable'}. "
                        f"Detected {snap.summary.disk_raw_symbol_dirs:,} raw symbol dirs "
                        f"and {snap.summary.disk_catalog_bar_types:,} catalog bar types "
                        f"({snap.summary.disk_catalog_parquet_files:,} parquet files). "
                        "Asset metadata, audit flags, and transform errors require read-only Postgres."
                    ),
                    action_label="Retry Connection",
                    on_action=refresh_snapshot,
                    tone="amber",
                )

        def _render_kpis() -> None:
            kpi_strip.clear()
            snap = state.snapshot
            with kpi_strip:
                if snap is None:
                    render_kpi_card("Assets", "—", tone="slate", stagger_class="stagger-1")
                    render_kpi_card("Raw Audited", "—", tone="slate", stagger_class="stagger-1")
                    render_kpi_card("Pending / Stale", "—", tone="slate", stagger_class="stagger-2")
                    render_kpi_card("Catalog Verified", "—", tone="slate", stagger_class="stagger-2")
                    render_kpi_card("Errors / Missing", "—", tone="slate", stagger_class="stagger-3")
                    return
                s = snap.summary
                if snap.source == "offline_disk":
                    render_kpi_card(
                        "Raw Symbol Dirs",
                        f"{s.disk_raw_symbol_dirs:,}",
                        sublabel=str(state.settings.raw_data_dir or "unset"),
                        tone="amber",
                        stagger_class="stagger-1",
                    )
                    render_kpi_card(
                        "Catalog Bar Types",
                        f"{s.disk_catalog_bar_types:,}",
                        sublabel=str(state.settings.catalog_path),
                        tone="cyan",
                        stagger_class="stagger-2",
                    )
                    render_kpi_card(
                        "Catalog Parquet Files",
                        f"{s.disk_catalog_parquet_files:,}",
                        tone="neutral",
                        stagger_class="stagger-3",
                    )
                    return

                audited_pct = (
                    (s.raw_audited_files / s.raw_total_files * 100.0)
                    if s.raw_total_files > 0
                    else 0.0
                )
                pending_total = s.pending_transform_files + s.stale_transform_files
                render_kpi_card(
                    "Assets",
                    f"{s.total_assets:,}",
                    sublabel=f"{s.active_assets:,} active · {s.inactive_assets:,} inactive",
                    tone="neutral",
                    stagger_class="stagger-1",
                )
                render_kpi_card(
                    "Raw Audited",
                    f"{s.raw_audited_files:,}",
                    sublabel=f"{audited_pct:.1f}% of {s.raw_total_files:,} indexed",
                    tone="teal" if s.raw_audited_files > 0 else "slate",
                    stagger_class="stagger-1",
                )
                render_kpi_card(
                    "Pending / Stale",
                    f"{pending_total:,}",
                    sublabel=f"{s.pending_transform_files:,} new · {s.stale_transform_files:,} stale",
                    tone="amber" if pending_total > 0 else "teal",
                    stagger_class="stagger-2",
                )
                render_kpi_card(
                    "Catalog Verified",
                    f"{s.catalog_verified_files:,}",
                    sublabel=f"of {s.catalog_total_files:,} catalog records",
                    tone="teal" if s.catalog_verified_files > 0 else "slate",
                    stagger_class="stagger-2",
                )
                render_kpi_card(
                    "Errors / Missing",
                    f"{s.error_files:,}",
                    sublabel="failed + missing_raw",
                    tone="rose" if s.error_files > 0 else "teal",
                    stagger_class="stagger-3",
                )

        def _sync_shared_options() -> None:
            snap = state.snapshot
            if snap is None:
                return
            tf_select.options = snap.available_timeframes or [state.timeframe]
            tf_select.value = snap.timeframe
            tf_select.update()

            exchange_select.options = snap.available_exchanges
            state.selected_exchanges = [
                e for e in state.selected_exchanges if e in snap.available_exchanges
            ]
            exchange_select.value = state.selected_exchanges
            exchange_select.update()

            raw_ctrl.sync_options()
            cat_ctrl.sync_options()

        def _update_tab_labels() -> None:
            snap = state.snapshot
            if snap is None:
                return
            assets_tab.props(f'label="Assets ({snap.summary.total_assets:,})"')
            raw_tab.props(f'label="Raw Files ({snap.summary.raw_total_files:,})"')
            catalog_tab.props(
                f'label="Catalog Files ({snap.summary.catalog_total_files:,})"'
            )

        async def load_assets_page(offset: int) -> None:
            snap = state.snapshot
            if snap is None or snap.source != "postgres_live":
                return
            state.assets_generation += 1
            gen = state.assets_generation
            assets_ctrl.set_loading(True)
            try:
                rows, total = await run.io_bound(
                    query_assets_page,
                    state.settings,
                    timeframe=state.timeframe,
                    exchanges=state.selected_exchanges,
                    asset_status=state.selected_asset_status,
                    symbol_query=state.symbol_query,
                    limit=state.page_limit,
                    offset=max(0, offset),
                )
                if gen != state.assets_generation:
                    return
                state.assets_page_rows = rows
                state.assets_total = total
                state.assets_offset = max(0, offset)
                assets_ctrl.refresh()
            except Exception as exc:
                if gen != state.assets_generation:
                    return
                logger.exception("Failed loading assets page")
                ui.notify(f"Failed to load assets page: {exc}", type="negative")
            finally:
                if gen == state.assets_generation:
                    assets_ctrl.set_loading(False)

        async def load_raw_page(offset: int) -> None:
            snap = state.snapshot
            if snap is None or snap.source != "postgres_live":
                return
            state.raw_generation += 1
            gen = state.raw_generation
            raw_ctrl.set_loading(True)
            try:
                rows, total = await run.io_bound(
                    query_raw_files_page,
                    state.settings,
                    timeframe=state.timeframe,
                    exchanges=state.selected_exchanges,
                    asset_status=state.selected_asset_status,
                    symbol_query=state.symbol_query,
                    audit_status=state.raw_audit_filter,
                    transform_status=state.raw_transform_filter,
                    year=state.raw_year_filter,
                    month=state.raw_month_filter,
                    limit=state.page_limit,
                    offset=max(0, offset),
                )
                if gen != state.raw_generation:
                    return
                state.raw_page_rows = rows
                state.raw_total = total
                state.raw_offset = max(0, offset)
                state.raw_loaded = True
                raw_ctrl.refresh()
            except Exception as exc:
                if gen != state.raw_generation:
                    return
                logger.exception("Failed loading raw files page")
                ui.notify(f"Failed to load raw files: {exc}", type="negative")
            finally:
                if gen == state.raw_generation:
                    raw_ctrl.set_loading(False)

        async def load_catalog_page(offset: int) -> None:
            snap = state.snapshot
            if snap is None or snap.source != "postgres_live":
                return
            state.catalog_generation += 1
            gen = state.catalog_generation
            cat_ctrl.set_loading(True)
            try:
                rows, total = await run.io_bound(
                    query_catalog_files_page,
                    state.settings,
                    timeframe=state.timeframe,
                    exchanges=state.selected_exchanges,
                    asset_status=state.selected_asset_status,
                    symbol_query=state.symbol_query,
                    statuses=state.catalog_status_filter,
                    mismatch_only=state.catalog_mismatch_only,
                    year=state.catalog_year_filter,
                    month=state.catalog_month_filter,
                    limit=state.page_limit,
                    offset=max(0, offset),
                )
                if gen != state.catalog_generation:
                    return
                state.catalog_page_rows = rows
                state.catalog_total = total
                state.catalog_offset = max(0, offset)
                cat_ctrl.refresh()
            except Exception as exc:
                if gen != state.catalog_generation:
                    return
                logger.exception("Failed loading catalog files page")
                ui.notify(f"Failed to load catalog files: {exc}", type="negative")
            finally:
                if gen == state.catalog_generation:
                    cat_ctrl.set_loading(False)

        async def _apply_shared_filters() -> None:
            if state.snapshot is None or state.snapshot.source != "postgres_live":
                return
            await load_assets_page(0)
            await load_catalog_page(0)
            if state.active_tab == "raw" or state.raw_loaded:
                await load_raw_page(0)

        async def _on_tab_change(e: Any) -> None:
            new_tab = e.value
            state.active_tab = new_tab
            if (
                new_tab == "raw"
                and not state.raw_loaded
                and state.snapshot is not None
                and state.snapshot.source == "postgres_live"
            ):
                await load_raw_page(0)

        async def refresh_snapshot() -> None:
            state.load_generation += 1
            gen = state.load_generation
            _set_loading(True)
            status_label.set_text("Loading data status…")
            t0 = time.perf_counter()
            try:
                snap = await run.io_bound(
                    load_data_status_snapshot,
                    state.settings,
                    timeframe=state.timeframe,
                    page_limit=state.page_limit,
                )
                if gen != state.load_generation:
                    return
                state.snapshot = snap
                state.timeframe = snap.timeframe
                state.assets_page_rows = list(snap.assets)
                state.assets_total = snap.summary.total_assets
                state.assets_offset = 0
                state.catalog_page_rows = list(snap.catalog_files)
                state.catalog_total = snap.summary.catalog_total_files
                state.catalog_offset = 0
                state.raw_page_rows = []
                state.raw_total = snap.summary.raw_total_files
                state.raw_offset = 0
                state.raw_loaded = False

                _render_source_pill()
                _render_offline_banner()
                _render_kpis()
                _sync_shared_options()
                _refresh_all_tabs()
                _update_tab_labels()

                if snap.source == "postgres_live" and state.active_tab == "raw":
                    await load_raw_page(0)

                ms = (time.perf_counter() - t0) * 1000.0
                active_msgs: list[str] = []
                active_repair_msg = ACTIVE_REPAIR_JOB.status_message()
                if ACTIVE_REPAIR_JOB.is_running() and active_repair_msg:
                    active_msgs.append(active_repair_msg)
                    repair_poll_timer.activate()
                active_audit_msg = ACTIVE_AUDIT_JOB.status_message()
                if ACTIVE_AUDIT_JOB.is_running() and active_audit_msg:
                    active_msgs.append(active_audit_msg)
                    audit_poll_timer.activate()
                if active_msgs:
                    status_label.set_text(
                        f"{snap.status_message} ({ms:.0f} ms) · {' · '.join(active_msgs)}"
                    )
                else:
                    status_label.set_text(f"{snap.status_message} ({ms:.0f} ms)")
            except Exception as exc:
                if gen != state.load_generation:
                    return
                logger.exception("Failed loading /data status snapshot")
                status_label.set_text(f"Load failed: {exc}")
                ui.notify(f"Failed to load data status: {exc}", type="negative")
            finally:
                if gen == state.load_generation:
                    _set_loading(False)

        async def verify_visible_disk() -> None:
            snap = state.snapshot
            if snap is None or snap.source != "postgres_live":
                ui.notify("Load a live Postgres snapshot first.", type="warning")
                return
            if state.active_tab == "raw":
                paths = [r.file_path for r in state.raw_page_rows if r.file_path]
                target = "raw"
            elif state.active_tab == "catalog":
                paths = [
                    c.catalog_file_path
                    for c in state.catalog_page_rows
                    if c.catalog_file_path
                ]
                target = "catalog"
            else:
                ui.notify(
                    "Switch to Raw Files or Catalog Files (or click a symbol) to verify disk files.",
                    type="info",
                )
                return

            if not paths:
                ui.notify("No visible files on this page to verify.", type="info")
                return

            verify_disk_btn.disable()
            loading_spinner.set_visibility(True)
            status_label.set_text(f"Verifying {len(paths):,} {target} file paths on disk…")
            try:
                checked = await run.io_bound(verify_paths_on_disk, paths)
                if target == "raw":
                    state.raw_disk_status.update(checked)
                else:
                    state.catalog_disk_status.update(checked)
                missing_cnt = sum(1 for v in checked.values() if v == "missing")
                _refresh_all_tabs()
                status_label.set_text(
                    f"Verified {len(checked):,} {target} paths on disk ({missing_cnt:,} missing)"
                )
            except Exception as exc:
                logger.exception("Disk verification failed")
                status_label.set_text(f"Disk verify failed: {exc}")
                ui.notify(f"Disk verification failed: {exc}", type="negative")
            finally:
                verify_disk_btn.enable()
                loading_spinner.set_visibility(False)

        # -------------------- Layout --------------------
        with ui.column().classes("w-full gap-3 p-3"):
            with ui.card().classes("viewer-card stagger-1 w-full p-2.5"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    source_pill_box = ui.row().classes("items-center mr-1")
                    _render_source_pill()

                    tf_select = (
                        ui.select(
                            options=["1Min"],
                            value=state.timeframe,
                            label="Timeframe",
                            on_change=lambda e: (
                                setattr(state, "timeframe", str(e.value or "1Min")),
                                ui.timer(0.01, refresh_snapshot, once=True),
                            ),
                        )
                        .props("dense outlined stack-label options-dense")
                        .classes("w-28")
                    )

                    exchange_select = (
                        ui.select(
                            options=[],
                            label="Exchange",
                            multiple=True,
                            value=[],
                            on_change=lambda e: (
                                setattr(
                                    state,
                                    "selected_exchanges",
                                    list(e.value) if e.value else [],
                                ),
                                ui.timer(0.01, _apply_shared_filters, once=True),
                            ),
                        )
                        .props("dense outlined stack-label options-dense use-chips clearable")
                        .classes("w-48")
                    )

                    ui.select(
                        options={"active": "active", "inactive": "inactive"},
                        label="Asset Status",
                        value=None,
                        on_change=lambda e: (
                            setattr(state, "selected_asset_status", e.value),
                            ui.timer(0.01, _apply_shared_filters, once=True),
                        ),
                    ).props("dense outlined stack-label options-dense clearable").classes("w-32")

                    search_input = (
                        ui.input(
                            placeholder="Search symbol or name… (Enter to filter)",
                            value=state.symbol_query,
                        )
                        .props("dense outlined clearable")
                        .classes("flex-1 min-w-[200px]")
                    )
                    search_input.on(
                        "keydown.enter",
                        lambda _: (
                            setattr(state, "symbol_query", search_input.value or ""),
                            ui.timer(0.01, _apply_shared_filters, once=True),
                        ),
                    )
                    search_input.on(
                        "clear",
                        lambda _: (
                            setattr(state, "symbol_query", ""),
                            ui.timer(0.01, _apply_shared_filters, once=True),
                        ),
                    )

                    verify_disk_btn = (
                        ui.button(
                            "Verify Disk",
                            icon="fact_check",
                            on_click=verify_visible_disk,
                        )
                        .props("dense outline no-caps color=secondary")
                        .classes("btn-icon-left")
                    )

                    repair_btn = (
                        ui.button(
                            "Repair Errors",
                            icon="build",
                            on_click=trigger_error_repair,
                        )
                        .props("dense outline no-caps color=negative")
                        .classes("btn-icon-left")
                    )
                    repair_btn.disable()

                    audit_btn = (
                        ui.button(
                            "Audit Data",
                            icon="cloud_download",
                            on_click=trigger_data_audit,
                        )
                        .props("dense outline no-caps color=primary")
                        .classes("btn-icon-left")
                    )
                    audit_btn.disable()

                    refresh_btn = (
                        ui.button(
                            "Refresh",
                            icon="refresh",
                            on_click=refresh_snapshot,
                        )
                        .props("dense no-caps color=primary")
                        .classes("btn-icon-left")
                    )

                    loading_spinner = ui.spinner(size="sm", color="primary")
                    loading_spinner.set_visibility(False)

            offline_banner = ui.column().classes("w-full")
            offline_banner.set_visibility(False)

            kpi_strip = ui.row().classes("stagger-2 w-full gap-2.5 wrap")
            _render_kpis()

            with ui.tabs(
                on_change=_on_tab_change,
            ).props(
                "dense align=left active-color=primary indicator-color=primary no-caps"
            ).classes("viewer-card stagger-3 w-full px-2") as tabs:
                assets_tab = ui.tab("assets", label="Assets (0)", icon="inventory_2")
                raw_tab = ui.tab("raw", label="Raw Files (0)", icon="description")
                catalog_tab = ui.tab("catalog", label="Catalog Files (0)", icon="storage")

            with ui.tab_panels(tabs, value=assets_tab).classes(
                "stagger-3 w-full bg-transparent p-0"
            ):
                with ui.tab_panel("assets").classes("w-full p-0 flex flex-col gap-2"):
                    assets_ctrl = build_assets_tab(
                        state,
                        on_open_symbol=symbol_dialog.open_for,
                        on_page_change=load_assets_page,
                    )
                with ui.tab_panel("raw").classes("w-full p-0 flex flex-col gap-2"):
                    raw_ctrl = build_raw_files_tab(
                        state,
                        on_open_symbol=symbol_dialog.open_for,
                        on_query_change=load_raw_page,
                        on_inspect_file=_inspect_raw_file,
                    )
                with ui.tab_panel("catalog").classes("w-full p-0 flex flex-col gap-2"):
                    cat_ctrl = build_catalog_files_tab(
                        state,
                        on_query_change=load_catalog_page,
                        on_inspect_pair=_inspect_pair,
                    )

            status_label = ui.label("Initializing…").classes(
                "text-caption font-mono"
            ).style("color: var(--text-muted);")

        repair_poll_timer = ui.timer(3.0, _poll_repair_status, active=False)
        audit_poll_timer = ui.timer(3.0, _poll_audit_status, active=False)
        ui.timer(0.1, refresh_snapshot, once=True)
