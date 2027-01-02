"""NiceGUI + Plotly Candle & Volume Viewer application."""

import time
from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

import pandas as pd
from loguru import logger
from nicegui import run, ui
from pydantic import BaseModel, ConfigDict, field_validator

from gui.bar_loader import filter_session_df, load_bars_df
from gui.components.nav import apply_viewer_theme, render_top_nav
from gui.components.plotly_chart import PlotlyChart, build_plotly_figure
from gui.data_status_page import register_data_status_page
from gui.discovery import filter_symbols, list_bar_types
from gui.events_page import register_events_page
from gui.models import AxisMode, BarTypeRef
from gui.parquet_page import register_parquet_page
from gui.results.page import register_results_page
from gui.runs.page import register_runs_page
from gui.settings import GuiSettings
from gui.studio.indicators_page import register_indicator_studio_page
from gui.studio.presets_page import register_preset_studio_page
from gui.studio.signals_page import register_signal_studio_page
from gui.summary_page import register_summary_page


class TradeDeepLinkContext(BaseModel):
    """Sanitized read-only trade deep-link context passed from ``/results`` to ``/viewer``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_dir: str | None = None
    mission_id: str | None = None
    trade_id: str | None = None

    @field_validator("run_dir", "mission_id", "trade_id", mode="before")
    @classmethod
    def _normalize_optional_text(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @property
    def is_active(self) -> bool:
        return bool(self.run_dir or self.mission_id or self.trade_id)

    @property
    def summary_text(self) -> str:
        parts: list[str] = []
        if self.run_dir:
            parts.append(f"Run: {self.run_dir}")
        if self.mission_id:
            parts.append(f"Mission: {self.mission_id}")
        if self.trade_id:
            parts.append(f"Trade: {self.trade_id}")
        return " | ".join(parts)

    @property
    def results_url(self) -> str:
        if not self.run_dir:
            return "/results"
        return "/results?" + urlencode({"run_dir": self.run_dir})


def resolve_symbol_query_param(
    bar_types: list[BarTypeRef],
    raw_symbol: str | None,
) -> tuple[str | None, str | None]:
    """Match a URL ``symbol`` parameter (e.g. ``A`` or ``A.SIM``) to catalog refs.

    Returns ``(instrument_id, preferred_bar_type_str)``.
    """
    if not raw_symbol or not raw_symbol.strip():
        return None, None
    needle = raw_symbol.strip().upper()
    exact_id = [r for r in bar_types if r.instrument_id.upper() == needle]
    matches = exact_id or [r for r in bar_types if r.symbol.upper() == needle]
    if not matches:
        return None, None
    instrument_id = matches[0].instrument_id
    inst_refs = [r for r in matches if r.instrument_id == instrument_id]
    preferred = next(
        (r for r in inst_refs if r.unit == "MINUTE" and r.step == 1),
        inst_refs[0],
    )
    return instrument_id, preferred.bar_type_str


def _default_date_range() -> tuple[str, str]:
    end = date.today()
    start = end - timedelta(days=7)
    return start.isoformat(), end.isoformat()


def resolve_catalog_default_dates(
    catalog_path: Path,
    bar_type_str: str | None = None,
) -> tuple[str, str]:
    """Derive default ``(start_date, end_date)`` from latest catalog Parquet files."""
    if not bar_type_str:
        return _default_date_range()
    bar_dir = catalog_path / "data" / "bar" / bar_type_str
    if not bar_dir.is_dir():
        return _default_date_range()
    parquet_files = sorted(bar_dir.glob("*.parquet"))
    if not parquet_files:
        return _default_date_range()
    # Nautilus filenames typically encode YYYY-MM-DDTHH-MM-SS..._YYYY-MM-DDTHH-MM-SS...
    latest = parquet_files[-1].stem
    parts = latest.split("_")
    if len(parts) >= 2 and len(parts[0]) >= 10 and len(parts[1]) >= 10:
        s_str, e_str = parts[0][:10], parts[1][:10]
        try:
            date.fromisoformat(s_str)
            date.fromisoformat(e_str)
            return s_str, e_str
        except ValueError:
            pass
    return _default_date_range()


class ViewerState:
    def __init__(self, settings: GuiSettings) -> None:
        self.catalog_path: Path = settings.catalog_path
        self.bar_types: list[BarTypeRef] = []
        self.symbol_query: str = ""
        self.selected_symbol: str | None = None
        self.selected_bar_type: str | None = None
        start_s, end_s = _default_date_range()
        self.start_date: str = start_s
        self.end_date: str = end_s
        self.session: Literal["rth", "eth"] = settings.default_session
        self.axis_mode: AxisMode = "compact"
        self.show_volume: bool = True
        self.raw_bars_df: pd.DataFrame = pd.DataFrame()
        self.bars_df: pd.DataFrame = pd.DataFrame()
        self.load_generation: int = 0

    def timeframes_for_symbol(self, symbol: str | None) -> dict[str, str]:
        if not symbol:
            return {}
        return {
            ref.bar_type_str: ref.timeframe_label
            for ref in self.bar_types
            if ref.instrument_id == symbol
        }


def build_ui(settings: GuiSettings) -> None:
    """Register the NiceGUI routes with Data at ``/`` and the Plotly viewer at ``/viewer``."""

    @ui.page("/viewer")
    def viewer_page(
        symbol: str | None = None,
        start: str | None = None,
        end: str | None = None,
        run_dir: str | None = None,
        mission_id: str | None = None,
        trade_id: str | None = None,
    ) -> None:
        trade_ctx = TradeDeepLinkContext(
            run_dir=run_dir,
            mission_id=mission_id,
            trade_id=trade_id,
        )
        state = ViewerState(settings)
        if start and start.strip():
            state.start_date = start.strip()
        if end and end.strip():
            state.end_date = end.strip()
        initial_symbol_param = symbol.strip() if symbol and symbol.strip() else None
        apply_viewer_theme()
        render_top_nav("/viewer", "Candle & Volume Viewer")

        # Forward-declared UI handles
        symbol_select: ui.select
        tf_select: ui.select
        load_btn: ui.button
        loading_spinner: ui.spinner
        status_label: ui.label
        summary_strip: ui.row
        chart: PlotlyChart

        def set_loading(loading: bool) -> None:
            if loading:
                load_btn.disable()
                loading_spinner.set_visibility(True)
            else:
                load_btn.enable()
                loading_spinner.set_visibility(False)

        def refresh_summary_strip() -> None:
            summary_strip.clear()
            with summary_strip:
                df = state.bars_df
                if df.empty:
                    ui.label("No data loaded.").classes("text-caption").style(
                        "color: var(--text-muted);"
                    )
                    return
                o = float(df["open"].iloc[0])
                h = float(df["high"].to_numpy(dtype=float).max())
                l = float(df["low"].to_numpy(dtype=float).min())
                c = float(df["close"].iloc[-1])
                v = float(df["volume"].to_numpy(dtype=float).sum())
                first_ts = pd.Timestamp(df["timestamp"].iloc[0])
                last_ts = pd.Timestamp(df["timestamp"].iloc[-1])
                chg = c - o
                chg_pct = (chg / o * 100.0) if o else 0.0
                chg_color = "text-teal-3" if chg >= 0 else "text-red-4"
                items = [
                    ("Bars", f"{len(df):,}", "text-grey-2"),
                    ("Open", f"{o:.2f}", "text-grey-2"),
                    ("High", f"{h:.2f}", "text-teal-3"),
                    ("Low", f"{l:.2f}", "text-red-4"),
                    ("Close", f"{c:.2f}", chg_color),
                    ("Δ", f"{chg:+.2f} ({chg_pct:+.2f}%)", chg_color),
                    ("Volume", f"{v:,.0f}", "text-grey-2"),
                    (
                        "Range (ET)",
                        f"{first_ts.strftime('%Y-%m-%d %H:%M')} → "
                        f"{last_ts.strftime('%Y-%m-%d %H:%M')}",
                        "text-grey-4",
                    ),
                ]
                for k, val, cls in items:
                    with ui.row().classes("items-baseline gap-1"):
                        ui.label(f"{k}:").classes("text-caption").style(
                            "color: var(--text-muted);"
                        )
                        ui.label(val).classes(f"text-caption font-mono tabular-nums {cls}")

        def redraw() -> None:
            title = ""
            if state.selected_bar_type and not state.bars_df.empty:
                title = (
                    f"{state.selected_bar_type}  •  "
                    f"{'RTH' if state.session == 'rth' else 'ETH'}"
                )
            fig = build_plotly_figure(
                df=state.bars_df,
                show_volume=state.show_volume,
                session=state.session,
                title=title,
                axis_mode=state.axis_mode,
            )
            chart.update(fig)
            refresh_summary_strip()

        def on_session_change(new_session: Literal["rth", "eth"]) -> None:
            state.session = new_session
            if not state.raw_bars_df.empty:
                state.bars_df = filter_session_df(state.raw_bars_df, state.session)
                redraw()

        def on_axis_mode_change(new_mode: AxisMode) -> None:
            state.axis_mode = new_mode
            if not state.bars_df.empty:
                redraw()

        def refresh_timeframe_options(symbol: str | None) -> None:
            opts = state.timeframes_for_symbol(symbol)
            tf_select.options = opts
            if state.selected_bar_type not in opts:
                state.selected_bar_type = next(iter(opts.keys()), None)
            tf_select.value = state.selected_bar_type
            tf_select.update()

        def apply_symbol_filter(query: str) -> None:
            state.symbol_query = query
            matches = filter_symbols(state.bar_types, query)
            symbol_select.options = matches
            if state.selected_symbol not in matches:
                state.selected_symbol = matches[0] if matches else None
            symbol_select.value = state.selected_symbol
            symbol_select.update()
            refresh_timeframe_options(state.selected_symbol)

        async def rescan_catalog(force_refresh: bool = False) -> None:
            set_loading(True)
            status_label.set_text("Scanning catalog...")
            t0 = time.perf_counter()
            try:
                refs = await run.io_bound(list_bar_types, state.catalog_path, force_refresh)
                state.bar_types = refs
                apply_symbol_filter(state.symbol_query)
                ms = (time.perf_counter() - t0) * 1000.0
                status_label.set_text(
                    f"Found {len(refs):,} bar types in {state.catalog_path} ({ms:.0f} ms)"
                )
            except Exception as exc:
                logger.exception("Catalog scan failed for {}", state.catalog_path)
                status_label.set_text(f"Catalog scan failed: {exc}")
                ui.notify(f"Catalog scan failed: {exc}", type="negative")
            finally:
                set_loading(False)

        async def load_data() -> None:
            if not state.selected_bar_type:
                ui.notify("Select a symbol and timeframe first.", type="warning")
                return
            state.load_generation += 1
            gen = state.load_generation
            selected_bt = state.selected_bar_type
            set_loading(True)
            status_label.set_text(f"Loading {selected_bt}...")
            t0 = time.perf_counter()
            try:
                raw_df = await run.io_bound(
                    load_bars_df,
                    state.catalog_path,
                    selected_bt,
                    state.start_date or None,
                    state.end_date or None,
                    None,
                )
                if gen != state.load_generation:
                    return
                state.raw_bars_df = raw_df
                state.bars_df = filter_session_df(raw_df, state.session)
                redraw()
                ms = (time.perf_counter() - t0) * 1000.0
                status_label.set_text(
                    f"Loaded {len(state.bars_df):,} bars ({len(raw_df):,} ETH) in {ms:.1f} ms ({selected_bt})"
                )
            except Exception as exc:
                if gen != state.load_generation:
                    return
                logger.exception("Bar load failed for {}", selected_bt)
                status_label.set_text(f"Load failed: {exc}")
                ui.notify(f"Load failed: {exc}", type="negative")
            finally:
                if gen == state.load_generation:
                    set_loading(False)

        # -------------------- Layout --------------------
        with ui.column().classes("w-full gap-2.5 p-3"):
            # Header & Top Controls Bar (uniform 36px control height)
            with ui.card().classes("viewer-card stagger-1 w-full p-2.5"):
                with ui.row().classes("top-toolbar w-full items-center gap-2 wrap"):
                    # Catalog popover button
                    with ui.button(icon="folder_open", text="Catalog").props(
                        "dense outline no-caps"
                    ).classes("btn-icon-left"):
                        with ui.menu().classes("p-3 viewer-card") as catalog_menu:
                            ui.label("Parquet Catalog Path").classes("text-caption text-grey-4")
                            cat_input = ui.input(value=str(state.catalog_path)).props(
                                "dense outlined"
                            ).classes("w-96")

                            async def apply_catalog() -> None:
                                state.catalog_path = Path(cat_input.value.strip())
                                catalog_menu.close()
                                await rescan_catalog(force_refresh=True)

                            with ui.row().classes("justify-end gap-2 mt-2"):
                                ui.button("Rescan", on_click=apply_catalog).props(
                                    "dense color=primary"
                                )

                    ui.input(
                        placeholder="Search symbol...",
                        value=state.symbol_query,
                        on_change=lambda e: apply_symbol_filter(e.value or ""),
                    ).props("dense outlined clearable").classes("w-36")

                    symbol_select = ui.select(
                        options=[],
                        label="Symbol",
                        on_change=lambda e: (
                            setattr(state, "selected_symbol", e.value),
                            refresh_timeframe_options(e.value),
                        ),
                    ).props("dense outlined stack-label options-dense").classes("w-36")

                    tf_select = ui.select(
                        options={},
                        label="Timeframe",
                        on_change=lambda e: setattr(state, "selected_bar_type", e.value),
                    ).props("dense outlined stack-label options-dense").classes("w-24")

                    ui.input(
                        label="Start",
                        value=state.start_date,
                        on_change=lambda e: setattr(state, "start_date", e.value or ""),
                    ).props("dense outlined stack-label type=date").classes("w-36")

                    ui.input(
                        label="End",
                        value=state.end_date,
                        on_change=lambda e: setattr(state, "end_date", e.value or ""),
                    ).props("dense outlined stack-label type=date").classes("w-36")

                    ui.toggle(
                        {"rth": "RTH", "eth": "ETH"},
                        value=state.session,
                        on_change=lambda e: on_session_change(e.value),
                    ).props("dense no-caps toggle-color=primary")

                    ui.toggle(
                        {"compact": "Compact", "calendar": "Calendar"},
                        value=state.axis_mode,
                        on_change=lambda e: on_axis_mode_change(e.value),
                    ).props("dense no-caps toggle-color=secondary")

                    with ui.element("div").classes("toolbar-toggle-box"):
                        ui.checkbox(
                            "Volume",
                            value=state.show_volume,
                            on_change=lambda e: (
                                setattr(state, "show_volume", bool(e.value)),
                                redraw(),
                            ),
                        ).props("dense")

                    load_btn = ui.button("Load", icon="refresh", on_click=load_data).props(
                        "dense no-caps color=primary"
                    ).classes("btn-icon-left")

                    loading_spinner = ui.spinner(size="sm", color="primary")
                    loading_spinner.set_visibility(False)

            # Optional Trade Deep-Link Context Banner (from /results)
            if trade_ctx.is_active:
                with ui.row().classes(
                    "inset-well stagger-2 w-full px-3 py-1.5 items-center justify-between gap-3 wrap"
                ):
                    ui.label(f"Linked Trade — {trade_ctx.summary_text}").classes(
                        "text-caption font-mono text-teal-3"
                    )
                    with ui.row().classes("items-center gap-3"):
                        ui.link("Back to Results", trade_ctx.results_url).classes(
                            "text-caption text-teal-4"
                        )
                        ui.link("Events & Funnel", "/events").classes(
                            "text-caption text-light-blue-3"
                        )

            # Summary Strip
            summary_strip = ui.row().classes(
                "inset-well stagger-2 w-full px-3 py-2 items-center gap-4 wrap"
            )
            refresh_summary_strip()

            # Main Plotly Chart
            with ui.card().classes("viewer-card stagger-2 w-full p-1"):
                chart = PlotlyChart()

            # Status Bar
            status_label = ui.label(f"Catalog: {state.catalog_path}").classes(
                "text-caption font-mono"
            ).style("color: var(--text-muted);")

        async def initial_scan_and_maybe_load() -> None:
            await rescan_catalog(force_refresh=False)
            if not initial_symbol_param:
                return
            inst_id, bar_type_str = resolve_symbol_query_param(
                state.bar_types, initial_symbol_param
            )
            if inst_id is None or bar_type_str is None:
                status_label.set_text(
                    f"Symbol '{initial_symbol_param}' not found in catalog {state.catalog_path}"
                )
                return
            state.selected_symbol = inst_id
            symbol_select.value = inst_id
            symbol_select.update()
            refresh_timeframe_options(inst_id)
            state.selected_bar_type = bar_type_str
            tf_select.value = bar_type_str
            tf_select.update()
            await load_data()

        # Initial catalog scan after page connects (uses process cache on refresh)
        ui.timer(0.1, initial_scan_and_maybe_load, once=True)

    register_events_page(settings)
    register_summary_page(settings)
    register_indicator_studio_page(settings=settings)
    register_signal_studio_page(settings=settings)
    register_preset_studio_page(settings=settings)
    register_runs_page()
    register_results_page()
    register_data_status_page(settings)
    register_parquet_page(settings)
