"""Shared top navigation bar and dark-theme styling for the NiceGUI viewer."""

from __future__ import annotations

from typing import Literal

from nicegui import ui

from gui.components.plotly_chart import BG_COLOR

RoutePath = Literal["/", "/events", "/summary"]

VIEWER_SHARED_CSS = f"""
<style>
  body, .q-page {{
    background-color: {BG_COLOR} !important;
    color: #d1d4dc;
  }}
  .viewer-card {{
    background-color: #181c27;
    border: 1px solid #262b38;
  }}
  .nav-bar {{
    background-color: #181c27;
    border-bottom: 1px solid #262b38;
  }}
  .nav-link {{
    color: #9ba3b4;
    padding: 4px 12px;
    border-radius: 6px;
    text-decoration: none;
    font-size: 0.875rem;
    font-weight: 500;
    border: 1px solid transparent;
    transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
  }}
  .nav-link:hover {{
    color: #e6e9ef;
    background-color: #23293a;
  }}
  .nav-link-active {{
    color: #26a69a;
    background-color: rgba(38, 166, 154, 0.12);
    border-color: rgba(38, 166, 154, 0.4);
  }}
  .top-toolbar .q-field--with-bottom {{
    padding-bottom: 0 !important;
  }}
  .top-toolbar .q-field__control,
  .top-toolbar .q-field__control-container,
  .top-toolbar .q-field__marginal,
  .top-toolbar .q-btn,
  .top-toolbar .q-btn-group {{
    height: 36px !important;
    min-height: 36px !important;
    max-height: 36px !important;
  }}
  .top-toolbar .q-field__control-container {{
    padding-top: 0 !important;
    display: flex !important;
    align-items: center !important;
  }}
  .top-toolbar .q-field__native,
  .top-toolbar .q-field__input {{
    height: 36px !important;
    min-height: 36px !important;
    line-height: 36px !important;
    padding-top: 0 !important;
    padding-bottom: 0 !important;
    display: flex !important;
    align-items: center !important;
  }}
  .top-toolbar .q-field--labeled .q-field__native,
  .top-toolbar .q-field--labeled .q-field__input {{
    padding-top: 0 !important;
    padding-bottom: 0 !important;
  }}
  .top-toolbar .q-field__label {{
    top: -6px !important;
    left: -2px !important;
    transform: none !important;
    font-size: 10px !important;
    line-height: 12px !important;
    padding: 0 4px !important;
    background-color: #181c27 !important;
  }}
  .top-toolbar .q-btn-group {{
    overflow: hidden !important;
    white-space: nowrap !important;
  }}
  .top-toolbar .q-btn-group > .q-btn {{
    padding: 0 10px !important;
    white-space: nowrap !important;
  }}
  .top-toolbar .toolbar-toggle-box {{
    height: 36px !important;
    min-height: 36px !important;
    max-height: 36px !important;
    display: inline-flex;
    align-items: center;
    padding: 0 10px;
    border: 1px solid rgba(255, 255, 255, 0.24);
    border-radius: 4px;
    white-space: nowrap;
  }}
</style>
"""


def apply_viewer_theme() -> None:
    """Enable dark mode, palette tokens, and shared CSS for a viewer page."""
    ui.dark_mode().enable()
    ui.colors(primary="#26a69a", secondary="#5dade2", dark=BG_COLOR)
    ui.add_head_html(VIEWER_SHARED_CSS)


def render_top_nav(active_route: RoutePath, title: str) -> None:
    """Render the shared slim top navigation bar for /, /events, and /summary."""
    with ui.row().classes("nav-bar w-full items-center justify-between px-4 py-2"):
        with ui.row().classes("items-center gap-2"):
            viewer_cls = "nav-link nav-link-active" if active_route == "/" else "nav-link"
            events_cls = (
                "nav-link nav-link-active" if active_route == "/events" else "nav-link"
            )
            summary_cls = (
                "nav-link nav-link-active" if active_route == "/summary" else "nav-link"
            )
            ui.link("Viewer", "/").classes(viewer_cls).props(
                'aria-label="Candle Viewer page"'
            )
            ui.link("Events", "/events").classes(events_cls).props(
                'aria-label="Run Events Dashboard page"'
            )
            ui.link("Summary", "/summary").classes(summary_cls).props(
                'aria-label="Market Data Summary page"'
            )
        ui.label(title).classes("text-caption text-grey-4 font-medium")
