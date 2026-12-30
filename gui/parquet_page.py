"""Standalone /parquet file browser and read-only content viewer page."""

from __future__ import annotations

from nicegui import run, ui

from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.ui_helpers import render_empty_state
from gui.parquet_viewer.loader import (
    DEFAULT_MAX_BROWSE_ENTRIES,
    browse_directory,
    build_allowed_roots,
    format_file_size,
)
from gui.parquet_viewer.models import ParquetBrowseResult, ParquetRoot
from gui.parquet_viewer.panel import ParquetViewerPanel
from gui.settings import GuiSettings


def _find_root_for_key(roots: list[ParquetRoot], key: str | None) -> ParquetRoot | None:
    if not roots:
        return None
    if key:
        for r in roots:
            if r.category == key:
                return r
    for r in roots:
        if r.exists:
            return r
    return roots[0]


def register_parquet_page(settings: GuiSettings) -> None:
    """Register the read-only, Postgres-independent /parquet browser page."""

    @ui.page("/parquet")
    def parquet_page(path: str | None = None) -> None:
        apply_viewer_theme()
        render_top_nav("/parquet", "Parquet File Viewer")

        roots = build_allowed_roots(settings)
        selected_root: list[ParquetRoot | None] = [_find_root_for_key(roots, None)]
        current_dir: list[str | None] = [None]
        browse_query: list[str] = [""]
        browse_generation: list[int] = [0]

        panel: ParquetViewerPanel
        browser_list: ui.column
        dir_label: ui.label
        browse_count_label: ui.label
        up_btn: ui.button
        browse_spinner: ui.spinner
        path_input: ui.input

        def _render_browse_result(result: ParquetBrowseResult) -> None:
            current_dir[0] = result.current_dir
            dir_label.set_text(
                f"{result.root.label} / {result.relative_dir}"
                if result.relative_dir
                else result.root.label
            )
            up_btn.set_enabled(result.parent_dir is not None)
            if result.truncated:
                browse_count_label.set_text(
                    f"Showing {len(result.entries)} of {result.total_matched:,} matches"
                )
            else:
                browse_count_label.set_text(f"{result.total_matched:,} items")

            browser_list.clear()
            with browser_list:
                if result.error:
                    render_empty_state(
                        "folder_off",
                        "Cannot Browse Root",
                        result.error,
                        tone="amber",
                    )
                    return
                if not result.entries:
                    render_empty_state(
                        "folder_open",
                        "No Matches",
                        "No subdirectories or .parquet files matched your filter.",
                        tone="slate",
                    )
                    return

                for entry in result.entries:
                    if entry.is_dir:
                        with ui.row().classes(
                            "w-full items-center gap-2 px-2 py-1.5 rounded cursor-pointer hover:bg-white/5"
                        ).on(
                            "click",
                            lambda _, p=entry.path: ui.timer(
                                0.01,
                                lambda target=p: refresh_browser(target_dir=target),
                                once=True,
                            ),
                        ):
                            ui.icon("folder", size="18px").style(
                                "color: var(--accent-cyan);"
                            )
                            ui.label(entry.name).classes(
                                "text-caption font-mono truncate flex-1"
                            ).style("color: var(--text-primary);")
                    else:
                        with ui.row().classes(
                            "w-full items-center gap-2 px-2 py-1.5 rounded cursor-pointer hover:bg-white/5"
                        ).on(
                            "click",
                            lambda _, p=entry.path: ui.timer(
                                0.01,
                                lambda target=p: open_file_path(target),
                                once=True,
                            ),
                        ):
                            ui.icon("description", size="18px").style(
                                "color: var(--accent-teal);"
                            )
                            ui.label(entry.name).classes(
                                "text-caption font-mono truncate flex-1"
                            ).style("color: var(--text-primary);")
                            ui.label(format_file_size(entry.size_bytes)).classes(
                                "text-caption font-mono tabular-nums"
                            ).style("color: var(--text-muted);")

        async def refresh_browser(
            *,
            target_dir: str | None = None,
            reset_dir: bool = False,
        ) -> None:
            root = selected_root[0]
            if root is None:
                browser_list.clear()
                with browser_list:
                    render_empty_state(
                        "folder_off",
                        "No Roots Configured",
                        "Configure catalog, raw data, summary, or events directories in env/config.toml or CLI args.",
                        tone="amber",
                    )
                return

            browse_generation[0] += 1
            gen = browse_generation[0]
            browse_spinner.set_visibility(True)
            resolved_target = None if reset_dir else (target_dir if target_dir is not None else current_dir[0])
            try:
                result = await run.io_bound(
                    browse_directory,
                    root,
                    target_dir=resolved_target,
                    query=browse_query[0],
                    max_entries=DEFAULT_MAX_BROWSE_ENTRIES,
                )
                if gen != browse_generation[0]:
                    return
                _render_browse_result(result)
            except Exception as exc:
                if gen != browse_generation[0]:
                    return
                browser_list.clear()
                with browser_list:
                    render_empty_state(
                        "error_outline",
                        "Browse Error",
                        str(exc),
                        tone="rose",
                    )
            finally:
                if gen == browse_generation[0]:
                    browse_spinner.set_visibility(False)

        async def open_file_path(raw_path: str) -> None:
            cleaned = raw_path.strip()
            if not cleaned:
                return
            path_input.value = cleaned
            path_input.update()
            await panel.load_path(cleaned, reset_page=True)

        async def _go_up() -> None:
            root = selected_root[0]
            cur = current_dir[0]
            if root is None or not cur:
                return
            result = await run.io_bound(
                browse_directory,
                root,
                target_dir=cur,
                query="",
                max_entries=1,
            )
            if result.parent_dir is not None:
                await refresh_browser(target_dir=result.parent_dir)

        with ui.column().classes("w-full gap-3 p-3"):
            # Direct path bar
            with ui.card().classes("viewer-card stagger-1 w-full p-2.5"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    path_input = (
                        ui.input(
                            placeholder="Enter allow-listed .parquet path… (Enter to open)",
                            value=path or "",
                        )
                        .props("dense outlined clearable")
                        .classes("flex-1 min-w-[260px] font-mono")
                    )
                    path_input.on(
                        "keydown.enter",
                        lambda _: ui.timer(
                            0.01,
                            lambda: open_file_path(path_input.value or ""),
                            once=True,
                        ),
                    )
                    ui.button(
                        "Open",
                        icon="folder_open",
                        on_click=lambda: ui.timer(
                            0.01,
                            lambda: open_file_path(path_input.value or ""),
                            once=True,
                        ),
                    ).props("dense no-caps color=primary").classes("btn-icon-left")

            # Main split: browser sidebar + viewer panel
            with ui.row().classes("w-full items-start gap-3 no-wrap"):
                with ui.card().classes(
                    "viewer-card stagger-2 w-[320px] min-w-[260px] max-w-[360px] p-2.5 gap-2"
                ):
                    root_options = {
                        r.category: f"{r.label}{'' if r.exists else ' (missing)'}"
                        for r in roots
                    }
                    with ui.row().classes("top-toolbar w-full items-center gap-2"):
                        ui.select(
                            options=root_options,
                            value=selected_root[0].category if selected_root[0] else None,
                            label="Category",
                            on_change=lambda e: (
                                selected_root.__setitem__(
                                    0, _find_root_for_key(roots, str(e.value or ""))
                                ),
                                current_dir.__setitem__(0, None),
                                ui.timer(
                                    0.01,
                                    lambda: refresh_browser(reset_dir=True),
                                    once=True,
                                ),
                            ),
                        ).props("dense outlined stack-label options-dense").classes(
                            "flex-1"
                        )
                        browse_spinner = ui.spinner(size="sm", color="primary")
                        browse_spinner.set_visibility(False)

                    with ui.row().classes("w-full items-center gap-1"):
                        up_btn = ui.button(
                            icon="arrow_upward",
                            on_click=_go_up,
                        ).props('dense flat round size=sm aria-label="Parent directory"')
                        up_btn.disable()
                        dir_label = ui.label("").classes(
                            "text-caption font-mono truncate flex-1"
                        ).style("color: var(--text-secondary);")

                    search_box = (
                        ui.input(
                            placeholder="Filter name / symbol… (Enter)",
                            value="",
                        )
                        .props("dense outlined clearable")
                        .classes("w-full font-mono")
                    )
                    search_box.on(
                        "keydown.enter",
                        lambda _: (
                            browse_query.__setitem__(0, search_box.value or ""),
                            ui.timer(0.01, refresh_browser, once=True),
                        ),
                    )
                    search_box.on(
                        "clear",
                        lambda _: (
                            browse_query.__setitem__(0, ""),
                            ui.timer(0.01, refresh_browser, once=True),
                        ),
                    )

                    browse_count_label = ui.label("").classes(
                        "text-caption font-mono tabular-nums"
                    ).style("color: var(--text-muted);")

                    browser_list = ui.column().classes(
                        "w-full gap-0.5 max-h-[60vh] overflow-y-auto inset-well p-1"
                    )

                with ui.column().classes("flex-1 min-w-0 stagger-3"):
                    panel = ParquetViewerPanel(
                        settings,
                        show_open_in_page_link=False,
                        table_max_height="60vh",
                    )

        ui.timer(0.05, lambda: refresh_browser(reset_dir=True), once=True)
        if path and path.strip():
            initial_path = path.strip()
            ui.timer(0.08, lambda p=initial_path: open_file_path(p), once=True)
