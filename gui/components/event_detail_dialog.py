"""Centered modal dialog for inspecting an event envelope and tracing IDs."""

from __future__ import annotations

import json
from collections.abc import Callable

from nicegui import ui

from gui.models import CATEGORY_LABELS, EventRow, TraceFilter, TraceIdField

CATEGORY_BADGE_COLORS: dict[str, str] = {
    "lifecycle": "grey-7",
    "funnel": "teal-7",
    "order": "blue-7",
    "position": "amber-8",
}


class EventDetailDialog:
    """Reusable centered modal displaying full metadata and payload for one EventRow."""

    def __init__(self, on_trace: Callable[[TraceFilter], None]) -> None:
        self._on_trace = on_trace
        self._dialog = ui.dialog()
        self._container = ui.column().classes("w-full gap-0")
        with self._dialog:
            with ui.card().classes(
                "viewer-card w-[760px] max-w-[92vw] max-h-[86vh] overflow-y-auto p-4 gap-3"
            ):
                self._container = ui.column().classes("w-full gap-3")

    def open_for(self, row: EventRow) -> None:
        """Populate modal content for the selected row and open it."""
        self._container.clear()
        with self._container:
            # Header
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                with ui.row().classes("items-center gap-2 wrap"):
                    ui.label(row.event_type).classes("text-subtitle1 font-bold text-grey-1")
                    badge_color = CATEGORY_BADGE_COLORS.get(row.category, "grey-7")
                    ui.badge(
                        CATEGORY_LABELS.get(row.category, row.category),
                        color=badge_color,
                    ).props("outline")
                    ui.label(f"seq #{row.seq}").classes(
                        "text-caption font-mono text-grey-4"
                    )
                ui.button(icon="close", on_click=self._dialog.close).props(
                    "flat round dense aria-label=\"Close event detail dialog\""
                ).classes("hit-expand")

            ui.separator().classes("hairline-divider")

            # Metadata block (ET + UTC timestamps)
            with ui.grid(columns=2).classes("w-full gap-x-4 gap-y-1 text-caption"):
                self._meta_item("Symbol", row.symbol or "—")
                self._meta_item("Reference File", row.reference_file or "—")
                self._meta_item("Event Time (ET)", row.timestamp_et)
                self._meta_item("Event Time (UTC)", row.timestamp_utc)
                self._meta_item("Bar Time (ET)", row.bar_timestamp_et or "—")
                self._meta_item("Bar Time (UTC)", row.bar_timestamp_utc or "—")

            # Trace buttons for correlated IDs
            trace_targets: list[tuple[TraceIdField, str]] = []
            if row.trade_id:
                trace_targets.append(("trade_id", row.trade_id))
            if row.client_order_id:
                trace_targets.append(("client_order_id", row.client_order_id))
            if row.position_id:
                trace_targets.append(("position_id", row.position_id))

            if trace_targets:
                with ui.row().classes("w-full items-center gap-2 wrap"):
                    ui.label("Trace:").classes("text-caption text-grey-5 font-medium")
                    for field_name, id_val in trace_targets:

                        def _handle_trace(
                            f: TraceIdField = field_name, v: str = id_val
                        ) -> None:
                            self._on_trace(TraceFilter(field=f, value=v))
                            self._dialog.close()

                        ui.button(
                            f"{field_name}: {id_val}",
                            icon="filter_alt",
                            on_click=_handle_trace,
                        ).props("dense outline no-caps size=sm color=primary").classes(
                            "btn-icon-left hit-expand"
                        )

            ui.separator().classes("hairline-divider")

            # Formatted payload key/values
            ui.label("Formatted Payload").classes(
                "text-caption font-semibold text-grey-3 uppercase tracking-wide"
            )
            if not row.payload_fields:
                ui.label("Empty payload.").classes("text-caption text-grey-5")
            else:
                with ui.column().classes("inset-well w-full gap-1 p-2.5"):
                    for key, val in row.payload_fields.items():
                        with ui.row().classes("w-full items-start gap-3 no-wrap"):
                            ui.label(f"{key}:").classes(
                                "text-caption font-mono text-grey-5 w-40 shrink-0"
                            )
                            ui.label(val).classes(
                                "text-caption font-mono text-grey-2 break-all"
                            )

            # Collapsible Raw JSON + copy button
            with ui.expansion("Raw JSON", icon="data_object", value=False).classes(
                "w-full viewer-card rounded"
            ):
                with ui.column().classes("w-full gap-2 p-2"):
                    with ui.row().classes("w-full justify-end"):
                        raw_json_literal = json.dumps(row.payload_json)

                        async def _copy_json(payload_lit: str = raw_json_literal) -> None:
                            await ui.run_javascript(
                                f"navigator.clipboard.writeText({payload_lit})"
                            )
                            ui.notify("Copied payload JSON", type="positive")

                        ui.button(
                            "Copy JSON",
                            icon="content_copy",
                            on_click=_copy_json,
                        ).props("dense outline no-caps size=sm").classes(
                            "btn-icon-left hit-expand"
                        )
                    ui.code(row.payload_json, language="json").classes("w-full text-xs")

        self._dialog.open()

    @staticmethod
    def _meta_item(label: str, value: str) -> None:
        with ui.row().classes("items-baseline gap-1 no-wrap"):
            ui.label(f"{label}:").classes("text-grey-5 shrink-0")
            ui.label(value).classes("font-mono text-grey-2 break-all")
