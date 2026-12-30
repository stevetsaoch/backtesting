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
from gui.models import SUMMARY_TIMEFRAMES, SummaryTimeframe
from gui.settings import GuiSettings
from gui.summary.coverage_tab import CoverageTabController, build_coverage_tab
from gui.summary.discovery import (
    discover_summary_months,
    discover_summary_timezones,
)
from gui.summary.inspector_tab import InspectorTabController, build_inspector_tab
from gui.summary.page_state import (
    COVERAGE_TABLE_COLUMNS,
    RAW_ROW_COLUMNS,
    SCREENER_TABLE_COLUMNS,
    SummaryPageState,
)
from gui.summary.screener_tab import ScreenerTabController, build_screener_tab
from market_data.summary.timeframes import get_timeframe_spec
from market_data.summary.timezones import (
    DEFAULT_MARKET_TIMEZONE,
    resolve_market_timezone,
)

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
        timezone_select: ui.select
        timeframe_select: ui.select
        start_month_select: ui.select
        end_month_select: ui.select
        rescan_btn: ui.button
        loading_spinner: ui.spinner
        status_label: ui.label
        coverage_ctrl: CoverageTabController
        screener_ctrl: ScreenerTabController
        inspector_ctrl: InspectorTabController

        def _build_timeframe_options() -> dict[SummaryTimeframe, str]:
            available = state.available_timeframes_on_disk()
            return {
                tf: (f"{tf} ●" if tf in available else tf)
                for tf in SUMMARY_TIMEFRAMES
            }

        def sync_timezone_and_timeframe_selectors() -> None:
            tz_infos = list(state.discovered_timezones)
            if not tz_infos:
                tz_infos = [resolve_market_timezone(state.timezone)]
            elif all(info.iana_name != state.timezone for info in tz_infos):
                tz_infos.append(resolve_market_timezone(state.timezone))
            tz_options = {info.iana_name: info.display_label for info in tz_infos}
            timezone_select.options = tz_options
            timezone_select.value = state.timezone
            timezone_select.update()

            timeframe_select.options = _build_timeframe_options()
            timeframe_select.value = state.timeframe
            timeframe_select.update()

        def set_loading(loading: bool) -> None:
            if loading:
                rescan_btn.disable()
                loading_spinner.set_visibility(True)
            else:
                rescan_btn.enable()
                loading_spinner.set_visibility(False)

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
            set_loading(True)
            set_status(f"Scanning {state.summary_dir}...")
            t0 = time.perf_counter()
            try:
                tzs = await run.io_bound(discover_summary_timezones, state.summary_dir)
                if gen != state.scan_generation:
                    return
                state.discovered_timezones = tzs
                if tzs and all(info.iana_name != state.timezone for info in tzs):
                    state.timezone = tzs[0].iana_name
                metas = await run.io_bound(
                    discover_summary_months,
                    state.summary_dir,
                    None,
                    timezone=state.timezone,
                )
                if gen != state.scan_generation:
                    return
                state.months_all = metas
                sync_timezone_and_timeframe_selectors()
                sync_month_selectors()
                inspector_ctrl.set_combine_visible(
                    get_timeframe_spec(state.timeframe).kind
                    in ("daily", "weekly", "monthly")
                )
                coverage_ctrl.refresh_views()
                await inspector_ctrl.refresh_symbol_list()
                ms = (time.perf_counter() - t0) * 1000.0
                tz_label = resolve_market_timezone(state.timezone).display_label
                set_status(
                    f"Discovered {len(metas):,} summary files for {tz_label} in {state.summary_dir} ({ms:.0f} ms)"
                )
            except Exception as exc:
                if gen != state.scan_generation:
                    return
                logger.exception("Summary directory scan failed for {}", state.summary_dir)
                set_status(f"Scan failed: {exc}")
                ui.notify(f"Summary scan failed: {exc}", type="negative")
            finally:
                if gen == state.scan_generation:
                    set_loading(False)

        async def on_timezone_change(new_tz: str | None) -> None:
            if not new_tz or new_tz == state.timezone:
                return
            state.timezone = new_tz
            state.selected_coverage_month = None
            state.month_details.clear()
            state.screener_raw_rows = []
            state.screener_result = None
            state.inspector_result = None
            await rescan_summary_dir()
            if state.active_tab == "screener" and state.start_month:
                await screener_ctrl.run_scan()
            elif state.active_tab == "inspector" and state.inspector_symbol:
                await inspector_ctrl.load_symbol()

        async def on_timeframe_change(new_tf: SummaryTimeframe | None) -> None:
            if not new_tf or new_tf == state.timeframe:
                return
            state.timeframe = new_tf
            state.selected_coverage_month = None
            sync_month_selectors()
            inspector_ctrl.set_combine_visible(
                get_timeframe_spec(new_tf).kind in ("daily", "weekly", "monthly")
            )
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
        with ui.column().classes("w-full gap-2.5 p-3"):
            # Shared Top Controls Bar (uniform 36px height)
            with ui.card().classes("viewer-card stagger-1 w-full p-2.5"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    # Summary Dir popover
                    with ui.button(icon="folder_open", text="Summary Dir").props(
                        "dense outline no-caps"
                    ).classes("btn-icon-left"):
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

                    timezone_select = ui.select(
                        options={
                            DEFAULT_MARKET_TIMEZONE: resolve_market_timezone(
                                DEFAULT_MARKET_TIMEZONE
                            ).display_label
                        },
                        value=state.timezone,
                        label="Timezone",
                        on_change=lambda e: on_timezone_change(e.value),
                    ).props("dense outlined stack-label options-dense").classes("w-56")

                    timeframe_select = ui.select(
                        options={tf: tf for tf in SUMMARY_TIMEFRAMES},
                        value=state.timeframe,
                        label="Timeframe",
                        on_change=lambda e: on_timeframe_change(e.value),
                    ).props("dense outlined stack-label options-dense").classes("w-32")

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

                    rescan_btn = ui.button(
                        "Rescan", icon="refresh", on_click=rescan_summary_dir
                    ).props("dense no-caps color=primary").classes("btn-icon-left")

                    loading_spinner = ui.spinner(size="sm", color="primary")
                    loading_spinner.set_visibility(False)

            # Tabs Navigation
            with ui.tabs(
                on_change=lambda e: setattr(state, "active_tab", e.value),
            ).props(
                "dense align=left active-color=primary indicator-color=primary no-caps"
            ).classes("w-full viewer-card stagger-2 px-2") as tabs:
                tab_coverage = ui.tab("coverage", label="Coverage & Health", icon="grid_view")
                ui.tab("screener", label="Universe Screener", icon="filter_alt")
                ui.tab("inspector", label="Symbol Inspector", icon="candlestick_chart")

            with ui.tab_panels(tabs, value=tab_coverage).classes(
                "stagger-2 w-full bg-transparent p-0"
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
                "text-caption font-mono"
            ).style("color: var(--text-muted);")

        # Initial lightweight footer scan
        ui.timer(0.1, rescan_summary_dir, once=True)
