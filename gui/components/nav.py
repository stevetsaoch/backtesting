"""Shared top navigation bar and dark-theme styling for the NiceGUI viewer."""

from __future__ import annotations

from typing import Literal

from nicegui import ui

from gui.components.plotly_chart import BG_COLOR

RoutePath = Literal[
    "/",
    "/events",
    "/summary",
    "/studio/indicators",
    "/studio/signals",
    "/studio/presets",
    "/runs",
    "/results",
    "/data",
    "/parquet",
]

StudioSubRoute = Literal[
    "/studio/presets",
    "/studio/indicators",
    "/studio/signals",
]

VIEWER_SHARED_CSS = f"""
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link
  href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap"
  rel="stylesheet"
/>
<style>
  :root {{
    --font-sans: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;

    /* Precision Observatory Palette */
    --bg-canvas: #0b0e14;
    --bg-surface: #111620;
    --bg-inset: #0d1119;
    --bg-hover: #171e2c;

    /* Translucent dark-mode shadow rings & dividers */
    --shadow-ring: 0 0 0 1px rgba(255, 255, 255, 0.07);
    --shadow-ring-hover: 0 0 0 1px rgba(255, 255, 255, 0.14);
    --shadow-elevated: 0 0 0 1px rgba(255, 255, 255, 0.08), 0 8px 24px -8px rgba(0, 0, 0, 0.55);
    --divider-hairline: rgba(255, 255, 255, 0.06);

    /* Text hierarchy */
    --text-primary: #e6edf3;
    --text-secondary: #9aa5b4;
    --text-muted: #6b7688;

    /* Semantic accents */
    --accent-teal: #2dd4bf;
    --accent-teal-bg: rgba(45, 212, 191, 0.12);
    --accent-teal-ring: rgba(45, 212, 191, 0.36);
    --accent-cyan: #38bdf8;
    --accent-amber: #f59e0b;
    --accent-rose: #f43f5e;
    --accent-violet: #a78bfa;
    --accent-slate: #64748b;

    /* Concentric radius scale (outer = inner + padding) */
    --radius-outer: 12px;
    --radius-inner: 6px;
    --radius-control: 6px;
    --radius-pill: 9999px;

    /* Legacy compatibility token */
    --legacy-bg: {BG_COLOR};
  }}

  html, body {{
    font-family: var(--font-sans);
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
    background-color: var(--bg-canvas) !important;
    color: var(--text-primary);
  }}

  body, .q-page {{
    background-color: var(--bg-canvas) !important;
    background-image: radial-gradient(
      ellipse 80% 45% at 50% -10%,
      rgba(45, 212, 191, 0.06),
      transparent 70%
    );
    background-repeat: no-repeat;
    color: var(--text-primary);
  }}

  h1, h2, h3, .section-title {{
    font-family: var(--font-sans);
    text-wrap: balance;
    letter-spacing: -0.01em;
  }}

  p, .pretty-text {{
    text-wrap: pretty;
  }}

  .font-mono, .num, .tabular-nums {{
    font-family: var(--font-mono) !important;
    font-variant-numeric: tabular-nums lining-nums;
  }}

  /* Surface hierarchy — shadows instead of hard borders */
  .viewer-card {{
    background-color: var(--bg-surface);
    border: none;
    border-radius: var(--radius-outer);
    box-shadow: var(--shadow-ring);
    transition-property: box-shadow, background-color;
    transition-duration: 160ms;
    transition-timing-function: ease-out;
  }}

  .viewer-card-interactive:hover {{
    box-shadow: var(--shadow-ring-hover);
    background-color: var(--bg-hover);
  }}

  .inset-well {{
    background-color: var(--bg-inset);
    border-radius: var(--radius-inner);
    box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.05);
  }}

  .kpi-card {{
    background-color: var(--bg-surface);
    border-radius: var(--radius-outer);
    box-shadow: var(--shadow-ring);
    padding: 10px 14px;
    transition-property: box-shadow, background-color;
    transition-duration: 150ms;
    transition-timing-function: ease-out;
  }}

  .kpi-card:hover {{
    box-shadow: var(--shadow-ring-hover);
  }}

  .hairline-divider {{
    border-color: var(--divider-hairline) !important;
  }}

  /* Top navigation bar */
  .nav-bar {{
    background-color: rgba(17, 22, 32, 0.92);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--divider-hairline);
  }}

  .nav-link {{
    color: var(--text-secondary);
    padding: 6px 12px;
    border-radius: var(--radius-control);
    text-decoration: none;
    font-size: 0.875rem;
    font-weight: 500;
    box-shadow: 0 0 0 1px transparent;
    transition-property: background-color, color, box-shadow, scale;
    transition-duration: 150ms;
    transition-timing-function: ease-out;
  }}

  .nav-link:hover {{
    color: var(--text-primary);
    background-color: var(--bg-hover);
  }}

  .nav-link:active {{
    scale: 0.96;
  }}

  .nav-link-active {{
    color: var(--accent-teal);
    background-color: var(--accent-teal-bg);
    box-shadow: 0 0 0 1px var(--accent-teal-ring);
  }}

  /* Tactile press scale on interactive buttons */
  .q-btn:not(.no-tap-scale) {{
    transition-property: scale, background-color, color, box-shadow, opacity;
    transition-duration: 150ms;
    transition-timing-function: ease-out;
  }}

  .q-btn:not(.no-tap-scale):not(.disabled):active {{
    scale: 0.96;
  }}

  /* Optical alignment for icon + text buttons */
  .btn-icon-left {{
    padding-left: 10px !important;
    padding-right: 12px !important;
  }}

  .btn-icon-right {{
    padding-left: 12px !important;
    padding-right: 10px !important;
  }}

  /* Expanded minimum 40x40px hit area for compact controls */
  .hit-expand {{
    position: relative;
  }}

  .hit-expand::after {{
    content: "";
    position: absolute;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    min-width: 40px;
    min-height: 40px;
  }}

  /* Staggered one-shot page entrance */
  @keyframes panelEnter {{
    from {{
      opacity: 0;
      transform: translateY(8px);
      filter: blur(3px);
    }}
    to {{
      opacity: 1;
      transform: translateY(0);
      filter: blur(0);
    }}
  }}

  .stagger-1 {{
    animation: panelEnter 300ms cubic-bezier(0.2, 0, 0, 1) both;
    animation-delay: 0ms;
  }}

  .stagger-2 {{
    animation: panelEnter 300ms cubic-bezier(0.2, 0, 0, 1) both;
    animation-delay: 70ms;
  }}

  .stagger-3 {{
    animation: panelEnter 300ms cubic-bezier(0.2, 0, 0, 1) both;
    animation-delay: 140ms;
  }}

  /* Uniform 36px top toolbar controls (gui/AGENTS.md §4) */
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
    background-color: var(--bg-surface) !important;
  }}
  .top-toolbar .q-btn-group {{
    overflow: hidden !important;
    white-space: nowrap !important;
    border-radius: var(--radius-control) !important;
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
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: var(--radius-control);
    white-space: nowrap;
  }}

  /* Status dot indicator */
  .status-dot {{
    width: 7px;
    height: 7px;
    border-radius: var(--radius-pill);
    display: inline-block;
    flex-shrink: 0;
  }}

  .data-table .q-table__top,
  .data-table .q-table__bottom {{
    border-color: var(--divider-hairline) !important;
  }}
  .data-table tbody tr {{
    transition-property: background-color;
    transition-duration: 120ms;
    transition-timing-function: ease-out;
  }}
  .data-table tbody tr:hover {{
    background-color: rgba(255, 255, 255, 0.03) !important;
  }}
  .data-table td,
  .data-table th {{
    border-color: var(--divider-hairline) !important;
  }}
</style>
"""


def apply_viewer_theme() -> None:
    """Enable dark mode, palette tokens, and shared CSS for a viewer page."""
    ui.dark_mode().enable()
    ui.colors(primary="#2dd4bf", secondary="#38bdf8", dark="#0b0e14")
    ui.add_head_html(VIEWER_SHARED_CSS)


def is_nav_item_active(active_route: RoutePath, item_route: RoutePath) -> bool:
    """Return True when a top-nav item matches the active route (prefix-aware for /studio/*)."""
    if active_route == item_route:
        return True
    return item_route == "/studio/presets" and active_route.startswith("/studio/")


def render_top_nav(active_route: RoutePath, title: str) -> None:
    """Render the shared slim top navigation bar across all viewer routes."""
    with ui.row().classes("nav-bar w-full items-center justify-between px-4 py-2"):
        with ui.row().classes("items-center gap-2"):
            nav_items: tuple[tuple[str, RoutePath, str], ...] = (
                ("Viewer", "/", "Candle Viewer page"),
                ("Summary", "/summary", "Market Data Summary page"),
                ("Studio", "/studio/presets", "Preset Studio page"),
                ("Runs", "/runs", "Run Launcher and Queue page"),
                ("Results", "/results", "Unified Results and Leaderboard page"),
                ("Events", "/events", "Run Events Dashboard page"),
                ("Data", "/data", "Assets and Data File Status page"),
                ("Parquet", "/parquet", "Parquet File Viewer page"),
            )
            for label, route, aria in nav_items:
                cls = (
                    "nav-link nav-link-active"
                    if is_nav_item_active(active_route, route)
                    else "nav-link"
                )
                ui.link(label, route).classes(cls).props(f'aria-label="{aria}"')
        ui.label(title).classes("text-caption font-medium").style(
            "color: var(--text-secondary);"
        )


def render_studio_subnav(active_route: StudioSubRoute) -> None:
    """Render the compact Studio sub-navigation bar for /studio/* routes."""
    subnav_items: tuple[tuple[str, StudioSubRoute, str], ...] = (
        ("Preset Studio", "/studio/presets", "Preset Studio page"),
        ("Indicators & Fields", "/studio/indicators", "Indicators and Fields Studio page"),
        ("Signals", "/studio/signals", "Signals Studio page"),
    )
    with ui.row().classes("nav-bar w-full items-center gap-2 px-4 py-1.5"):
        for label, route, aria in subnav_items:
            cls = "nav-link nav-link-active" if active_route == route else "nav-link"
            ui.link(label, route).classes(f"{cls} text-xs").props(
                f'aria-label="{aria}"'
            )
