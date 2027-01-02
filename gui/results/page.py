"""NiceGUI ``/results`` unified leaderboard, trials, and tearsheet viewer."""

from __future__ import annotations

from pathlib import Path

from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.ui_helpers import render_empty_state
from gui.results.leaderboard import (
    build_trade_viewer_url,
    build_trials_scatter_dict,
    load_run_artifacts,
)


def register_results_page() -> None:
    """Register the Postgres-free ``/results`` NiceGUI route."""

    @ui.page("/results")
    def _results_page(run_dir: str | None = None) -> None:
        apply_viewer_theme()
        render_top_nav("/results", "Unified Results & Leaderboard")

        with ui.column().classes("w-full max-w-6xl mx-auto p-4 gap-3"):
            with ui.card().classes("viewer-card w-full p-3"):
                with ui.row().classes("top-toolbar w-full items-center gap-2"):
                    dir_input = ui.input(
                        "Run Directory",
                        value=run_dir or "",
                    ).classes("flex-1").props("dense outlined")
                    load_btn = ui.button("Load Artifacts", icon="refresh").props(
                        "dense no-caps color=primary"
                    )
                    ui.button(
                        "Open Events & Funnel",
                        icon="timeline",
                        on_click=lambda: ui.navigate.to("/events"),
                    ).props("dense outline no-caps color=secondary")

            with ui.card().classes("viewer-card w-full p-3 gap-2"):
                summary_box = ui.column().classes("w-full gap-2")

            with ui.card().classes("viewer-card w-full p-3 gap-2"):
                with ui.tabs().classes("w-full") as tabs:
                    t_lb = ui.tab("Leaderboard & OOS")
                    t_trials = ui.tab("Optimization Trials")
                    t_reports = ui.tab("Tearsheets")
                with ui.tab_panels(tabs, value=t_lb).classes("w-full bg-transparent"):
                    with ui.tab_panel(t_lb):
                        eval_table_box = ui.column().classes("w-full gap-2")
                    with ui.tab_panel(t_trials):
                        trials_chart = ui.plotly({}).classes("w-full h-80")
                    with ui.tab_panel(t_reports):
                        reports_box = ui.column().classes("w-full gap-2")

            async def _load() -> None:
                raw_dir = str(dir_input.value or "").strip()
                if not raw_dir:
                    summary_box.clear()
                    with summary_box:
                        render_empty_state(
                            "folder_open",
                            "No run directory selected",
                            "Enter a run directory path above or open a run from /runs to inspect artifacts.",
                        )
                    eval_table_box.clear()
                    with eval_table_box:
                        render_empty_state(
                            "leaderboard",
                            "No evaluations loaded",
                            "Load a run directory containing evaluation artifacts.",
                        )
                    reports_box.clear()
                    with reports_box:
                        render_empty_state(
                            "description",
                            "No tearsheets loaded",
                            "HTML tearsheets generated for a run will be listed here.",
                        )
                    return
                artifacts = await run.io_bound(load_run_artifacts, Path(raw_dir))
                summary_box.clear()
                with summary_box:
                    if artifacts.oos_summary:
                        with ui.element("div").classes("inset-well w-full p-2"):
                            ui.code(str(artifacts.oos_summary), language="json").classes("w-full")
                    else:
                        render_empty_state(
                            "summarize",
                            "No OOS summary found",
                            "No oos_summary.json was found in this run directory.",
                        )

                eval_table_box.clear()
                with eval_table_box:
                    if not artifacts.evaluations:
                        render_empty_state(
                            "leaderboard",
                            "No evaluations found",
                            "This run directory has no recorded evaluation rows.",
                        )
                    for row in artifacts.evaluations:
                        symbol = str(row.get("symbol", "AAPL.SIM"))
                        url = build_trade_viewer_url(
                            symbol=symbol,
                            run_dir=artifacts.run_dir,
                            mission_id=str(row.get("mission_id", "")),
                            trade_id=str(row.get("trade_id", "")),
                        )
                        with ui.row().classes(
                            "inset-well items-center gap-3 w-full px-3 py-1.5"
                        ):
                            ui.label(str(row)).classes("text-caption font-mono flex-1")
                            ui.link("View Trade on Candle Chart", url).classes(
                                "text-caption text-teal-4"
                            )

                trials_chart.update_figure(build_trials_scatter_dict(artifacts.trials))

                reports_box.clear()
                with reports_box:
                    if not artifacts.report_paths:
                        render_empty_state(
                            "description",
                            "No HTML tearsheets found",
                            "No HTML tearsheet reports were found in this run directory.",
                        )
                    for rp in artifacts.report_paths:
                        with ui.row().classes("inset-well items-center px-3 py-1.5 w-full"):
                            ui.label(Path(rp).name).classes("text-caption font-mono")

            load_btn.on_click(_load)
            if run_dir:
                ui.timer(0.1, _load, once=True)
            else:
                ui.timer(0.05, _load, once=True)


__all__ = ["register_results_page"]
