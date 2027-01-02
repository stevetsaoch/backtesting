"""NiceGUI ``/studio/presets`` reactive 6-tab editor with live TOML split-pane."""

from __future__ import annotations

import datetime
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, cast

from nicegui import run, ui

from candidate.scoring import MultiFactorScoringSpec, NormalizationMode, ScoringAggregation
from gui.components.nav import (
    apply_viewer_theme,
    render_studio_subnav,
    render_top_nav,
)
from gui.settings import GuiSettings
from gui.studio.indicator_drawer import (
    IndicatorWorkbench,
    IndicatorWorkbenchCallbacks,
    IndicatorWorkbenchContext,
)
from gui.studio.preset_state import (
    PresetStudioState,
    SCREENER_DRAFT_STORE,
    SHARED_SCREENER_DRAFT,
)
from gui.studio.signal_drawer import (
    SignalWorkbench,
    SignalWorkbenchCallbacks,
    SignalWorkbenchContext,
)
from indicator.plugins.registry import (
    IndicatorPluginSummary,
    list_indicator_plugin_metadata,
)
from indicator.runtime import IndicatorBinding
from market_data.summary.screener_models import ScreenerFilterSpec
from oos.schemas import OOSSelectionConfig, OOSSelectorName
from preset.schemas import (
    FeedSubscriptionSpec,
    OptimizationSpec,
    QuickTestSpec,
    SizingAndRiskSpec,
    WalkForwardSpec,
)
from trading_signal.contract import (
    SignalBindingSpec,
    SignalPluginSummary,
    SignalRole,
    list_signal_plugin_metadata,
)
from trading_signal.plugins.registry import discover_signal_plugins
from watchlist.schemas import (
    WatchlistCadenceMode,
    WatchlistCadenceSpec,
    WatchlistOperator,
    WatchlistRule,
)

_FEED_KINDS: tuple[Literal["bar", "quote_tick", "trade_tick"], ...] = (
    "bar",
    "quote_tick",
    "trade_tick",
)
_CADENCE_MODES: tuple[WatchlistCadenceMode, ...] = (
    "fixed_time",
    "periodic_bar",
    "continuous",
)
_WL_OPERATORS: tuple[WatchlistOperator, ...] = (
    "lt",
    "le",
    "gt",
    "ge",
    "eq",
    "ne",
    "between",
    "percentile_gte",
    "percentile_lte",
    "top_n",
)
_NORM_MODES: tuple[NormalizationMode, ...] = ("percentile", "zscore", "raw")
_AGG_MODES: tuple[ScoringAggregation, ...] = ("weighted_sum", "min", "max", "average")
_SIGNAL_ROLES: tuple[SignalRole, ...] = ("entry", "exit", "both")
_OOS_SELECTORS: tuple[OOSSelectorName, ...] = ("plateau_risk", "composite", "sharpe")
_SAMPLERS: tuple[Literal["optuna_tpe", "random", "grid"], ...] = (
    "optuna_tpe",
    "random",
    "grid",
)
_OBJECTIVES: tuple[
    Literal["plateau_risk", "sharpe", "dsr", "calmar", "composite"], ...
] = ("plateau_risk", "sharpe", "dsr", "calmar", "composite")


def resolve_screener_draft(draft_id: str | None) -> ScreenerFilterSpec | None:
    """Resolve a `/summary` screener handoff draft by token with legacy fallback."""
    if draft_id and draft_id.strip():
        spec = SCREENER_DRAFT_STORE.pop(draft_id.strip())
        if spec is not None:
            return spec
    return SHARED_SCREENER_DRAFT.pop()


def _parse_csv_tokens(raw: str) -> tuple[str, ...]:
    return tuple(tok.strip() for tok in raw.split(",") if tok.strip())


def _parse_time_str(raw: str, fallback: datetime.time) -> datetime.time:
    text = raw.strip()
    if not text:
        return fallback
    return datetime.time.fromisoformat(text)


def _parse_date_str(raw: str) -> datetime.date | None:
    text = raw.strip()
    if not text:
        return None
    return datetime.date.fromisoformat(text)


def _parse_json_dict(raw: str, label: str) -> dict[str, Any]:
    parsed = json.loads(raw or "{}")
    if not isinstance(parsed, dict):
        raise ValueError(f"{label} must be a JSON object.")
    return parsed


def _parse_decimal(raw: object, fallback: Decimal) -> Decimal:
    if raw is None or str(raw).strip() == "":
        return fallback
    try:
        return Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal value: {raw!r}") from exc


def _load_studio_plugin_metadata() -> tuple[
    tuple[IndicatorPluginSummary, ...],
    tuple[SignalPluginSummary, ...],
]:
    ind_meta = list_indicator_plugin_metadata()
    discover_signal_plugins()
    sig_meta = list_signal_plugin_metadata()
    return ind_meta, sig_meta


def register_preset_studio_page(
    *,
    presets_dir: Path | None = None,
    settings: GuiSettings | None = None,
) -> None:
    """Register the ``/studio/presets`` NiceGUI route."""

    @ui.page("/studio/presets")
    def _preset_studio_page(draft_id: str | None = None) -> None:
        apply_viewer_theme()
        render_top_nav("/studio/presets", "Preset Studio")
        render_studio_subnav("/studio/presets")

        state = PresetStudioState(presets_dir=presets_dir)
        draft = resolve_screener_draft(draft_id)
        if draft is not None:
            state.attach_screener_spec(draft)

        ind_meta_cache: dict[str, IndicatorPluginSummary] = {}
        sig_meta_cache: dict[str, SignalPluginSummary] = {}
        show_toml = {"open": True}
        busy_flag = {"active": False}

        def _refresh_all_tabs() -> None:
            _tab_universe.refresh()
            _tab_indicators.refresh()
            _tab_watchlist.refresh()
            _tab_signals.refresh()
            _tab_risk.refresh()
            _tab_wf.refresh()

        def _sync_views(*, update_toml: bool = True) -> None:
            name_input.value = state.spec.name
            desc_input.value = state.spec.description
            if update_toml:
                toml_editor.value = state.toml_text
            trials_label.text = f"Est. trials: {state.estimate_trial_count()}"
            if state.is_valid:
                status_badge.text = "Valid"
                status_badge.props("color=teal-7")
                errors_box.set_visibility(False)
                save_btn.enable()
                launch_btn.enable()
            else:
                status_badge.text = f"Invalid ({len(state.errors)})"
                status_badge.props("color=negative")
                errors_label.text = "\n".join(state.errors)
                errors_box.set_visibility(True)
                save_btn.disable()
                launch_btn.disable()
            _refresh_all_tabs()

        def _set_busy(active: bool) -> None:
            busy_flag["active"] = active
            busy_spinner.set_visibility(active)

        with ui.column().classes("w-full gap-3 p-3"):
            with ui.card().classes("viewer-card top-toolbar w-full p-3 gap-2"):
                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    preset_select = ui.select(
                        options=[],
                        label="Preset",
                    ).classes("w-60").props("dense outlined")
                    name_input = ui.input("Name", value=state.spec.name).classes(
                        "w-48"
                    ).props("dense outlined")
                    desc_input = ui.input(
                        "Description", value=state.spec.description
                    ).classes("flex-1 min-w-[200px]").props("dense outlined")
                    status_badge = ui.badge("Valid", color="teal-7")
                    trials_label = ui.label(
                        f"Est. trials: {state.estimate_trial_count()}"
                    ).classes("kpi-card text-caption font-mono text-teal-4")
                    busy_spinner = ui.spinner(size="sm")
                    busy_spinner.set_visibility(False)

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    save_btn = ui.button("Save Preset", icon="save").props(
                        "dense no-caps color=primary"
                    )
                    launch_btn = ui.button(
                        "Send to Run Launcher",
                        icon="play_arrow",
                        on_click=lambda: ui.navigate.to("/runs"),
                    ).props("dense no-caps color=secondary")

                    def _on_meta_change() -> None:
                        updated = state.spec.model_copy(
                            update={
                                "name": str(name_input.value or state.spec.name).strip()
                                or state.spec.name,
                                "description": str(desc_input.value or ""),
                            }
                        )
                        state.update_spec(updated)
                        toml_editor.value = state.toml_text
                        trials_label.text = f"Est. trials: {state.estimate_trial_count()}"

                    def _on_new() -> None:
                        state.new_preset(str(name_input.value or "new_preset").strip())
                        _sync_views()

                    def _on_clone() -> None:
                        state.clone_preset(f"{state.spec.name}_copy")
                        _sync_views()

                    async def _on_load() -> None:
                        if not preset_select.value:
                            return
                        _set_busy(True)
                        try:
                            await run.io_bound(state.load_preset, str(preset_select.value))
                            _sync_views()
                        except (OSError, ValueError) as exc:
                            ui.notify(f"Load failed: {exc}", type="negative")
                        finally:
                            _set_busy(False)

                    async def _on_save() -> None:
                        _set_busy(True)
                        try:
                            stem = str(name_input.value or state.spec.name).strip()
                            state.update_spec(
                                state.spec.model_copy(
                                    update={
                                        "name": stem or state.spec.name,
                                        "description": str(desc_input.value or ""),
                                    }
                                )
                            )
                            path = await run.io_bound(state.save_preset, stem)
                            names = await run.io_bound(state.list_presets)
                            preset_select.options = names
                            preset_select.update()
                            ui.notify(f"Saved {path.name}", type="positive")
                        except (OSError, ValueError) as exc:
                            ui.notify(str(exc), type="negative")
                        finally:
                            _set_busy(False)
                        _sync_views()

                    async def _on_delete() -> None:
                        if not preset_select.value:
                            return
                        _set_busy(True)
                        try:
                            deleted = await run.io_bound(
                                state.delete_preset, str(preset_select.value)
                            )
                            if deleted:
                                names = await run.io_bound(state.list_presets)
                                preset_select.options = names
                                preset_select.value = None
                                preset_select.update()
                                ui.notify("Deleted preset", type="info")
                        finally:
                            _set_busy(False)

                    def _toggle_toml() -> None:
                        show_toml["open"] = not show_toml["open"]
                        toml_pane.set_visibility(show_toml["open"])

                    ui.button("New", on_click=_on_new).props("dense outline no-caps")
                    ui.button("Clone", on_click=_on_clone).props("dense outline no-caps")
                    ui.button("Load", on_click=_on_load).props("dense outline no-caps")
                    save_btn.on_click(_on_save)
                    ui.button("Delete", on_click=_on_delete).props(
                        "dense outline no-caps color=negative"
                    )
                    ui.button("Toggle TOML", on_click=_toggle_toml).props(
                        "dense flat no-caps"
                    )
                    ui.button("Apply Header", on_click=_on_meta_change).props(
                        "dense flat no-caps"
                    )

                with ui.expansion("Validation Errors", icon="error").classes(
                    "w-full inset-well text-negative"
                ) as errors_box:
                    errors_label = ui.label("").classes("text-caption font-mono whitespace-pre-wrap")
                errors_box.set_visibility(False)

            async def _refresh_plugin_metadata() -> None:
                ind_meta, sig_meta = await run.io_bound(_load_studio_plugin_metadata)
                ind_meta_cache.clear()
                ind_meta_cache.update({m.name: m for m in ind_meta})
                sig_meta_cache.clear()
                sig_meta_cache.update({m.name: m for m in sig_meta})
                _refresh_all_tabs()

            async def _load_initial_state() -> None:
                names = await run.io_bound(state.list_presets)
                preset_select.options = names
                preset_select.update()
                await _refresh_plugin_metadata()

            def _open_indicator_drawer() -> None:
                def _on_saved(_: tuple[str, ...]) -> None:
                    ui.timer(0.05, _refresh_plugin_metadata, once=True)

                def _on_bind(binding: IndicatorBinding) -> None:
                    state.upsert_indicator(binding)
                    _sync_views()
                    ui.notify(f"Attached indicator {binding.id}", type="positive")

                wb = IndicatorWorkbench(
                    settings=settings,
                    callbacks=IndicatorWorkbenchCallbacks(
                        on_saved=_on_saved,
                        on_add_to_preset=_on_bind,
                    ),
                    context=IndicatorWorkbenchContext(
                        active_bindings=state.spec.indicators,
                    ),
                )
                wb.open_drawer().open()

            def _open_signal_drawer() -> None:
                def _on_saved(_: tuple[str, ...]) -> None:
                    ui.timer(0.05, _refresh_plugin_metadata, once=True)

                def _on_bind(binding: SignalBindingSpec) -> None:
                    state.upsert_signal(binding)
                    _sync_views()
                    ui.notify(f"Attached signal {binding.id}", type="positive")

                swb = SignalWorkbench(
                    settings=settings,
                    callbacks=SignalWorkbenchCallbacks(
                        on_saved=_on_saved,
                        on_add_to_preset=_on_bind,
                    ),
                    context=SignalWorkbenchContext(
                        indicator_bindings=state.spec.indicators,
                        watchlist_spec=state.spec.watchlist,
                    ),
                )
                swb.open_drawer().open()

            with ui.row().classes("w-full no-wrap gap-3"):
                with ui.card().classes("viewer-card flex-1 p-3"):
                    with ui.tabs().classes("w-full") as tabs:
                        t_uni = ui.tab("Universe & Feeds")
                        t_ind = ui.tab("Indicators & Fields")
                        t_wl = ui.tab("Watchlist & Cadence")
                        t_sig = ui.tab("Signals & Scoring")
                        t_risk = ui.tab("Sizing & Risk")
                        t_wf = ui.tab("Walk-Forward & Opt")

                    with ui.tab_panels(tabs, value=t_uni).classes("w-full bg-transparent"):
                        @ui.refreshable
                        def _tab_universe() -> None:
                            uni = state.spec.universe
                            with ui.column().classes("w-full gap-3"):
                                with ui.row().classes("w-full items-center gap-2"):
                                    sym_in = ui.input(
                                        "Symbols (comma-separated)",
                                        value=", ".join(uni.symbols),
                                    ).classes("flex-1").props("dense outlined")
                                    ex_in = ui.input(
                                        "Exchanges (comma-separated)",
                                        value=", ".join(uni.exchanges),
                                    ).classes("w-56").props("dense outlined")

                                    def _apply_uni() -> None:
                                        state.update_universe(
                                            symbols=_parse_csv_tokens(str(sym_in.value or "")),
                                            exchanges=_parse_csv_tokens(str(ex_in.value or "")),
                                        )
                                        _sync_views()

                                    ui.button("Apply Universe", on_click=_apply_uni).props(
                                        "dense no-caps color=primary"
                                    )

                                with ui.card().classes("inset-well w-full p-2 gap-1"):
                                    pf = uni.prefilter
                                    with ui.row().classes("w-full items-center justify-between"):
                                        ui.label(
                                            f"Pre-filter: {'Enabled' if (pf and pf.enabled) else 'None / Disabled'}"
                                        ).classes("text-body2 font-medium")
                                        with ui.row().classes("items-center gap-2"):
                                            ui.link("Open /summary Screener", "/summary").classes(
                                                "text-xs text-teal-4"
                                            )
                                            if pf is not None:
                                                def _toggle_pf() -> None:
                                                    state.update_universe(
                                                        prefilter=pf.model_copy(
                                                            update={"enabled": not pf.enabled}
                                                        )
                                                    )
                                                    _sync_views()

                                                def _clear_pf() -> None:
                                                    state.update_universe(prefilter=None)
                                                    _sync_views()

                                                ui.button(
                                                    "Disable" if pf.enabled else "Enable",
                                                    on_click=_toggle_pf,
                                                ).props("dense flat no-caps")
                                                ui.button(
                                                    "Clear",
                                                    on_click=_clear_pf,
                                                ).props("dense flat no-caps color=negative")
                                    if pf is not None:
                                        ui.label(
                                            f"timeframe={pf.spec.timeframe} | "
                                            f"lookback={pf.lookback.value} {pf.lookback.unit}"
                                        ).classes("text-caption font-mono text-grey-5")

                                ui.label(
                                    f"Catalog Feeds ({len(state.spec.catalog_feeds)})"
                                ).classes("text-subtitle2 font-medium")
                                for idx, feed in enumerate(state.spec.catalog_feeds):
                                    with ui.row().classes("w-full items-center justify-between inset-well px-2 py-1"):
                                        ui.label(
                                            f"{feed.kind} | tf={feed.timeframe or '-'} | "
                                            f"price={feed.price_type} | warmup={feed.warmup_days}d"
                                        ).classes("text-caption font-mono")
                                        ui.button(
                                            icon="delete",
                                            on_click=lambda _, i=idx: (
                                                state.remove_catalog_feed(i),
                                                _sync_views(),
                                            ),
                                        ).props("flat dense round size=sm color=negative")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    f_kind = ui.select(
                                        options=list(_FEED_KINDS),
                                        value="bar",
                                        label="Kind",
                                    ).classes("w-32").props("dense outlined")
                                    f_tf = ui.input("Timeframe", value="1-MINUTE").classes(
                                        "w-32"
                                    ).props("dense outlined")
                                    f_price = ui.input("Price Type", value="LAST").classes(
                                        "w-28"
                                    ).props("dense outlined")
                                    f_warm = ui.number("Warmup Days", value=5, min=0).classes(
                                        "w-28"
                                    ).props("dense outlined")

                                    def _add_feed() -> None:
                                        kind_val = cast(
                                            Literal["bar", "quote_tick", "trade_tick"],
                                            str(f_kind.value or "bar"),
                                        )
                                        state.add_catalog_feed(
                                            FeedSubscriptionSpec(
                                                kind=kind_val,
                                                timeframe=str(f_tf.value or "").strip() or None,
                                                price_type=str(f_price.value or "LAST").strip(),
                                                warmup_days=max(0, int(f_warm.value or 0)),
                                            )
                                        )
                                        _sync_views()

                                    ui.button("Add Feed", icon="add", on_click=_add_feed).props(
                                        "dense outline no-caps"
                                    )

                        with ui.tab_panel(t_uni):
                            _tab_universe()

                        @ui.refreshable
                        def _tab_indicators() -> None:
                            out_keys = list(state.available_output_keys())
                            plugin_names = sorted(ind_meta_cache.keys()) or [
                                "session_open",
                                "session_high",
                                "session_low",
                                "session_amplitude",
                                "sma",
                                "ema",
                                "rsi",
                                "atr",
                                "bollinger_bands",
                                "macd",
                                "vwap",
                            ]
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-center justify-between"):
                                    ui.label(
                                        f"Active Indicators ({len(state.spec.indicators)})"
                                    ).classes("text-subtitle2 font-medium")
                                    ui.button(
                                        "Author / Test Indicator Field or Composite",
                                        icon="code",
                                        on_click=_open_indicator_drawer,
                                    ).props("dense no-caps color=secondary")

                                for binding in state.spec.indicators:
                                    meta = ind_meta_cache.get(binding.plugin_name)
                                    is_comp = (
                                        (meta is not None and meta.kind == "composite")
                                        or bool(binding.input_bindings)
                                    )
                                    with ui.card().classes("inset-well w-full p-2 gap-1"):
                                        with ui.row().classes("w-full items-center justify-between"):
                                            with ui.row().classes("items-center gap-2"):
                                                ui.label(
                                                    f"{binding.id} → {binding.plugin_name}"
                                                ).classes("text-body2 font-mono font-medium")
                                                ui.badge(
                                                    "Composite" if is_comp else "Field",
                                                    color="violet" if is_comp else "teal-7",
                                                ).props("outline")
                                            ui.button(
                                                icon="delete",
                                                on_click=lambda _, bid=binding.id: (
                                                    state.remove_indicator(bid),
                                                    _sync_views(),
                                                ),
                                            ).props("flat dense round size=sm color=negative")
                                        if binding.params:
                                            ui.label(
                                                f"params: {json.dumps(binding.params)}"
                                            ).classes("text-caption font-mono text-grey-5")
                                        if binding.input_bindings:
                                            ui.label(
                                                f"upstream: {json.dumps(binding.input_bindings)}"
                                            ).classes("text-caption font-mono text-grey-5")

                                with ui.card().classes("inset-well w-full p-2 gap-2"):
                                    ui.label("Add / Update Indicator Binding").classes(
                                        "text-caption font-semibold"
                                    )
                                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                        i_id = ui.input("Alias ID").classes("w-36").props("dense outlined")
                                        i_plugin = ui.select(
                                            options=plugin_names,
                                            label="Plugin",
                                            with_input=True,
                                        ).classes("w-48").props("dense outlined")
                                        i_params = ui.input("Params JSON", value="{}").classes(
                                            "w-48"
                                        ).props("dense outlined")
                                        i_up = ui.input(
                                            "Upstream JSON (slot->alias.out)",
                                            value="{}",
                                        ).classes("w-56").props("dense outlined")

                                        def _upsert_ind() -> None:
                                            try:
                                                pname = str(i_plugin.value or "").strip()
                                                bid = str(i_id.value or pname).strip()
                                                params = _parse_json_dict(
                                                    str(i_params.value or "{}"), "Params"
                                                )
                                                up_raw = _parse_json_dict(
                                                    str(i_up.value or "{}"), "Upstream"
                                                )
                                                up_map = {
                                                    str(k): str(v)
                                                    for k, v in up_raw.items()
                                                    if str(v).strip()
                                                }
                                                state.upsert_indicator(
                                                    IndicatorBinding(
                                                        id=bid,
                                                        plugin_name=pname,
                                                        params=params,
                                                        input_bindings=up_map,
                                                    )
                                                )
                                                _sync_views()
                                            except (json.JSONDecodeError, ValueError) as exc:
                                                ui.notify(str(exc), type="negative")

                                        ui.button("Upsert", on_click=_upsert_ind).props(
                                            "dense outline no-caps color=primary"
                                        )
                                    if out_keys:
                                        ui.label(
                                            "Available outputs: " + ", ".join(out_keys)
                                        ).classes("text-xs font-mono text-grey-5")

                        with ui.tab_panel(t_ind):
                            _tab_indicators()

                        @ui.refreshable
                        def _tab_watchlist() -> None:
                            wl = state.spec.watchlist
                            out_keys = list(state.available_output_keys())
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    c_mode = ui.select(
                                        options=list(_CADENCE_MODES),
                                        value=wl.cadence.mode,
                                        label="Cadence Mode",
                                    ).classes("w-36").props("dense outlined")
                                    c_time = ui.input(
                                        "Snapshot Time (HH:MM)",
                                        value=(
                                            wl.cadence.snapshot_time_local.strftime("%H:%M")
                                            if wl.cadence.snapshot_time_local
                                            else "10:30"
                                        ),
                                    ).classes("w-40").props("dense outlined")
                                    c_tf = ui.input(
                                        "Bar Timeframe",
                                        value=wl.cadence.bar_timeframe or "",
                                    ).classes("w-32").props("dense outlined")

                                    def _apply_cadence() -> None:
                                        try:
                                            mode_val = cast(
                                                WatchlistCadenceMode,
                                                str(c_mode.value or "fixed_time"),
                                            )
                                            snap = (
                                                _parse_time_str(
                                                    str(c_time.value or ""),
                                                    datetime.time(10, 30),
                                                )
                                                if mode_val == "fixed_time"
                                                else None
                                            )
                                            btf = str(c_tf.value or "").strip() or None
                                            state.update_watchlist_cadence(
                                                WatchlistCadenceSpec(
                                                    mode=mode_val,
                                                    snapshot_time_local=snap,
                                                    bar_timeframe=btf,
                                                )
                                            )
                                            _sync_views()
                                        except ValueError as exc:
                                            ui.notify(str(exc), type="negative")

                                    ui.button("Apply Cadence", on_click=_apply_cadence).props(
                                        "dense outline no-caps"
                                    )

                                ui.label(f"Rules ({len(wl.rules)})").classes(
                                    "text-subtitle2 font-medium"
                                )
                                for idx, rule in enumerate(wl.rules):
                                    with ui.row().classes("w-full items-center justify-between inset-well px-2 py-1"):
                                        ui.label(
                                            f"{rule.column} {rule.operator} "
                                            f"thr={rule.threshold} upper={rule.upper_threshold} top_n={rule.top_n}"
                                        ).classes("text-caption font-mono")
                                        ui.button(
                                            icon="delete",
                                            on_click=lambda _, i=idx: (
                                                state.remove_watchlist_rule(i),
                                                _sync_views(),
                                            ),
                                        ).props("flat dense round size=sm color=negative")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    r_col = ui.select(
                                        options=out_keys,
                                        label="Column",
                                        with_input=True,
                                    ).classes("w-48").props("dense outlined")
                                    r_op = ui.select(
                                        options=list(_WL_OPERATORS),
                                        value="gt",
                                        label="Operator",
                                    ).classes("w-32").props("dense outlined")
                                    r_thr = ui.number("Threshold", value=0.0).classes(
                                        "w-28"
                                    ).props("dense outlined")
                                    r_upper = ui.number("Upper", value=None).classes(
                                        "w-24"
                                    ).props("dense outlined")
                                    r_top = ui.number("Top N", value=None, min=1).classes(
                                        "w-24"
                                    ).props("dense outlined")

                                    def _add_rule() -> None:
                                        try:
                                            op_val = cast(
                                                WatchlistOperator,
                                                str(r_op.value or "gt"),
                                            )
                                            state.upsert_watchlist_rule(
                                                WatchlistRule(
                                                    column=str(r_col.value or "").strip(),
                                                    operator=op_val,
                                                    threshold=(
                                                        float(r_thr.value)
                                                        if r_thr.value is not None
                                                        else None
                                                    ),
                                                    upper_threshold=(
                                                        float(r_upper.value)
                                                        if r_upper.value is not None
                                                        else None
                                                    ),
                                                    top_n=(
                                                        int(r_top.value)
                                                        if r_top.value is not None
                                                        else None
                                                    ),
                                                )
                                            )
                                            _sync_views()
                                        except ValueError as exc:
                                            ui.notify(str(exc), type="negative")

                                    ui.button("Add Rule", icon="add", on_click=_add_rule).props(
                                        "dense outline no-caps"
                                    )

                                with ui.row().classes("w-full items-center gap-2"):
                                    h_in = ui.input(
                                        "Custom Hook (optional)",
                                        value=wl.custom_hook or "",
                                    ).classes("w-60").props("dense outlined")

                                    def _apply_hook() -> None:
                                        state.update_watchlist_hook(
                                            str(h_in.value or "").strip() or None
                                        )
                                        _sync_views()

                                    ui.button("Apply Hook", on_click=_apply_hook).props(
                                        "dense flat no-caps"
                                    )

                        with ui.tab_panel(t_wl):
                            _tab_watchlist()

                        @ui.refreshable
                        def _tab_signals() -> None:
                            sig_names = sorted(sig_meta_cache.keys()) or [
                                "orb_breakout_entry",
                                "stalled_high_exit",
                            ]
                            factor_keys = state.available_factor_keys()
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-center justify-between"):
                                    ui.label(
                                        f"Active Signals ({len(state.spec.signals)})"
                                    ).classes("text-subtitle2 font-medium")
                                    ui.button(
                                        "Author / Test Signal",
                                        icon="code",
                                        on_click=_open_signal_drawer,
                                    ).props("dense no-caps color=secondary")

                                for sig in state.spec.signals:
                                    with ui.card().classes("inset-well w-full p-2 gap-1"):
                                        with ui.row().classes("w-full items-center justify-between"):
                                            ui.label(
                                                f"{sig.id} → {sig.plugin_name}"
                                                + (
                                                    f" ({sig.role_override})"
                                                    if sig.role_override
                                                    else ""
                                                )
                                            ).classes("text-body2 font-mono font-medium")
                                            ui.button(
                                                icon="delete",
                                                on_click=lambda _, sid=sig.id: (
                                                    state.remove_signal(sid),
                                                    _sync_views(),
                                                ),
                                            ).props("flat dense round size=sm color=negative")
                                        if sig.params:
                                            ui.label(
                                                f"params: {json.dumps(sig.params)}"
                                            ).classes("text-caption font-mono text-grey-5")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    s_id = ui.input("Signal Alias").classes("w-36").props("dense outlined")
                                    s_plugin = ui.select(
                                        options=sig_names,
                                        label="Plugin",
                                        with_input=True,
                                    ).classes("w-48").props("dense outlined")
                                    s_role = ui.select(
                                        options=list(_SIGNAL_ROLES),
                                        label="Role Override",
                                    ).classes("w-32").props("dense outlined clearable")
                                    s_params = ui.input("Params JSON", value="{}").classes(
                                        "w-48"
                                    ).props("dense outlined")

                                    def _upsert_sig() -> None:
                                        try:
                                            pname = str(s_plugin.value or "").strip()
                                            sid = str(s_id.value or pname).strip()
                                            params = _parse_json_dict(
                                                str(s_params.value or "{}"), "Params"
                                            )
                                            role_ov = (
                                                cast(SignalRole, str(s_role.value))
                                                if s_role.value
                                                else None
                                            )
                                            state.upsert_signal(
                                                SignalBindingSpec(
                                                    id=sid,
                                                    plugin_name=pname,
                                                    role_override=role_ov,
                                                    params=params,
                                                )
                                            )
                                            _sync_views()
                                        except (json.JSONDecodeError, ValueError) as exc:
                                            ui.notify(str(exc), type="negative")

                                    ui.button("Upsert Signal", on_click=_upsert_sig).props(
                                        "dense outline no-caps color=primary"
                                    )

                                sc = state.spec.scoring
                                ui.label("Multi-Factor Scoring").classes(
                                    "text-subtitle2 font-medium mt-1"
                                )
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    sc_norm = ui.select(
                                        options=list(_NORM_MODES),
                                        value=sc.normalization,
                                        label="Normalization",
                                    ).classes("w-36").props("dense outlined")
                                    sc_agg = ui.select(
                                        options=list(_AGG_MODES),
                                        value=sc.aggregation,
                                        label="Aggregation",
                                    ).classes("w-36").props("dense outlined")
                                    sc_max = ui.number(
                                        "Max Candidates/Bar",
                                        value=sc.max_candidates_per_bar,
                                        min=1,
                                    ).classes("w-36").props("dense outlined")
                                    sc_weights = ui.input(
                                        "Weights JSON",
                                        value=json.dumps(sc.weights),
                                    ).classes("w-60").props("dense outlined")

                                    def _apply_scoring() -> None:
                                        try:
                                            w_raw = _parse_json_dict(
                                                str(sc_weights.value or "{}"), "Weights"
                                            )
                                            w_map = {str(k): float(v) for k, v in w_raw.items()}
                                            state.update_scoring(
                                                MultiFactorScoringSpec.model_validate(
                                                    {
                                                        **sc.model_dump(),
                                                        "normalization": str(sc_norm.value),
                                                        "aggregation": str(sc_agg.value),
                                                        "max_candidates_per_bar": max(
                                                            1, int(sc_max.value or 10)
                                                        ),
                                                        "weights": w_map,
                                                    }
                                                )
                                            )
                                            _sync_views()
                                        except (json.JSONDecodeError, ValueError) as exc:
                                            ui.notify(str(exc), type="negative")

                                    ui.button("Apply Scoring", on_click=_apply_scoring).props(
                                        "dense outline no-caps"
                                    )
                                if factor_keys:
                                    ui.label(
                                        "Available factor keys: " + ", ".join(factor_keys)
                                    ).classes("text-xs font-mono text-grey-5")

                        with ui.tab_panel(t_sig):
                            _tab_signals()

                        @ui.refreshable
                        def _tab_risk() -> None:
                            risk = state.spec.sizing_and_risk
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    bal_in = ui.input(
                                        "Starting Balance",
                                        value=str(risk.starting_balance),
                                    ).classes("w-36").props("dense outlined")
                                    cur_in = ui.input("Currency", value=risk.currency).classes(
                                        "w-24"
                                    ).props("dense outlined")
                                    ven_in = ui.input("Venue", value=risk.venue).classes(
                                        "w-24"
                                    ).props("dense outlined")
                                    fee_in = ui.input(
                                        "Fee/Share", value=str(risk.fee_per_share)
                                    ).classes("w-28").props("dense outlined")
                                    min_fee_in = ui.input(
                                        "Min Fee", value=str(risk.minimum_fee_per_order)
                                    ).classes("w-24").props("dense outlined")
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    max_pos_in = ui.number(
                                        "Max Open Pos",
                                        value=risk.open_position_maximum,
                                        min=1,
                                    ).classes("w-28").props("dense outlined")
                                    max_tr_in = ui.number(
                                        "Max Trades/Session",
                                        value=risk.max_trades_per_session,
                                        min=1,
                                    ).classes("w-36").props("dense outlined")
                                    trad_in = ui.input(
                                        "Tradable Ratio",
                                        value=str(risk.tradable_balance_ratio),
                                    ).classes("w-28").props("dense outlined")
                                    risk_in = ui.input(
                                        "Intraday Risk Ratio",
                                        value=str(risk.intraday_risk_ratio),
                                    ).classes("w-32").props("dense outlined")
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    m_open = ui.input(
                                        "Market Open",
                                        value=risk.market_open_at.strftime("%H:%M:%S"),
                                    ).classes("w-32").props("dense outlined")
                                    t_start = ui.input(
                                        "Trading Start",
                                        value=risk.trading_start_at.strftime("%H:%M:%S"),
                                    ).classes("w-32").props("dense outlined")
                                    f_close = ui.input(
                                        "Forced Close",
                                        value=risk.forced_close_at.strftime("%H:%M:%S"),
                                    ).classes("w-32").props("dense outlined")
                                    m_close = ui.input(
                                        "Market Close",
                                        value=risk.market_close_at.strftime("%H:%M:%S"),
                                    ).classes("w-32").props("dense outlined")

                                def _apply_risk() -> None:
                                    try:
                                        updated_risk = SizingAndRiskSpec.model_validate(
                                            {
                                                **risk.model_dump(),
                                                "starting_balance": _parse_decimal(
                                                    bal_in.value, risk.starting_balance
                                                ),
                                                "currency": str(cur_in.value or risk.currency).strip(),
                                                "venue": str(ven_in.value or risk.venue).strip(),
                                                "fee_per_share": _parse_decimal(
                                                    fee_in.value, risk.fee_per_share
                                                ),
                                                "minimum_fee_per_order": _parse_decimal(
                                                    min_fee_in.value, risk.minimum_fee_per_order
                                                ),
                                                "open_position_maximum": max(
                                                    1, int(max_pos_in.value or 1)
                                                ),
                                                "max_trades_per_session": max(
                                                    1, int(max_tr_in.value or 1)
                                                ),
                                                "tradable_balance_ratio": _parse_decimal(
                                                    trad_in.value, risk.tradable_balance_ratio
                                                ),
                                                "intraday_risk_ratio": _parse_decimal(
                                                    risk_in.value, risk.intraday_risk_ratio
                                                ),
                                                "market_open_at": _parse_time_str(
                                                    str(m_open.value or ""), risk.market_open_at
                                                ),
                                                "trading_start_at": _parse_time_str(
                                                    str(t_start.value or ""), risk.trading_start_at
                                                ),
                                                "forced_close_at": _parse_time_str(
                                                    str(f_close.value or ""), risk.forced_close_at
                                                ),
                                                "market_close_at": _parse_time_str(
                                                    str(m_close.value or ""), risk.market_close_at
                                                ),
                                            }
                                        )
                                        state.update_sizing_and_risk(updated_risk)
                                        _sync_views()
                                    except ValueError as exc:
                                        ui.notify(str(exc), type="negative")

                                ui.button("Apply Sizing & Risk", on_click=_apply_risk).props(
                                    "dense no-caps color=primary"
                                )

                        with ui.tab_panel(t_risk):
                            _tab_risk()

                        @ui.refreshable
                        def _tab_wf() -> None:
                            wf = state.spec.walk_forward
                            oos = state.spec.oos_selection
                            opt = state.spec.optimization
                            with ui.column().classes("w-full gap-2"):
                                ui.label("Walk-Forward Geometry").classes(
                                    "text-subtitle2 font-medium"
                                )
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    train_in = ui.number("Train Days", value=wf.train_days, min=1).classes("w-28").props("dense outlined")
                                    test_in = ui.number("Test Days", value=wf.test_days, min=1).classes("w-28").props("dense outlined")
                                    step_in = ui.number("Step Days", value=wf.step_days, min=1).classes("w-28").props("dense outlined")
                                    s_date = ui.input(
                                        "Start Date",
                                        value=wf.start_date.isoformat() if wf.start_date else "",
                                    ).classes("w-36").props("dense outlined")
                                    e_date = ui.input(
                                        "End Date",
                                        value=wf.end_date.isoformat() if wf.end_date else "",
                                    ).classes("w-36").props("dense outlined")
                                    qt_sym = ui.number("Quick Max Syms", value=wf.quick_test.max_symbols, min=1).classes("w-32").props("dense outlined")
                                    qt_days = ui.number("Quick Max Days", value=wf.quick_test.max_days, min=1).classes("w-32").props("dense outlined")

                                ui.label("OOS Selection & Optimization").classes(
                                    "text-subtitle2 font-medium mt-1"
                                )
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    oos_sel = ui.select(
                                        options=list(_OOS_SELECTORS),
                                        value=oos.selector,
                                        label="OOS Selector",
                                    ).classes("w-36").props("dense outlined")
                                    oos_k = ui.number("Top K", value=oos.top_k, min=1).classes("w-24").props("dense outlined")
                                    oos_min_tr = ui.number("Min Trades", value=oos.min_trades, min=0).classes("w-28").props("dense outlined")
                                    opt_en = ui.checkbox("Enable Optimization", value=opt.enabled)
                                    opt_sampler = ui.select(
                                        options=list(_SAMPLERS),
                                        value=opt.sampler,
                                        label="Sampler",
                                    ).classes("w-32").props("dense outlined")
                                    opt_trials = ui.number("Trials", value=opt.n_trials, min=1).classes("w-24").props("dense outlined")
                                    opt_obj = ui.select(
                                        options=list(_OBJECTIVES),
                                        value=opt.objective_metric,
                                        label="Objective",
                                    ).classes("w-36").props("dense outlined")

                                def _apply_wf() -> None:
                                    try:
                                        new_wf = WalkForwardSpec(
                                            train_days=max(1, int(train_in.value or 60)),
                                            test_days=max(1, int(test_in.value or 20)),
                                            step_days=max(1, int(step_in.value or 20)),
                                            start_date=_parse_date_str(str(s_date.value or "")),
                                            end_date=_parse_date_str(str(e_date.value or "")),
                                            quick_test=QuickTestSpec(
                                                max_symbols=max(1, int(qt_sym.value or 5)),
                                                max_days=max(1, int(qt_days.value or 10)),
                                            ),
                                        )
                                        new_oos = OOSSelectionConfig.model_validate(
                                            {
                                                **oos.model_dump(),
                                                "selector": str(oos_sel.value),
                                                "top_k": max(1, int(oos_k.value or 1)),
                                                "min_trades": max(0, int(oos_min_tr.value or 0)),
                                            }
                                        )
                                        new_opt = OptimizationSpec.model_validate(
                                            {
                                                **opt.model_dump(),
                                                "enabled": bool(opt_en.value),
                                                "sampler": str(opt_sampler.value),
                                                "n_trials": max(1, int(opt_trials.value or 50)),
                                                "objective_metric": str(opt_obj.value),
                                            }
                                        )
                                        state.update_spec(
                                            state.spec.model_copy(
                                                update={
                                                    "walk_forward": new_wf,
                                                    "oos_selection": new_oos,
                                                    "optimization": new_opt,
                                                }
                                            )
                                        )
                                        _sync_views()
                                    except ValueError as exc:
                                        ui.notify(str(exc), type="negative")

                                ui.button("Apply WF / OOS / Opt", on_click=_apply_wf).props(
                                    "dense no-caps color=primary"
                                )

                        with ui.tab_panel(t_wf):
                            _tab_wf()

                with ui.card().classes("viewer-card w-[460px] p-3 gap-2") as toml_pane:
                    toml_editor = ui.textarea(
                        "Live TOML (v2 PresetSpec)",
                        value=state.toml_text,
                    ).classes("w-full font-mono").props("rows=28 outlined")

                    def _apply_toml() -> None:
                        ok = state.apply_toml_text(str(toml_editor.value or ""))
                        if not ok:
                            ui.notify("TOML validation failed — see error banner.", type="negative")
                        # Preserve user text in TOML editor even on parse/integrity error.
                        _sync_views(update_toml=False)

                    ui.button("Apply TOML", on_click=_apply_toml).props(
                        "dense outline no-caps"
                    )

            _sync_views()
            ui.timer(0.05, _load_initial_state, once=True)


__all__ = ["register_preset_studio_page", "resolve_screener_draft"]
