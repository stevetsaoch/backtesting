"""Shared theme tokens and reusable NiceGUI UI helper builders."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from nicegui import ui

FONT_SANS = (
    '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'
)
FONT_MONO = (
    '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace'
)

SURFACE_CANVAS = "#0b0e14"
SURFACE_CARD = "#111620"
SURFACE_INSET = "#0d1119"
SURFACE_HOVER = "#171e2c"

TEXT_PRIMARY = "#e6edf3"
TEXT_SECONDARY = "#9aa5b4"
TEXT_MUTED = "#6b7688"

ACCENT_TEAL = "#2dd4bf"
ACCENT_CYAN = "#38bdf8"
ACCENT_AMBER = "#f59e0b"
ACCENT_ROSE = "#f43f5e"
ACCENT_VIOLET = "#a78bfa"
ACCENT_SLATE = "#64748b"

UiTone = Literal["neutral", "teal", "cyan", "amber", "rose", "violet", "slate"]

TONE_TEXT_CLASS: dict[UiTone, str] = {
    "neutral": "text-grey-2",
    "teal": "text-teal-3",
    "cyan": "text-light-blue-3",
    "amber": "text-amber-4",
    "rose": "text-red-4",
    "violet": "text-purple-3",
    "slate": "text-grey-5",
}

TONE_BADGE_COLOR: dict[UiTone, str] = {
    "neutral": "grey-6",
    "teal": "teal-5",
    "cyan": "light-blue-5",
    "amber": "amber-6",
    "rose": "red-5",
    "violet": "purple-4",
    "slate": "blue-grey-5",
}

TONE_DOT_HEX: dict[UiTone, str] = {
    "neutral": TEXT_SECONDARY,
    "teal": ACCENT_TEAL,
    "cyan": ACCENT_CYAN,
    "amber": ACCENT_AMBER,
    "rose": ACCENT_ROSE,
    "violet": ACCENT_VIOLET,
    "slate": ACCENT_SLATE,
}


def render_kpi_card(
    label: str,
    value: str,
    *,
    sublabel: str | None = None,
    tone: UiTone = "neutral",
    stagger_class: str = "",
) -> ui.card:
    """Render an elevated dark KPI card with tabular numerals."""
    classes = f"kpi-card flex-1 min-w-[168px] gap-0.5 {stagger_class}".strip()
    value_cls = f"text-h6 font-mono font-semibold leading-tight {TONE_TEXT_CLASS[tone]}"
    with ui.card().classes(classes) as card:
        ui.label(label).classes("text-caption uppercase tracking-wide").style(
            f"color: {TEXT_MUTED}; font-size: 0.6875rem; font-weight: 600;"
        )
        ui.label(value).classes(value_cls)
        if sublabel:
            ui.label(sublabel).classes("text-caption font-mono").style(
                f"color: {TEXT_SECONDARY}; font-size: 0.72rem;"
            )
    return card


def render_status_badge(
    label: str,
    *,
    tone: UiTone = "neutral",
    dot: bool = False,
) -> ui.element:
    """Render a consistent outline status badge pill with optional status dot."""
    color = TONE_BADGE_COLOR[tone]
    if not dot:
        return ui.badge(label, color=color).props("outline").classes("font-mono")
    with ui.row().classes("items-center gap-1.5 px-2.5 py-1 rounded-full").style(
        f"background-color: {SURFACE_INSET}; "
        f"box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.08);"
    ) as pill:
        ui.element("span").classes("status-dot").style(
            f"background-color: {TONE_DOT_HEX[tone]};"
        )
        ui.label(label).classes(
            f"text-caption font-mono font-medium {TONE_TEXT_CLASS[tone]}"
        )
    return pill


def render_empty_state(
    icon: str,
    title: str,
    description: str,
    *,
    action_label: str | None = None,
    on_action: Callable[[], object] | None = None,
    tone: UiTone = "slate",
) -> ui.column:
    """Render a centered empty or offline state panel with pretty-wrapped copy."""
    with ui.column().classes(
        "viewer-card w-full items-center justify-center py-8 px-4 gap-2 text-center"
    ) as container:
        ui.icon(icon, size="36px").style(f"color: {TONE_DOT_HEX[tone]};")
        ui.label(title).classes("section-title text-subtitle1 font-semibold").style(
            f"color: {TEXT_PRIMARY};"
        )
        ui.label(description).classes("pretty-text text-caption max-w-lg").style(
            f"color: {TEXT_SECONDARY};"
        )
        if action_label and on_action is not None:
            ui.button(action_label, on_click=on_action).props(
                "dense outline no-caps color=primary"
            ).classes("mt-2")
    return container
