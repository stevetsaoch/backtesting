"""NiceGUI ``/studio/presets`` 6-tab editor with live TOML split-pane."""

from __future__ import annotations

from pathlib import Path

from nicegui import ui

from gui.components.nav import (
    apply_viewer_theme,
    render_studio_subnav,
    render_top_nav,
)
from gui.settings import GuiSettings
from gui.studio.preset_state import PresetStudioState, SHARED_SCREENER_DRAFT
from preset.schemas import OptimizationSpec, SizingAndRiskSpec, WalkForwardSpec


def register_preset_studio_page(
    *,
    presets_dir: Path | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/presets`` NiceGUI route."""
    del settings

    @ui.page("/studio/presets")
    def _preset_studio_page() -> None:
        apply_viewer_theme()
        render_top_nav("/studio/presets", "Preset Studio")
        render_studio_subnav("/studio/presets")

        state = PresetStudioState(presets_dir=presets_dir)
        draft = SHARED_SCREENER_DRAFT.pop()
        if draft is not None:
            state.attach_screener_spec(draft)

        show_toml = {"open": True}
        with ui.column().classes("w-full gap-3 p-3"):
            with ui.card().classes("viewer-card top-toolbar w-full p-3 gap-2"):
                with ui.row().classes("w-full items-center gap-2"):
                    preset_select = ui.select(
                        options=state.list_presets(),
                        label="Preset",
                    ).classes("w-60")
                    name_input = ui.input("Name", value=state.spec.name).classes("w-52")
                    status_label = ui.label("").classes("text-caption")
                    trials_label = ui.label(
                        f"Est. trials: {state.estimate_trial_count()}"
                    ).classes("text-caption text-teal-4")

                with ui.row().classes("w-full items-center gap-2"):
                    save_btn = ui.button("Save Preset", icon="save").props("dense no-caps color=primary")
                    launch_btn = ui.button(
                        "Send to Run Launcher",
                        icon="play_arrow",
                        on_click=lambda: ui.navigate.to("/runs"),
                    ).props("dense no-caps color=secondary")

                    def _refresh_status() -> None:
                        trials_label.text = f"Est. trials: {state.estimate_trial_count()}"
                        if state.is_valid:
                            status_label.text = "Valid"
                            save_btn.enable()
                            launch_btn.enable()
                        else:
                            status_label.text = "Invalid: " + " | ".join(state.errors)
                            save_btn.disable()
                            launch_btn.disable()

                    def _on_new() -> None:
                        state.new_preset(str(name_input.value or "new_preset").strip())
                        toml_editor.value = state.toml_text
                        _refresh_status()

                    def _on_clone() -> None:
                        state.clone_preset(f"{state.spec.name}_copy")
                        name_input.value = state.spec.name
                        toml_editor.value = state.toml_text
                        _refresh_status()

                    def _on_load() -> None:
                        if not preset_select.value:
                            return
                        state.load_preset(str(preset_select.value))
                        name_input.value = state.spec.name
                        toml_editor.value = state.toml_text
                        _refresh_status()

                    def _on_save() -> None:
                        try:
                            path = state.save_preset(str(name_input.value or state.spec.name))
                            preset_select.options = state.list_presets()
                            preset_select.update()
                            ui.notify(f"Saved {path.name}", type="positive")
                        except ValueError as exc:
                            ui.notify(str(exc), type="negative")
                        _refresh_status()

                    def _on_delete() -> None:
                        if preset_select.value and state.delete_preset(str(preset_select.value)):
                            preset_select.options = state.list_presets()
                            preset_select.value = None
                            preset_select.update()
                            ui.notify("Deleted preset", type="info")

                    def _toggle_toml() -> None:
                        show_toml["open"] = not show_toml["open"]
                        toml_pane.set_visibility(show_toml["open"])

                    ui.button("New", on_click=_on_new).props("dense outline no-caps")
                    ui.button("Clone", on_click=_on_clone).props("dense outline no-caps")
                    ui.button("Load", on_click=_on_load).props("dense outline no-caps")
                    save_btn.on_click(_on_save)
                    ui.button("Delete", on_click=_on_delete).props("dense outline no-caps color=negative")
                    ui.button("Toggle TOML", on_click=_toggle_toml).props("dense flat no-caps")

            with ui.row().classes("w-full no-wrap gap-3"):
                with ui.card().classes("viewer-card flex-1 p-3"):
                    with ui.tabs().classes("w-full") as tabs:
                        t_uni = ui.tab("Universe & Feeds")
                        t_ind = ui.tab("Indicators")
                        t_wl = ui.tab("Watchlist & Cadence")
                        t_sig = ui.tab("Signals & Scoring")
                        t_risk = ui.tab("Sizing & Risk")
                        t_wf = ui.tab("Walk-Forward & Opt")

                    with ui.tab_panels(tabs, value=t_uni).classes("w-full bg-transparent"):
                        with ui.tab_panel(t_uni):
                            pf = state.spec.universe.prefilter
                            ui.label(
                                f"Pre-filter attached: {pf is not None and pf.enabled}"
                            ).classes("text-body2")
                            ui.label(
                                f"Feeds: {len(state.spec.catalog_feeds)}"
                            ).classes("text-caption text-grey-5")

                        with ui.tab_panel(t_ind):
                            for ind in state.spec.indicators:
                                ui.label(f"{ind.id} → {ind.plugin_name}").classes("text-body2")

                        with ui.tab_panel(t_wl):
                            ui.label(
                                f"Cadence: {state.spec.watchlist.cadence.mode}"
                            ).classes("text-body2")
                            for rule in state.spec.watchlist.rules:
                                ui.label(
                                    f"{rule.column} {rule.operator} {rule.threshold}"
                                ).classes("text-caption")

                        with ui.tab_panel(t_sig):
                            for sig in state.spec.signals:
                                ui.label(f"{sig.id} → {sig.plugin_name}").classes("text-body2")
                            ui.label(
                                f"Normalization: {state.spec.scoring.normalization} | "
                                f"Aggregation: {state.spec.scoring.aggregation}"
                            ).classes("text-caption text-grey-5")

                        with ui.tab_panel(t_risk):
                            risk = state.spec.sizing_and_risk
                            bal_in = ui.number(
                                "Starting Balance",
                                value=float(risk.starting_balance),
                            )
                            risk_in = ui.number(
                                "Intraday Risk Ratio",
                                value=float(risk.intraday_risk_ratio),
                                step=0.005,
                            )

                            def _apply_risk() -> None:
                                updated_risk = SizingAndRiskSpec.model_validate(
                                    {
                                        **state.spec.sizing_and_risk.model_dump(),
                                        "starting_balance": bal_in.value or 100000,
                                        "intraday_risk_ratio": risk_in.value or 0.02,
                                    }
                                )
                                state.update_spec(
                                    state.spec.model_copy(
                                        update={"sizing_and_risk": updated_risk}
                                    )
                                )
                                toml_editor.value = state.toml_text
                                _refresh_status()

                            ui.button("Apply Risk", on_click=_apply_risk).props("dense no-caps")

                        with ui.tab_panel(t_wf):
                            wf = state.spec.walk_forward
                            opt = state.spec.optimization
                            train_in = ui.number("Train Days", value=wf.train_days, step=1)
                            opt_en = ui.checkbox("Enable Optimization", value=opt.enabled)
                            n_trials_in = ui.number("Trials", value=opt.n_trials, step=1)

                            def _apply_wf() -> None:
                                new_wf = WalkForwardSpec.model_validate(
                                    {
                                        **state.spec.walk_forward.model_dump(),
                                        "train_days": int(train_in.value or 60),
                                    }
                                )
                                new_opt = OptimizationSpec.model_validate(
                                    {
                                        **state.spec.optimization.model_dump(),
                                        "enabled": bool(opt_en.value),
                                        "n_trials": max(1, int(n_trials_in.value or 50)),
                                    }
                                )
                                state.update_spec(
                                    state.spec.model_copy(
                                        update={
                                            "walk_forward": new_wf,
                                            "optimization": new_opt,
                                        }
                                    )
                                )
                                toml_editor.value = state.toml_text
                                _refresh_status()

                            ui.button("Apply WF/Opt", on_click=_apply_wf).props("dense no-caps")

                with ui.card().classes("viewer-card w-[460px] p-3 gap-2") as toml_pane:
                    toml_editor = ui.textarea(
                        "Live TOML (v2 PresetSpec)",
                        value=state.toml_text,
                    ).classes("w-full font-mono").props("rows=22 outlined")

                    def _apply_toml() -> None:
                        state.apply_toml_text(str(toml_editor.value or ""))
                        name_input.value = state.spec.name
                        _refresh_status()

                    ui.button("Apply TOML", on_click=_apply_toml).props("dense outline no-caps")

            _refresh_status()


__all__ = ["register_preset_studio_page"]
