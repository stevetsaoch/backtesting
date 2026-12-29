"""NiceGUI /data page registration and orchestration."""

from __future__ import annotations

import time
from loguru import logger
from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.ui_helpers import (
    render_empty_state,
    render_kpi_card,
    render_status_badge,
)
from gui.data_status.assets_tab import build_assets_tab
from gui.data_status.catalog_files_tab import build_catalog_files_tab
from gui.data_status.loader import load_data_status_snapshot, verify_paths_on_disk
from gui.data_status.raw_files_tab import build_raw_files_tab
from gui.data_status.state import DataStatusState
from gui.data_status.symbol_detail_dialog import SymbolDetailDialog
from gui.settings import GuiSettings


def register_data_status_page(settings: GuiSettings) -> None:
    """Register the read-only /data (Assets & Data File Status) route."""

    @ui.page("/data")
    def data_status_page() -> None:
        state = DataStatusState(settings)
        apply_viewer_theme()
        render_top_nav("/data", "Assets & Data File Status")

        def _refresh_all_tabs() -> None:
            assets_ctrl.refresh()
            raw_ctrl.refresh()
            cat_ctrl.refresh()

        symbol_dialog = SymbolDetailDialog(state, on_disk_updated=_refresh_all_tabs)

        def _set_loading(loading: bool) -> None:
            state.is_loading = loading
            if loading:
                refresh_btn.disable()
                loading_spinner.set_visibility(True)
            else:
                refresh_btn.enable()
                loading_spinner.set_visibility(False)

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
                    render_kpi_card("Pending Transform", "—", tone="slate", stagger_class="stagger-2")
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
            assets_tab.props(f'label="Assets ({len(snap.assets):,})"')
            raw_tab.props(f'label="Raw Files ({len(snap.raw_files):,})"')
            catalog_tab.props(f'label="Catalog Files ({len(snap.catalog_files):,})"')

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
                )
                if gen != state.load_generation:
                    return
                state.snapshot = snap
                state.timeframe = snap.timeframe
                _render_source_pill()
                _render_offline_banner()
                _render_kpis()
                _sync_shared_options()
                _refresh_all_tabs()
                _update_tab_labels()
                ms = (time.perf_counter() - t0) * 1000.0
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
                raw_rows = state.filtered_raw_files()[:500]
                paths = [r.file_path for r in raw_rows if r.file_path]
                target = "raw"
            elif state.active_tab == "catalog":
                cat_rows = state.filtered_catalog_files()[:500]
                paths = [c.catalog_file_path for c in cat_rows if c.catalog_file_path]
                target = "catalog"
            else:
                ui.notify(
                    "Switch to Raw Files or Catalog Files (or click a symbol) to verify disk files.",
                    type="info",
                )
                return

            if not paths:
                ui.notify("No filtered files to verify.", type="info")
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
            # Top Control Bar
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
                                _refresh_all_tabs(),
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
                            _refresh_all_tabs(),
                        ),
                    ).props("dense outlined stack-label options-dense clearable").classes("w-32")

                    ui.input(
                        placeholder="Search symbol or name…",
                        value=state.symbol_query,
                        on_change=lambda e: (
                            setattr(state, "symbol_query", e.value or ""),
                            _refresh_all_tabs(),
                        ),
                    ).props("dense outlined clearable").classes("flex-1 min-w-[180px]")

                    verify_disk_btn = (
                        ui.button(
                            "Verify Disk",
                            icon="fact_check",
                            on_click=verify_visible_disk,
                        )
                        .props("dense outline no-caps color=secondary")
                        .classes("btn-icon-left")
                    )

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

            # Offline Fallback Banner (shown only when DB offline)
            offline_banner = ui.column().classes("w-full")
            offline_banner.set_visibility(False)

            # KPI Strip
            kpi_strip = ui.row().classes("stagger-2 w-full gap-2.5 wrap")
            _render_kpis()

            # Tabs
            with ui.tabs(
                on_change=lambda e: setattr(state, "active_tab", e.value),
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
                        state, on_open_symbol=symbol_dialog.open_for
                    )
                with ui.tab_panel("raw").classes("w-full p-0 flex flex-col gap-2"):
                    raw_ctrl = build_raw_files_tab(
                        state, on_open_symbol=symbol_dialog.open_for
                    )
                with ui.tab_panel("catalog").classes("w-full p-0 flex flex-col gap-2"):
                    cat_ctrl = build_catalog_files_tab(state)

            status_label = ui.label("Initializing…").classes(
                "text-caption font-mono"
            ).style("color: var(--text-muted);")

        ui.timer(0.1, refresh_snapshot, once=True)
