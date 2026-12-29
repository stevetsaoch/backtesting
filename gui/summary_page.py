"""NiceGUI /summary dashboard page: Coverage Matrix, Universe Screener & Symbol Inspector.

Thin facade delegating tab rendering and state to cohesive submodules under ``gui.summary``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from loguru import logger
from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.models import SummaryTimeframe
from gui.settings import GuiSettings
from gui.summary.coverage_tab import CoverageTabController, build_coverage_tab
from gui.summary.discovery import discover_summary_months
from gui.summary.inspector_tab import InspectorTabController, build_inspector_tab
from gui.summary.page_state import (
    COVERAGE_TABLE_COLUMNS,
    RAW_ROW_COLUMNS,
    SCREENER_TABLE_COLUMNS,
    SummaryPageState,
)
from gui.summary.screener_tab import ScreenerTabController, build_screener_tab

__all__ = [
    "COVERAGE_TABLE_COLUMNS",
    "RAW_ROW_COLUMNS",
    "SCREENER_TABLE_COLUMNS",
    "SummaryPageState",
    "register_summary_page",
]


def register_summary_page(settings: GuiSettings) -> None:
    """Register the NiceGUI ``/summary`` page."""

    @ui.page("/summary")
    def summary_page() -> None:
        state = SummaryPageState(settings)
        apply_viewer_theme()
        render_top_nav("/summary", "Market Data Summary & Universe Sandbox")

        # Forward-declared shared UI & tab controller handles
        tabs: ui.tabs
        start_month_select: ui.select
        end_month_select: ui.select
        status_label: ui.label
        coverage_ctrl: CoverageTabController
        screener_ctrl: ScreenerTabController
        inspector_ctrl: InspectorTabController

        def set_status(text: str) -> None:
            status_label.set_text(text)

        def sync_month_selectors() -> None:
            tf_metas = state.months_for_current_tf()
            keys = [m.month_key for m in tf_metas]
            start_month_select.options = keys
            end_month_select.options = keys
            if not keys:
                state.start_month = None
                state.end_month = None
            else:
                if state.start_month not in keys:
                    state.start_month = keys[-1]
                if state.end_month not in keys:
                    state.end_month = keys[-1]
                if (
                    state.start_month is not None
                    and state.end_month is not None
                    and state.start_month > state.end_month
                ):
                    state.end_month = state.start_month
            start_month_select.value = state.start_month
            end_month_select.value = state.end_month
            start_month_select.update()
            end_month_select.update()

        def activate_inspector_tab() -> None:
            state.active_tab = "inspector"
            tabs.set_value("inspector")

        async def open_month_in_screener(month_key: str) -> None:
            state.start_month = month_key
            state.end_month = month_key
            sync_month_selectors()
            state.active_tab = "screener"
            tabs.set_value("screener")
            await screener_ctrl.run_scan()

        async def rescan_summary_dir() -> None:
            state.scan_generation += 1
            gen = state.scan_generation
            set_status(f"Scanning {state.summary_dir}...")
            t0 = time.perf_counter()
            try:
                metas = await run.io_bound(discover_summary_months, state.summary_dir, None)
                if gen != state.scan_generation:
                    return
                state.months_all = metas
                sync_month_selectors()
                coverage_ctrl.refresh_views()
                await inspector_ctrl.refresh_symbol_list()
                ms = (time.perf_counter() - t0) * 1000.0
                set_status(
                    f"Discovered {len(metas):,} summary files in {state.summary_dir} ({ms:.0f} ms)"
                )
            except Exception as exc:
                if gen != state.scan_generation:
                    return
                logger.exception("Summary directory scan failed for {}", state.summary_dir)
                set_status(f"Scan failed: {exc}")
                ui.notify(f"Summary scan failed: {exc}", type="negative")

        async def on_timeframe_change(new_tf: SummaryTimeframe) -> None:
            state.timeframe = new_tf
            state.selected_coverage_month = None
            sync_month_selectors()
            inspector_ctrl.set_combine_visible(new_tf == "1Day")
            coverage_ctrl.refresh_views()
            await inspector_ctrl.refresh_symbol_list()
            if state.active_tab == "screener" and state.start_month:
                await screener_ctrl.run_scan()
            elif state.active_tab == "inspector" and state.inspector_symbol:
                await inspector_ctrl.load_symbol()

        async def on_month_range_change() -> None:
            if (
                state.start_month
                and state.end_month
                and state.start_month > state.end_month
            ):
                state.end_month = state.start_month
                end_month_select.value = state.end_month
                end_month_select.update()
            await inspector_ctrl.refresh_symbol_list()

        async def on_start_month_change(e: Any) -> None:
            state.start_month = e.value
            await on_month_range_change()

        async def on_end_month_change(e: Any) -> None:
            state.end_month = e.value
            await on_month_range_change()

        # -------------------- Layout --------------------
        with ui.column().classes("w-full gap-2 p-3"):
            # Shared Top Controls Bar (uniform 36px height)
            with ui.card().classes("viewer-card w-full p-2"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    ui.label("Summary Explorer").classes(
                        "text-subtitle1 font-bold text-teal-4 mr-2"
                    )

                    # Summary Dir popover
                    with ui.button(icon="folder_open", text="Summary Dir").props(
                        "dense outline no-caps"
                    ):
                        with ui.menu().classes("p-3 viewer-card") as dir_menu:
                            ui.label("Summary Parquet Root Directory").classes(
                                "text-caption text-grey-4"
                            )
                            dir_input = ui.input(value=str(state.summary_dir)).props(
                                "dense outlined"
                            ).classes("w-96")

                            async def apply_summary_dir() -> None:
                                state.summary_dir = Path(dir_input.value.strip())
                                state.month_details.clear()
                                state.screener_raw_rows = []
                                state.screener_result = None
                                state.inspector_result = None
                                dir_menu.close()
                                await rescan_summary_dir()

                            with ui.row().classes("justify-end gap-2 mt-2"):
                                ui.button("Rescan", on_click=apply_summary_dir).props(
                                    "dense color=primary"
                                )

                    ui.toggle(
                        {"1Day": "1Day", "1Hour": "1Hour"},
                        value=state.timeframe,
                        on_change=lambda e: on_timeframe_change(e.value),
                    ).props("dense no-caps toggle-color=primary")

                    start_month_select = ui.select(
                        options=[],
                        label="Start Month",
                        on_change=on_start_month_change,
                    ).props("dense outlined stack-label options-dense").classes("w-36")

                    end_month_select = ui.select(
                        options=[],
                        label="End Month",
                        on_change=on_end_month_change,
                    ).props("dense outlined stack-label options-dense").classes("w-36")

                    ui.button(
                        "Rescan", icon="refresh", on_click=rescan_summary_dir
                    ).props("dense no-caps color=primary")

            # Tabs Navigation
            with ui.tabs(
                on_change=lambda e: setattr(state, "active_tab", e.value),
            ).classes("w-full viewer-card px-2") as tabs:
                tab_coverage = ui.tab("coverage", label="Coverage & Health", icon="grid_view")
                ui.tab("screener", label="Universe Screener", icon="filter_alt")
                ui.tab("inspector", label="Symbol Inspector", icon="candlestick_chart")

            with ui.tab_panels(tabs, value=tab_coverage).classes(
                "w-full bg-transparent p-0"
            ):
                with ui.tab_panel("coverage").classes("p-0 w-full flex flex-col gap-2"):
                    coverage_ctrl = build_coverage_tab(
                        state,
                        set_status=set_status,
                        open_month_in_screener=open_month_in_screener,
                    )

                with ui.tab_panel("screener").classes("p-0 w-full flex flex-col gap-2"):
                    screener_ctrl = build_screener_tab(
                        state,
                        set_status=set_status,
                        jump_to_inspector=lambda sym: inspector_ctrl.jump_to_symbol(sym),
                    )

                with ui.tab_panel("inspector").classes("p-0 w-full flex flex-col gap-2"):
                    inspector_ctrl = build_inspector_tab(
                        state,
                        set_status=set_status,
                        activate_inspector_tab=activate_inspector_tab,
                    )

            # Bottom Status Bar
            status_label = ui.label(f"Summary Dir: {state.summary_dir}").classes(
                "text-caption text-grey-5"
            )

        # Initial lightweight footer scan
        ui.timer(0.1, rescan_summary_dir, once=True)
