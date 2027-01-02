"""Universe Screener tab builder and handlers for the /summary page."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from loguru import logger
from nicegui import run, ui
from pydantic import ValidationError

from gui.components.plotly_chart import PlotlyChart
from gui.studio.preset_state import SCREENER_DRAFT_STORE
from gui.components.summary_charts import (
    build_screener_funnel_figure,
    build_screener_scatter_figure,
)
from gui.models import (
    FilterOperator,
    FilterRule,
    ScreenerFilterSpec,
    ScreenerResult,
    SUMMARY_SESSIONS,
    SUMMARY_SESSION_LABELS,
    SummarySession,
)
from gui.summary.page_state import (
    SCREENER_TABLE_COLUMNS,
    SummaryPageState,
    build_screener_table_columns,
    fmt_currency,
    parse_optional_float,
)
from gui.summary.registry import SCREENER_METRIC_REGISTRY
from gui.summary.screener import (
    aggregate_screener_universe,
    export_screener_rows_csv,
    export_screener_spec_json,
    run_screener,
)
from market_data.summary.screeners.registry import (
    list_custom_metrics,
    list_screeners,
)

_BUILTIN_SCREENER_KEY = "__builtin__"


@dataclass(frozen=True)
class ScreenerTabController:
    """Action hook exposed by the Universe Screener tab."""

    run_scan: Callable[[], Awaitable[None]]


def build_screener_tab(
    state: SummaryPageState,
    *,
    set_status: Callable[[str], None],
    jump_to_inspector: Callable[[str], Awaitable[None]],
) -> ScreenerTabController:
    """Render the Universe Screener tab inside the active tab panel."""
    screener_kpi_row: ui.row
    screener_funnel_chart: PlotlyChart
    screener_scatter_chart: PlotlyChart
    screener_table: ui.table
    extra_rules_container: ui.row
    extra_rule_field_select: ui.select
    screener_select: ui.select
    screener_params_input: ui.input
    run_btn: ui.button
    scan_spinner: ui.spinner

    filter_inputs: dict[str, ui.input] = {}
    session_checkboxes: dict[SummarySession, ui.checkbox] = {}
    suppress_sync = False

    def _screener_options() -> dict[str, str]:
        opts: dict[str, str] = {_BUILTIN_SCREENER_KEY: "Built-in Rules"}
        for plugin in list_screeners():
            opts[plugin.name] = f"{plugin.name} (Custom)"
        return opts

    def refresh_extra_rule_field_options() -> None:
        base_fields = [m.key for m in SCREENER_METRIC_REGISTRY]
        custom_metric_keys = [m.key for m in list_custom_metrics()]
        all_fields = list(
            dict.fromkeys([*base_fields, *state.screener_extra_metrics, *custom_metric_keys])
        )
        extra_rule_field_select.options = all_fields
        if extra_rule_field_select.value not in all_fields:
            extra_rule_field_select.value = all_fields[0] if all_fields else None
        extra_rule_field_select.update()

    def render_outputs() -> None:
        res = state.screener_result
        screener_kpi_row.clear()
        with screener_kpi_row:
            if res is None or res.total_symbols == 0:
                ui.label(
                    "Click 'Run Screener' to aggregate the selected month range."
                ).classes("text-caption text-grey-5")
            else:
                pass_rate = (res.passed_symbols / res.total_symbols) * 100.0
                passed_rows = [r for r in res.rows if r.passed]
                med_dv = (
                    float(np.median([r.avg_daily_dollar_volume for r in passed_rows]))
                    if passed_rows
                    else 0.0
                )
                med_px = (
                    float(np.median([r.last_close for r in passed_rows]))
                    if passed_rows
                    else 0.0
                )
                mode_label = res.spec.screener_name or "Built-in Rules"
                items = [
                    ("Mode", mode_label, "text-amber-4"),
                    ("Universe", f"{res.total_symbols:,}", "text-grey-2"),
                    ("Passed", f"{res.passed_symbols:,}", "text-teal-4"),
                    ("Pass Rate", f"{pass_rate:.1f}%", "text-teal-4"),
                    ("Median $ Vol (Pass)", fmt_currency(med_dv), "text-grey-2"),
                    ("Median Close (Pass)", f"${med_px:,.2f}", "text-grey-2"),
                    (
                        "Window",
                        f"{res.spec.start_month or '—'} → {res.spec.end_month or '—'} "
                        f"({res.spec.timeframe} · {res.spec.timezone_slug})",
                        "text-grey-4",
                    ),
                ]
                for label, val, cls in items:
                    with ui.row().classes("items-baseline gap-1"):
                        ui.label(f"{label}:").classes("text-caption text-grey-5")
                        ui.label(val).classes(f"text-caption font-mono {cls}")

        if res is None:
            screener_funnel_chart.update(build_screener_funnel_figure([]))
            screener_scatter_chart.update(build_screener_scatter_figure([]))
            screener_table.columns = list(SCREENER_TABLE_COLUMNS)
            screener_table.rows = []
            screener_table.update()
            return

        screener_funnel_chart.update(build_screener_funnel_figure(res.funnel))
        screener_scatter_chart.update(build_screener_scatter_figure(res.rows))

        extra_keys = list(res.available_extra_metrics)
        screener_table.columns = build_screener_table_columns(extra_keys)

        query = state.screener_search.strip().upper()
        display_rows: list[dict[str, Any]] = []
        for r in res.rows:
            if state.screener_passed_only and not r.passed:
                continue
            if query and query not in r.symbol:
                continue
            row_dict: dict[str, Any] = {
                "symbol": r.symbol,
                "status": "PASS" if r.passed else "FAIL",
                "last_close": round(r.last_close, 2),
                "avg_daily_dollar_volume": round(r.avg_daily_dollar_volume, 0),
                "avg_volume": round(r.avg_volume, 0),
                "active_days": r.active_days,
                "active_bars": r.active_bars,
                "avg_trade_count": round(r.avg_trade_count, 1),
                "avg_bar_count": round(r.avg_bar_count, 1),
                "return_pct": round(r.return_pct, 2),
                "avg_range_pct": round(r.avg_range_pct, 2),
            }
            for ek in extra_keys:
                val = r.extra_metrics.get(ek)
                row_dict[ek] = round(val, 4) if val is not None else "—"
            display_rows.append(row_dict)
        screener_table.rows = display_rows
        screener_table.update()

    def reapply_filters_in_memory() -> None:
        if suppress_sync:
            return
        try:
            spec = state.build_screener_spec()
        except (ValueError, ValidationError) as exc:
            ui.notify(f"Invalid screener params: {exc}", type="warning")
            return

        if not state.screener_raw_rows:
            state.screener_result = ScreenerResult(
                spec=spec,
                total_symbols=0,
                passed_symbols=0,
                rows=[],
                funnel=[],
                available_extra_metrics=list(state.screener_extra_metrics),
            )
        else:
            try:
                state.screener_result = run_screener(
                    state.summary_dir,
                    spec,
                    rows=state.screener_raw_rows,
                    available_extra_metrics=state.screener_extra_metrics,
                )
            except (KeyError, ValueError) as exc:
                ui.notify(f"Screener error: {exc}", type="negative")
                return
        render_outputs()

    def refresh_extra_rules_chips() -> None:
        extra_rules_container.clear()
        with extra_rules_container:
            if not state.extra_rules:
                ui.label("No custom metric rules.").classes("text-caption text-grey-6")
                return
            for idx, rule in enumerate(state.extra_rules):

                def remove_rule(rule_idx: int = idx) -> None:
                    if 0 <= rule_idx < len(state.extra_rules):
                        state.extra_rules.pop(rule_idx)
                        refresh_extra_rules_chips()
                        reapply_filters_in_memory()

                with ui.row().classes(
                    "items-center gap-1 px-2 py-0.5 rounded bg-grey-9 text-caption"
                ):
                    ui.label(
                        f"{rule.field} {rule.operator} {rule.threshold:g}"
                    ).classes("font-mono text-teal-3")
                    ui.button(icon="close", on_click=remove_rule).props(
                        "flat dense round size=xs color=grey-4"
                    ).classes("hit-expand")

    def sync_widgets_from_state() -> None:
        nonlocal suppress_sync
        suppress_sync = True
        try:
            for attr, inp in filter_inputs.items():
                inp.value = getattr(state, attr)
                inp.update()
            for sess, cb in session_checkboxes.items():
                cb.value = sess in state.screener_sessions
                cb.update()
            opts = _screener_options()
            screener_select.options = opts
            sel_val = state.screener_name or _BUILTIN_SCREENER_KEY
            if sel_val not in opts and state.screener_name is not None:
                opts[state.screener_name] = f"{state.screener_name} (Unregistered)"
                screener_select.options = opts
            screener_select.value = sel_val
            screener_select.update()
            screener_params_input.value = state.screener_params_text
            screener_params_input.set_visibility(state.screener_name is not None)
            screener_params_input.update()
            refresh_extra_rules_chips()
        finally:
            suppress_sync = False

    async def run_scan() -> None:
        sessions = state.ordered_sessions(state.screener_sessions)
        if not sessions:
            ui.notify("Select at least one session for screening.", type="warning")
            return
        state.screener_generation += 1
        gen = state.screener_generation
        run_btn.disable()
        scan_spinner.set_visibility(True)
        set_status(
            f"Screening {state.timeframe} ({state.start_month} → {state.end_month})..."
        )
        t0 = time.perf_counter()
        try:
            raw_rows, extra_metrics = await run.io_bound(
                aggregate_screener_universe,
                state.summary_dir,
                state.timeframe,
                state.start_month,
                state.end_month,
                sessions,
                timezone=state.timezone,
            )
            if gen != state.screener_generation:
                return
            state.screener_raw_rows = raw_rows
            state.screener_extra_metrics = extra_metrics
            refresh_extra_rule_field_options()
            reapply_filters_in_memory()
            ms = (time.perf_counter() - t0) * 1000.0
            passed = state.screener_result.passed_symbols if state.screener_result else 0
            set_status(
                f"Screened {len(raw_rows):,} symbols → {passed:,} passed in {ms:.0f} ms"
            )
        except Exception as exc:
            if gen != state.screener_generation:
                return
            logger.exception("Screener aggregation failed")
            set_status(f"Screener failed: {exc}")
            ui.notify(f"Screener failed: {exc}", type="negative")
        finally:
            if gen == state.screener_generation:
                run_btn.enable()
                scan_spinner.set_visibility(False)

    def open_export_json_dialog() -> None:
        try:
            spec = state.build_screener_spec()
        except (ValueError, ValidationError) as exc:
            ui.notify(f"Cannot export invalid spec: {exc}", type="negative")
            return
        payload = export_screener_spec_json(spec)
        filename = (
            f"screener_filter_{spec.timezone_slug}_{spec.timeframe}_{spec.start_month or 'all'}"
            f"_{spec.end_month or 'all'}.json"
        )
        with ui.dialog() as dlg, ui.card().classes("viewer-card w-[560px] max-w-full p-4"):
            ui.label("Universe Pre-Filter JSON Spec").classes(
                "text-subtitle2 font-bold text-teal-4"
            )
            ui.label(
                "Compatible with main.py --prefilter and [universe.prefilter].spec_json_path."
            ).classes("text-caption text-grey-5 mb-2")
            ui.code(payload, language="json").classes("w-full max-h-96 overflow-auto")
            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button(
                    "Download JSON",
                    icon="download",
                    on_click=lambda: ui.download(payload.encode("utf-8"), filename),
                ).props("dense no-caps color=primary")
                ui.button("Close", on_click=dlg.close).props("dense no-caps flat")
        dlg.open()

    def attach_to_preset_studio() -> None:
        try:
            spec = state.build_screener_spec()
        except (ValueError, ValidationError) as exc:
            ui.notify(f"Cannot attach invalid spec: {exc}", type="negative")
            return
        token = SCREENER_DRAFT_STORE.put(spec)
        ui.notify("Attached screener spec to Preset Studio", type="positive")
        ui.navigate.to(f"/studio/presets?draft_id={token}")

    def open_load_json_dialog() -> None:
        with ui.dialog() as dlg, ui.card().classes("viewer-card w-[560px] max-w-full p-4"):
            ui.label("Load Universe Pre-Filter JSON Spec").classes(
                "text-subtitle2 font-bold text-teal-4"
            )
            ui.label(
                "Paste an exported ScreenerFilterSpec JSON or upload a .json file."
            ).classes("text-caption text-grey-5 mb-2")

            json_area = ui.textarea(
                label="Filter JSON",
                placeholder='{"schema_version": 1, "timezone": "America/New_York", "timeframe": "1Day", "min_close": 5.0}',
            ).props("outlined rows=10").classes("w-full font-mono text-xs")

            async def handle_upload(e: Any) -> None:
                try:
                    content = e.content.read()
                    text = (
                        content.decode("utf-8")
                        if isinstance(content, (bytes, bytearray))
                        else str(content)
                    )
                    json_area.value = text
                    json_area.update()
                except Exception as exc:
                    ui.notify(f"Failed reading uploaded JSON: {exc}", type="negative")

            ui.upload(
                label="Upload .json file",
                auto_upload=True,
                on_upload=handle_upload,
            ).props('accept=".json" flat bordered dense').classes("w-full mt-2")

            def apply_loaded_json() -> None:
                raw_text = (json_area.value or "").strip()
                if not raw_text:
                    ui.notify("Paste or upload a JSON spec first.", type="warning")
                    return
                try:
                    spec = ScreenerFilterSpec.model_validate_json(raw_text)
                except (ValueError, ValidationError) as exc:
                    ui.notify(f"Invalid ScreenerFilterSpec JSON: {exc}", type="negative")
                    return

                needs_rescan = state.apply_screener_spec(spec)
                sync_widgets_from_state()
                reapply_filters_in_memory()
                dlg.close()
                if needs_rescan:
                    ui.notify(
                        "Loaded filter spec (timeframe/months/sessions changed — click Run Screener to rescan).",
                        type="info",
                    )
                else:
                    ui.notify("Loaded filter spec and re-evaluated universe.", type="positive")

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button(
                    "Apply JSON",
                    icon="check",
                    on_click=apply_loaded_json,
                ).props("dense no-caps color=primary")
                ui.button("Cancel", on_click=dlg.close).props("dense no-caps flat")
        dlg.open()

    def download_screener_csv() -> None:
        res = state.screener_result
        if res is None or not res.rows:
            ui.notify("Run the screener first before exporting CSV.", type="warning")
            return
        csv_text = export_screener_rows_csv(
            res.rows, passed_only=state.screener_passed_only
        )
        suffix = "passed" if state.screener_passed_only else "all"
        filename = (
            f"screener_{res.spec.timeframe}_{res.spec.start_month or 'all'}"
            f"_{res.spec.end_month or 'all'}_{suffix}.csv"
        )
        ui.download(csv_text.encode("utf-8"), filename)

    # Screener controls & filter form
    with ui.card().classes("viewer-card w-full p-3"):
        with ui.row().classes("w-full items-center justify-between gap-2 wrap mb-2"):
            with ui.row().classes("items-center gap-3 wrap"):
                ui.label("Sessions:").classes("text-caption text-grey-4 font-bold")
                for sess in SUMMARY_SESSIONS:

                    def make_sess_cb(s: SummarySession = sess) -> Any:
                        def _cb(e: Any) -> None:
                            if suppress_sync:
                                return
                            if e.value:
                                state.screener_sessions.add(s)
                            else:
                                state.screener_sessions.discard(s)

                        return _cb

                    session_checkboxes[sess] = ui.checkbox(
                        SUMMARY_SESSION_LABELS[sess],
                        value=sess in state.screener_sessions,
                        on_change=make_sess_cb(sess),
                    ).props("dense")

            with ui.row().classes("items-center gap-2"):
                run_btn = ui.button(
                    "Run Screener",
                    icon="play_arrow",
                    on_click=run_scan,
                ).props("dense no-caps color=primary").classes("btn-icon-left")
                scan_spinner = ui.spinner(size="sm", color="primary")
                scan_spinner.set_visibility(False)
                ui.button(
                    "Load JSON",
                    icon="upload_file",
                    on_click=open_load_json_dialog,
                ).props("dense outline no-caps color=secondary").classes("btn-icon-left")
                ui.button(
                    "Export JSON",
                    icon="data_object",
                    on_click=open_export_json_dialog,
                ).props("dense outline no-caps color=secondary").classes("btn-icon-left")
                ui.button(
                    "Attach to Preset Studio",
                    icon="tune",
                    on_click=attach_to_preset_studio,
                ).props("dense outline no-caps color=primary").classes("btn-icon-left")
                ui.button(
                    "Export CSV",
                    icon="download",
                    on_click=download_screener_csv,
                ).props("dense outline no-caps color=secondary").classes("btn-icon-left")

        # Custom Screener selector & optional JSON params
        def on_screener_select_change(e: Any) -> None:
            if suppress_sync:
                return
            val = str(e.value or _BUILTIN_SCREENER_KEY)
            if val == _BUILTIN_SCREENER_KEY:
                state.screener_name = None
                state.screener_params_text = ""
                screener_params_input.value = ""
                screener_params_input.set_visibility(False)
            else:
                state.screener_name = val
                plugins = {p.name: p for p in list_screeners()}
                plugin = plugins.get(val)
                default_text = (
                    json.dumps(plugin.default_params)
                    if plugin is not None and plugin.default_params
                    else "{}"
                )
                state.screener_params_text = default_text
                screener_params_input.value = default_text
                screener_params_input.set_visibility(True)
            screener_params_input.update()
            reapply_filters_in_memory()

        with ui.row().classes("w-full items-center gap-2 wrap mb-2"):
            screener_select = ui.select(
                options=_screener_options(),
                value=state.screener_name or _BUILTIN_SCREENER_KEY,
                label="Screener",
                on_change=on_screener_select_change,
            ).props("dense outlined stack-label options-dense").classes("w-60")
            screener_params_input = ui.input(
                label="Screener Params (JSON)",
                placeholder='{"top_n": 50}',
                value=state.screener_params_text,
                on_change=lambda e: (
                    setattr(state, "screener_params_text", e.value or ""),
                    reapply_filters_in_memory(),
                ),
            ).props("dense outlined stack-label clearable").classes("w-80 font-mono")
            screener_params_input.set_visibility(state.screener_name is not None)

        # Instant in-memory filter grid
        def _filter_input(
            label: str, attr: str, placeholder: str = ""
        ) -> ui.input:
            inp = (
                ui.input(
                    label=label,
                    placeholder=placeholder,
                    value=getattr(state, attr),
                    on_change=lambda e, a=attr: (
                        setattr(state, a, e.value or ""),
                        reapply_filters_in_memory(),
                    ),
                )
                .props("dense outlined stack-label clearable")
                .classes("w-36")
            )
            filter_inputs[attr] = inp
            return inp

        with ui.row().classes("w-full items-center gap-2 wrap"):
            _filter_input("Min Close ($)", "min_close", "e.g. 5")
            _filter_input("Max Close ($)", "max_close", "e.g. 500")
            _filter_input(
                "Min Avg Daily $ Vol", "min_avg_dollar_volume", "e.g. 5000000"
            )
            _filter_input("Max Avg Daily $ Vol", "max_avg_dollar_volume", "")
            _filter_input("Min Avg Vol", "min_avg_volume", "e.g. 100000")
            _filter_input("Min Active Days", "min_active_days", "e.g. 15")
            _filter_input("Min Active Bars", "min_active_bars", "")
            _filter_input("Min Avg Trades", "min_avg_trade_count", "")
            _filter_input("Min Avg 1m Bars", "min_avg_bar_count", "")
            _filter_input("Min Return %", "min_return_pct", "e.g. -20")
            _filter_input("Max Return %", "max_return_pct", "e.g. 100")
            _filter_input("Min Avg Range %", "min_avg_range_pct", "e.g. 2")
            _filter_input("Max Avg Range %", "max_avg_range_pct", "")

        # Extensible custom FilterRule bar (works for base + sidecar + custom plugin metrics)
        with ui.row().classes("w-full items-center gap-2 wrap mt-2 pt-2 border-t border-grey-9"):
            ui.label("Extra Rule:").classes("text-caption text-grey-4")
            initial_fields = list(
                dict.fromkeys(
                    [
                        *(m.key for m in SCREENER_METRIC_REGISTRY),
                        *(m.key for m in list_custom_metrics()),
                    ]
                )
            )
            extra_rule_field_select = ui.select(
                options=initial_fields,
                value=initial_fields[0] if initial_fields else None,
                label="Metric",
            ).props("dense outlined stack-label options-dense").classes("w-44")
            extra_rule_op_select = ui.select(
                options=[">=", ">", "<=", "<", "==", "!="],
                value=">=",
                label="Op",
            ).props("dense outlined stack-label options-dense").classes("w-20")
            extra_rule_val_input = ui.input(
                label="Threshold", placeholder="0.0"
            ).props("dense outlined stack-label").classes("w-28")

            def add_extra_rule() -> None:
                field = extra_rule_field_select.value
                op: FilterOperator = extra_rule_op_select.value or ">="
                val = parse_optional_float(extra_rule_val_input.value)
                if not field or val is None:
                    ui.notify("Enter a metric and numeric threshold.", type="warning")
                    return
                state.extra_rules.append(
                    FilterRule(field=str(field), operator=op, threshold=val)
                )
                extra_rule_val_input.value = ""
                refresh_extra_rules_chips()
                reapply_filters_in_memory()

            ui.button("Add Rule", icon="add", on_click=add_extra_rule).props(
                "dense outline no-caps size=sm color=primary"
            ).classes("btn-icon-left hit-expand")
            extra_rules_container = ui.row().classes("items-center gap-1 wrap")
            refresh_extra_rules_chips()

    screener_kpi_row = ui.row().classes(
        "inset-well w-full px-3 py-2 items-center gap-4 wrap"
    )

    # Visuals: Filter Funnel + Pass/Fail Scatter side-by-side (responsive wrap)
    with ui.row().classes("w-full gap-2.5 wrap items-stretch"):
        with ui.card().classes("viewer-card flex-1 min-w-[380px] p-2.5"):
            ui.label("Filter Funnel (Remaining Symbols per Rule)").classes(
                "text-caption font-bold text-grey-3 mb-1"
            )
            screener_funnel_chart = PlotlyChart(build_screener_funnel_figure([]))
        with ui.card().classes("viewer-card flex-1 min-w-[380px] p-2.5"):
            ui.label("Liquidity vs. Price (Log Scale — Pass / Fail)").classes(
                "text-caption font-bold text-grey-3 mb-1"
            )
            screener_scatter_chart = PlotlyChart(build_screener_scatter_figure([]))

    # Ranked Symbol Table
    with ui.card().classes("viewer-card w-full p-2.5"):
        with ui.row().classes("w-full items-center justify-between gap-2 mb-2"):
            ui.label(
                "Ranked Symbols (click any row to open in Symbol Inspector)"
            ).classes("text-caption font-bold text-grey-3")
            with ui.row().classes("items-center gap-3"):
                ui.input(
                    placeholder="Filter symbol...",
                    value=state.screener_search,
                    on_change=lambda e: (
                        setattr(state, "screener_search", e.value or ""),
                        render_outputs(),
                    ),
                ).props("dense outlined clearable").classes("w-36")
                ui.checkbox(
                    "Passed only",
                    value=state.screener_passed_only,
                    on_change=lambda e: (
                        setattr(state, "screener_passed_only", bool(e.value)),
                        render_outputs(),
                    ),
                ).props("dense")

        screener_table = ui.table(
            columns=list(SCREENER_TABLE_COLUMNS),
            rows=[],
            row_key="symbol",
            pagination={
                "rowsPerPage": 25,
                "sortBy": "avg_daily_dollar_volume",
                "descending": True,
            },
        ).classes("data-table w-full cursor-pointer").props("dense flat dark virtual-scroll")
        screener_table.add_slot(
            "body-cell-status",
            """
            <q-td :props="props">
              <q-badge
                :color="props.value === 'PASS' ? 'teal-5' : 'blue-grey-5'"
                outline
                class="font-mono"
              >
                {{ props.value }}
              </q-badge>
            </q-td>
            """,
        )

        async def on_screener_row_click(e: Any) -> None:
            row = e.args[1] if isinstance(e.args, list) and len(e.args) > 1 else None
            if isinstance(row, dict) and "symbol" in row:
                await jump_to_inspector(str(row["symbol"]))

        screener_table.on("rowClick", on_screener_row_click)

    return ScreenerTabController(run_scan=run_scan)
