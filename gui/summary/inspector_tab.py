"""Symbol Inspector tab builder and handlers for the /summary page."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import pandas as pd
from loguru import logger
from nicegui import run, ui

from gui.components.plotly_chart import PlotlyChart
from gui.components.summary_charts import SUBPANE_LABELS, build_symbol_summary_figure
from gui.models import SUMMARY_SESSIONS, SUMMARY_SESSION_LABELS, SummarySession
from gui.summary.discovery import list_symbols_for_months, select_month_range
from gui.summary.page_state import RAW_ROW_COLUMNS, SummaryPageState, fmt_currency
from gui.summary.symbol_loader import load_symbol_summary
from market_data.summary.timeframes import get_timeframe_spec
from market_data.summary.timezones import timezone_display_label


@dataclass(frozen=True)
class InspectorTabController:
    """Action hooks exposed by the Symbol Inspector tab."""

    refresh_symbol_list: Callable[[], Awaitable[None]]
    load_symbol: Callable[[], Awaitable[None]]
    jump_to_symbol: Callable[[str], Awaitable[None]]
    set_combine_visible: Callable[[bool], None]


def build_inspector_tab(
    state: SummaryPageState,
    *,
    set_status: Callable[[str], None],
    activate_inspector_tab: Callable[[], None],
) -> InspectorTabController:
    """Render the Symbol Inspector tab inside the active tab panel."""
    inspector_symbol_select: ui.select
    inspector_subpane_select: ui.select
    inspector_combine_switch: ui.switch
    inspector_kpi_row: ui.row
    inspector_chart: PlotlyChart
    inspector_table: ui.table
    load_btn: ui.button
    load_spinner: ui.spinner
    deep_link_btn: ui.button

    def apply_symbol_filter(query: str) -> None:
        state.inspector_symbol_query = query
        q = query.strip().upper()
        matches = (
            [s for s in state.inspector_symbols if q in s]
            if q
            else list(state.inspector_symbols)
        )
        # Keep dropdown snappy if 10,000 symbols exist
        truncated = matches[:500]
        if state.inspector_symbol and state.inspector_symbol not in truncated:
            if state.inspector_symbol in matches:
                truncated = [state.inspector_symbol, *truncated[:499]]
        inspector_symbol_select.options = truncated
        if state.inspector_symbol not in matches:
            state.inspector_symbol = truncated[0] if truncated else None
        inspector_symbol_select.value = state.inspector_symbol
        inspector_symbol_select.update()

    async def refresh_symbol_list() -> None:
        tf_metas = select_month_range(
            state.months_for_current_tf(), state.start_month, state.end_month
        )
        if not tf_metas:
            state.inspector_symbols = []
            apply_symbol_filter(state.inspector_symbol_query)
            return
        try:
            syms = await run.io_bound(list_symbols_for_months, tf_metas)
            state.inspector_symbols = syms
            apply_symbol_filter(state.inspector_symbol_query)
        except Exception as exc:
            logger.warning("Failed refreshing inspector symbol list: {}", exc)

    def refresh_views() -> None:
        res = state.inspector_result
        inspector_kpi_row.clear()
        if res is None or res.display_df.empty:
            with inspector_kpi_row:
                ui.label("No summary bars loaded for selected symbol.").classes(
                    "text-caption text-grey-5"
                )
            inspector_chart.update(
                build_symbol_summary_figure(
                    pd.DataFrame(),
                    timeframe=state.timeframe,
                    combined_daily=state.combine_daily,
                )
            )
            inspector_table.rows = []
            inspector_table.update()
            deep_link_btn.disable()
            return

        df = res.display_df
        # Update sub-pane selector with any discovered extra numeric columns
        sub_opts: dict[str, str] = dict(SUBPANE_LABELS)
        for col in res.extra_columns:
            sub_opts[col] = col
        inspector_subpane_select.options = sub_opts
        if state.subpane_metric not in sub_opts:
            state.subpane_metric = "volume"
        inspector_subpane_select.value = state.subpane_metric
        inspector_subpane_select.update()

        o = float(df["open"].iloc[0])
        h = float(df["high"].to_numpy(dtype=float).max())
        l = float(df["low"].to_numpy(dtype=float).min())
        c = float(df["close"].iloc[-1])
        v = float(df["volume"].to_numpy(dtype=float).sum())
        dv = float(df["dollar_volume"].to_numpy(dtype=float).sum())
        chg = c - o
        chg_pct = (chg / o * 100.0) if o else 0.0
        chg_cls = "text-teal-4" if chg >= 0 else "text-red-4"

        with inspector_kpi_row:
            items = [
                ("Symbol", res.symbol, "text-teal-4 font-bold"),
                ("Bars", f"{len(df):,}", "text-grey-2"),
                ("Open", f"{o:.2f}", "text-grey-2"),
                ("High", f"{h:.2f}", "text-teal-4"),
                ("Low", f"{l:.2f}", "text-red-4"),
                ("Close", f"{c:.2f}", chg_cls),
                ("Δ", f"{chg:+.2f} ({chg_pct:+.2f}%)", chg_cls),
                ("Volume", f"{v:,.0f}", "text-grey-2"),
                ("$ Volume", fmt_currency(dv), "text-grey-2"),
            ]
            if res.warmup_months:
                items.append(
                    (
                        "Warm-up",
                        f"{res.warmup_months[0]}..{res.warmup_months[-1]} "
                        f"({len(res.warmup_months)}m)",
                        "text-amber-4",
                    )
                )
            for label, val, cls in items:
                with ui.row().classes("items-baseline gap-1"):
                    ui.label(f"{label}:").classes("text-caption text-grey-5")
                    ui.label(val).classes(f"text-caption font-mono {cls}")

        mode_tag = "Combined Sessions" if res.combined_daily else "Per-Session"
        tz_label = timezone_display_label(res.timezone)
        title = (
            f"{res.symbol}  •  {res.timeframe}  •  {tz_label}  •  "
            f"{res.loaded_months[0] if res.loaded_months else ''}→"
            f"{res.loaded_months[-1] if res.loaded_months else ''}  ({mode_tag})"
        )
        inspector_chart.update(
            build_symbol_summary_figure(
                df,
                timeframe=res.timeframe,
                combined_daily=res.combined_daily,
                timezone=res.timezone,
                overlays=res.overlays,
                sub_indicators=res.sub_indicators,
                subpane_metric=state.subpane_metric,
                title=title,
                axis_mode=state.axis_mode,
            )
        )

        spec = get_timeframe_spec(res.timeframe)
        ts_fmt = "%Y-%m-%d %H:%M:%S" if spec.kind == "subminute" else "%Y-%m-%d %H:%M"
        ts_col = "started_at_local" if "started_at_local" in df.columns else "started_at_et"
        raw_rows: list[dict[str, Any]] = []
        for row_idx, (_, row) in enumerate(df.tail(500).iloc[::-1].iterrows()):
            vw = row["vwap"]
            raw_rows.append(
                {
                    "_row_id": row_idx,
                    "date": str(row["date"]),
                    "started_at_local": pd.Timestamp(row[ts_col]).strftime(ts_fmt),
                    "session": str(row["session"]),
                    "open": round(float(row["open"]), 4),
                    "high": round(float(row["high"]), 4),
                    "low": round(float(row["low"]), 4),
                    "close": round(float(row["close"]), 4),
                    "vwap": round(float(vw), 4) if pd.notna(vw) else "—",
                    "volume": int(round(float(row["volume"]))),
                    "dollar_volume": round(float(row["dollar_volume"]), 2),
                    "trade_count": int(row["trade_count"]),
                    "bar_count": int(row["bar_count"]),
                }
            )
        inspector_table.rows = raw_rows
        inspector_table.update()
        deep_link_btn.enable()

    async def load_symbol() -> None:
        sym = (state.inspector_symbol or "").strip().upper()
        if not sym:
            ui.notify("Select a symbol to inspect.", type="warning")
            return
        sessions = state.ordered_sessions(state.inspector_sessions)
        if not sessions:
            ui.notify("Select at least one session.", type="warning")
            return
        state.inspector_generation += 1
        gen = state.inspector_generation
        load_btn.disable()
        load_spinner.set_visibility(True)
        reqs = state.build_indicator_requests()
        set_status(f"Loading {sym} ({state.timeframe})...")
        t0 = time.perf_counter()
        try:
            result = await run.io_bound(
                load_symbol_summary,
                state.summary_dir,
                sym,
                state.timeframe,
                state.start_month,
                state.end_month,
                sessions,
                timezone=state.timezone,
                combine_daily=state.combine_daily,
                indicator_requests=reqs,
            )
            if gen != state.inspector_generation:
                return
            state.inspector_result = result
            refresh_views()
            ms = (time.perf_counter() - t0) * 1000.0
            warmup_note = (
                f" (+{len(result.warmup_months)} warm-up mo)"
                if result.warmup_months
                else ""
            )
            set_status(
                f"Loaded {len(result.display_df):,} {state.timeframe} bars for {sym}"
                f"{warmup_note} in {ms:.0f} ms"
            )
        except Exception as exc:
            if gen != state.inspector_generation:
                return
            logger.exception("Symbol inspector load failed for {}", sym)
            set_status(f"Symbol load failed: {exc}")
            ui.notify(f"Symbol load failed: {exc}", type="negative")
        finally:
            if gen == state.inspector_generation:
                load_btn.enable()
                load_spinner.set_visibility(False)

    async def jump_to_symbol(symbol: str) -> None:
        clean = symbol.strip().upper()
        if not clean:
            return
        state.inspector_symbol = clean
        if clean not in state.inspector_symbols:
            state.inspector_symbols = sorted({*state.inspector_symbols, clean})
        apply_symbol_filter("")
        activate_inspector_tab()
        await load_symbol()

    def open_in_min_viewer() -> None:
        res = state.inspector_result
        if res is None or res.display_df.empty:
            return
        dates = res.display_df["date"]
        start_d = str(dates.iloc[0])
        end_d = str(dates.iloc[-1])
        qs = urlencode({"symbol": res.symbol, "start": start_d, "end": end_d})
        ui.navigate.to(f"/viewer?{qs}", new_tab=True)

    with ui.card().classes("viewer-card w-full p-2"):
        with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
            ui.input(
                placeholder="Search symbol...",
                value=state.inspector_symbol_query,
                on_change=lambda e: apply_symbol_filter(e.value or ""),
            ).props("dense outlined clearable").classes("w-36")

            inspector_symbol_select = ui.select(
                options=[],
                label="Symbol",
                on_change=lambda e: setattr(state, "inspector_symbol", e.value),
            ).props("dense outlined stack-label options-dense").classes("w-36")

            inspector_subpane_select = ui.select(
                options=SUBPANE_LABELS,
                value=state.subpane_metric,
                label="Sub-Pane",
                on_change=lambda e: (
                    setattr(state, "subpane_metric", e.value or "volume"),
                    refresh_views(),
                ),
            ).props("dense outlined stack-label options-dense").classes("w-36")

            ui.input(
                label="SMA periods",
                value=state.sma_periods_text,
                placeholder="20, 50",
                on_change=lambda e: setattr(state, "sma_periods_text", e.value or ""),
            ).props("dense outlined stack-label clearable").classes("w-32")

            ui.input(
                label="EMA periods",
                value=state.ema_periods_text,
                placeholder="9, 21",
                on_change=lambda e: setattr(state, "ema_periods_text", e.value or ""),
            ).props("dense outlined stack-label clearable").classes("w-32")

            with ui.element("div").classes("toolbar-toggle-box"):
                ui.checkbox(
                    "VWAP",
                    value=state.show_vwap,
                    on_change=lambda e: setattr(state, "show_vwap", bool(e.value)),
                ).props("dense")

            inspector_combine_switch = ui.switch(
                "Combine Sessions",
                value=state.combine_daily,
                on_change=lambda e: setattr(state, "combine_daily", bool(e.value)),
            ).props("dense")

            ui.toggle(
                {"compact": "Compact", "calendar": "Calendar"},
                value=state.axis_mode,
                on_change=lambda e: (
                    setattr(state, "axis_mode", e.value),
                    refresh_views(),
                ),
            ).props("dense no-caps toggle-color=secondary")

            load_btn = ui.button("Load", icon="refresh", on_click=load_symbol).props(
                "dense no-caps color=primary"
            ).classes("btn-icon-left")

            load_spinner = ui.spinner(size="sm", color="primary")
            load_spinner.set_visibility(False)

            deep_link_btn = ui.button(
                "Open in 1-Min Viewer",
                icon="open_in_new",
                on_click=open_in_min_viewer,
            ).props("dense outline no-caps color=secondary").classes("btn-icon-left")
            deep_link_btn.disable()

        with ui.row().classes("w-full items-center gap-3 wrap mt-2"):
            ui.label("Sessions:").classes("text-caption text-grey-4 font-bold")
            for sess in SUMMARY_SESSIONS:

                def make_insp_sess_cb(s: SummarySession = sess) -> Any:
                    def _cb(e: Any) -> None:
                        if e.value:
                            state.inspector_sessions.add(s)
                        else:
                            state.inspector_sessions.discard(s)

                    return _cb

                ui.checkbox(
                    SUMMARY_SESSION_LABELS[sess],
                    value=sess in state.inspector_sessions,
                    on_change=make_insp_sess_cb(sess),
                ).props("dense")

    inspector_kpi_row = ui.row().classes(
        "inset-well w-full px-3 py-2 items-center gap-4 wrap"
    )

    with ui.card().classes("viewer-card w-full p-1"):
        inspector_chart = PlotlyChart(
            build_symbol_summary_figure(
                pd.DataFrame(),
                timeframe="1Day",
                combined_daily=True,
            )
        )

    with ui.card().classes("viewer-card w-full p-2.5"):
        ui.label("Summary Rows (most recent 500 bars)").classes(
            "text-caption font-bold text-grey-3 mb-1"
        )
        inspector_table = ui.table(
            columns=RAW_ROW_COLUMNS,
            rows=[],
            row_key="_row_id",
            pagination={"rowsPerPage": 25},
        ).classes("data-table w-full").props("dense flat dark virtual-scroll")

    def set_combine_visible(visible: bool) -> None:
        inspector_combine_switch.set_visibility(visible)

    return InspectorTabController(
        refresh_symbol_list=refresh_symbol_list,
        load_symbol=load_symbol,
        jump_to_symbol=jump_to_symbol,
        set_combine_visible=set_combine_visible,
    )
