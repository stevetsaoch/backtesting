"""NiceGUI ``/runs`` launchpad and live subprocess queue page."""

from __future__ import annotations

from pathlib import Path

from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.runs.job_manager import RunJobManager, list_disk_runs
from preset.io import DEFAULT_PRESETS_DIR


def register_runs_page(
    *,
    runs_root: Path | None = None,
    logs_dir: Path | None = None,
    presets_dir: Path | None = None,
) -> None:
    """Register the ``/runs`` NiceGUI route."""
    eff_runs_root = runs_root or Path("data/runs")
    eff_logs_dir = logs_dir or Path("logs/runs")
    eff_presets_dir = presets_dir or DEFAULT_PRESETS_DIR
    manager = RunJobManager(eff_logs_dir)

    @ui.page("/runs")
    def _runs_page() -> None:
        apply_viewer_theme()
        render_top_nav("/runs", "Run Launcher & Queue")

        presets = (
            sorted(p.stem for p in eff_presets_dir.glob("*.toml") if not p.name.startswith("_"))
            if eff_presets_dir.is_dir()
            else []
        )
        with ui.column().classes("w-full max-w-6xl mx-auto p-4 gap-4"):
            with ui.card().classes("viewer-card w-full p-4"):
                ui.label("Launch Run").classes("text-subtitle1 font-bold mb-2")
                with ui.row().classes("w-full items-center gap-3"):
                    preset_sel = ui.select(
                        presets,
                        value=presets[0] if presets else None,
                        label="Preset",
                    ).classes("w-72")
                    mode_sel = ui.select(
                        ["quick", "full", "optimize"],
                        value="quick",
                        label="Mode",
                    ).classes("w-40")
                    resume_in = ui.input("Resume Run ID (optional)").classes("w-72")
                    launch_status = ui.label("").classes("text-caption")

                    async def _on_launch() -> None:
                        if not preset_sel.value:
                            launch_status.text = "Select a preset first."
                            return
                        try:
                            rec = await run.io_bound(
                                lambda: manager.start_job(
                                    preset_name=str(preset_sel.value),
                                    mode=str(mode_sel.value or "full"),
                                    run_id=(
                                        str(resume_in.value).strip()
                                        if resume_in.value and str(resume_in.value).strip()
                                        else None
                                    ),
                                )
                            )
                            launch_status.text = f"Started {rec.job_id} (run_id={rec.run_id})"
                        except ValueError as exc:
                            launch_status.text = str(exc)
                        await _refresh()

                    ui.button("Start Run", icon="play_arrow", on_click=_on_launch).props(
                        "dense no-caps color=primary"
                    )

            jobs_box = ui.column().classes("w-full gap-2")
            disk_box = ui.column().classes("w-full gap-2")
            log_view = ui.code("").classes("w-full max-h-64 overflow-auto")

            async def _refresh() -> None:
                jobs = await run.io_bound(manager.poll_all)
                disk_runs = await run.io_bound(list_disk_runs, eff_runs_root)
                jobs_box.clear()
                with jobs_box:
                    ui.label("Active & Recent Jobs").classes("text-subtitle2 font-bold")
                    for job in jobs:
                        with ui.row().classes("items-center gap-3 w-full"):
                            ui.label(
                                f"{job.job_id} | {job.preset_name} | {job.mode} | {job.status}"
                            ).classes("text-caption font-mono")
                            if job.status == "running":
                                ui.button(
                                    "Cancel",
                                    on_click=lambda _e, jid=job.job_id: manager.cancel(jid),
                                ).props("dense outline no-caps color=negative")
                            ui.button(
                                "Tail Log",
                                on_click=lambda _e, jid=job.job_id: log_view.set_content(
                                    manager.tail_log(jid)
                                ),
                            ).props("dense flat no-caps")
                            ui.button(
                                "Open in Results",
                                on_click=lambda _e, rid=job.run_id: ui.navigate.to(
                                    f"/results?run_dir={eff_runs_root / rid}"
                                ),
                            ).props("dense flat no-caps color=primary")

                disk_box.clear()
                with disk_box:
                    ui.label("Disk Runs").classes("text-subtitle2 font-bold")
                    for item in disk_runs:
                        with ui.row().classes("items-center gap-3"):
                            ui.label(
                                f"{item['run_id']} (summary={item['has_summary']})"
                            ).classes("text-caption font-mono")
                            ui.button(
                                "Open in Results",
                                on_click=lambda _e, rdir=item["run_dir"]: ui.navigate.to(
                                    f"/results?run_dir={rdir}"
                                ),
                            ).props("dense flat no-caps color=primary")

            ui.timer(1.5, _refresh)
            ui.timer(0.1, _refresh, once=True)


__all__ = ["register_runs_page"]
